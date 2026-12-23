"""Use cases behind the API: plan lifecycle, human approval, background runs, events and reports.

State machine:
    plan: draft ──edit──▶ draft (version+1) ──approve(version)──▶ approved ──edit──▶ draft (version+1)
    run:  queued ─▶ running ─▶ completed | partial | failed | cancelled
                       └──(process dies)──▶ interrupted ──resume──▶ queued ─▶ …

Approvals are bound to a plan version, so approving a stale view of a plan (someone edited it since) is rejected,
and a run always executes exactly the version that was approved.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from evidencedesk.adapters.anthropic_gateway import AnthropicGateway
from evidencedesk.adapters.store import RunRecord, Store
from evidencedesk.agents.extractive import ExtractiveResearcher
from evidencedesk.agents.live import LiveNarrativeWriter, LivePlanner, LiveResearcher, plan_with_fallback
from evidencedesk.agents.planner import PlanValidationError, rule_plan, validate_subtasks
from evidencedesk.config import ExecutionMode, Settings
from evidencedesk.corpus.dataset import Dataset
from evidencedesk.corpus.search import SearchIndex
from evidencedesk.domain.models import (
    Brief,
    Plan,
    PlanStatus,
    ResearchScope,
    RunEvent,
    RunStatus,
    Subtask,
)
from evidencedesk.orchestration.budget import RunBudget
from evidencedesk.orchestration.graph import AgentSuite, budget_for, execute_plan

log = logging.getLogger(__name__)


class ServiceError(Exception):
    def __init__(self, status: int, code: str, message: str, details: Any = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details


def not_found(what: str, ident: str) -> ServiceError:
    return ServiceError(404, "not_found", f"{what} {ident!r} not found")


class SubtaskEdit(BaseModel):
    """Fields a reviewer may change. Scope, strategy and revision fields stay under code control."""

    model_config = ConfigDict(extra="forbid")

    id: str
    title: str | None = Field(default=None, min_length=3, max_length=120)
    objective: str | None = Field(default=None, min_length=3, max_length=600)
    attributes: list[str] | None = Field(default=None, min_length=1)
    enabled: bool | None = None
    max_searches: int | None = Field(default=None, ge=1, le=60)


class StoreSink:
    """Event sink that persists events and keeps the run's live budget snapshot current for the UI."""

    def __init__(self, store: Store, run_id: str, budget: RunBudget) -> None:
        self._store, self._run_id, self._budget = store, run_id, budget

    def emit(
        self, type_: str, message: str, *, subtask_id: str | None = None, round_: int | None = None, **data: Any
    ) -> None:
        self._store.add_event(
            self._run_id,
            {
                "ts": datetime.now(UTC),
                "type": type_,
                "message": message,
                "subtask_id": subtask_id,
                "round": round_,
                "data": data,
            },
        )
        self._store.update_run(self._run_id, budget=self._budget.snapshot())


class ResearchService:
    def __init__(
        self,
        *,
        settings: Settings,
        dataset: Dataset,
        index: SearchIndex,
        store: Store,
        gateway: AnthropicGateway | None = None,
    ) -> None:
        self.settings = settings
        self.dataset = dataset
        self.index = index
        self.store = store
        self._gateway = gateway
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._shutting_down = False
        self.vendor_names = {v: dataset.vendor_name(v) for v in dataset.vendors}

    @property
    def mode(self) -> ExecutionMode:
        return self.settings.mode

    def _live_gateway(self) -> AnthropicGateway:
        if self._gateway is None:
            self._gateway = AnthropicGateway(self.settings)
        return self._gateway

    # ------------------------------------------------------------------------------------------------ scope
    def scope_for_task(self, task_id: str) -> ResearchScope:
        task = self.dataset.tasks.get(task_id)
        if task is None:
            raise not_found("task", task_id)
        return ResearchScope(
            question=task.question,
            vendor_ids=list(task.vendor_ids),
            attributes=list(task.attributes),
            seats=task.seats,
            years=task.years,
            task_id=task.id,
        )

    def check_scope(self, scope: ResearchScope) -> None:
        unknown = [v for v in scope.vendor_ids if v not in self.dataset.vendors]
        if unknown:
            raise ServiceError(422, "invalid_scope", f"unknown vendor ids: {unknown}")

    # ------------------------------------------------------------------------------------------------ plans
    async def create_plan(self, scope: ResearchScope) -> Plan:
        self.check_scope(scope)
        now = datetime.now(UTC)
        notes: list[str] = []
        if self.mode is ExecutionMode.LIVE:
            planning_budget = budget_for(self.settings, "live")
            subtasks, planner, notes = await plan_with_fallback(
                LivePlanner(self._live_gateway(), self.settings),
                scope,
                self.settings,
                self.vendor_names,
                planning_budget,
            )
        else:
            subtasks, planner = rule_plan(scope, self.settings, self.vendor_names), "rule"
        notes += validate_subtasks(scope, subtasks, self.settings)
        plan = Plan(
            id=uuid.uuid4().hex,
            scope=scope,
            subtasks=subtasks,
            planner=planner,  # type: ignore[arg-type]
            notes=notes,
            created_at=now,
            updated_at=now,
        )
        self.store.save_plan(plan)
        return plan

    def get_plan(self, plan_id: str) -> Plan:
        plan = self.store.get_plan(plan_id)
        if plan is None:
            raise not_found("plan", plan_id)
        return plan

    def update_plan(self, plan_id: str, version: int, edits: list[SubtaskEdit]) -> Plan:
        plan = self.get_plan(plan_id)
        if version != plan.version:
            raise ServiceError(409, "stale_plan", f"plan is at version {plan.version}, edit was based on {version}")
        by_id = {s.id: s for s in plan.subtasks}
        unknown = [e.id for e in edits if e.id not in by_id]
        if unknown:
            raise ServiceError(422, "invalid_plan", f"unknown subtask ids: {unknown}")
        updated: list[Subtask] = []
        edit_map = {e.id: e for e in edits}
        for st in plan.subtasks:
            e = edit_map.get(st.id)
            if e is None:
                updated.append(st)
                continue
            changes = e.model_dump(exclude_none=True, exclude={"id"})
            try:
                updated.append(Subtask.model_validate({**st.model_dump(), **changes}))
            except ValueError as exc:
                raise ServiceError(422, "invalid_plan", f"subtask {st.id}: {exc}") from exc
        try:
            notes = validate_subtasks(plan.scope, updated, self.settings)
        except PlanValidationError as exc:
            raise ServiceError(422, "invalid_plan", str(exc)) from exc
        new = plan.model_copy(
            update={
                "subtasks": updated,
                "version": plan.version + 1,
                "status": PlanStatus.DRAFT,
                "approved_version": None,
                "notes": notes,
                "updated_at": datetime.now(UTC),
            }
        )
        self.store.save_plan(new)
        return new

    def approve_plan(self, plan_id: str, version: int) -> Plan:
        plan = self.get_plan(plan_id)
        if version != plan.version:
            raise ServiceError(
                409, "stale_plan", f"cannot approve version {version}; the plan is now at version {plan.version}"
            )
        new = plan.model_copy(
            update={"status": PlanStatus.APPROVED, "approved_version": plan.version, "updated_at": datetime.now(UTC)}
        )
        self.store.save_plan(new)
        return new

    # ------------------------------------------------------------------------------------------------- runs
    def _active(self) -> int:
        return sum(not t.done() for t in self._tasks.values())

    def start_run(self, plan_id: str, idempotency_key: str | None = None) -> tuple[RunRecord, bool]:
        plan = self.get_plan(plan_id)
        if plan.status is not PlanStatus.APPROVED or plan.approved_version != plan.version:
            raise ServiceError(409, "plan_not_approved", "approve the current plan version before starting research")
        now = datetime.now(UTC)
        record = RunRecord(
            id=uuid.uuid4().hex,
            plan_id=plan.id,
            plan_version=plan.version,
            mode=self.mode.value,
            status=RunStatus.QUEUED,
            idempotency_key=idempotency_key,
            created_at=now,
            updated_at=now,
        )
        if idempotency_key and (existing := self.store.find_run(plan.id, idempotency_key)) is not None:
            return existing, False  # a retried request must not start a second run (or hit the active-run limit)
        if self._active() >= self.settings.max_active_runs:
            raise ServiceError(
                429, "too_many_runs", f"at most {self.settings.max_active_runs} research runs may be active at once"
            )
        run, created = self.store.create_run(record)
        if created:
            self._spawn(run.id, plan)
        return run, created

    def _spawn(self, run_id: str, plan: Plan) -> None:
        task = asyncio.get_running_loop().create_task(self._execute(run_id, plan), name=f"run-{run_id}")
        self._tasks[run_id] = task

    def _suite(self, budget: RunBudget) -> AgentSuite:
        if self.mode is ExecutionMode.LIVE:
            gw = self._live_gateway()
            return AgentSuite(
                researcher=LiveResearcher(gw, self.settings, self.vendor_names, budget),
                narrative_writer=LiveNarrativeWriter(gw, self.settings, budget),
                mode="live",
            )
        return AgentSuite(researcher=ExtractiveResearcher(self.vendor_names), narrative_writer=None, mode="fixture")

    async def _execute(self, run_id: str, plan: Plan) -> None:
        budget = budget_for(self.settings, self.mode.value)
        sink = StoreSink(self.store, run_id, budget)
        self.store.update_run(run_id, status=RunStatus.RUNNING)
        sink.emit(
            "run_started",
            f"Research started in {self.mode.value} mode on plan v{plan.version} "
            f"({sum(s.enabled for s in plan.subtasks)} subtasks)",
            mode=self.mode.value,
        )
        latency = self.settings.fixture_latency_ms / 1000 if self.mode is ExecutionMode.FIXTURE else 0.0
        try:
            outcome = await execute_plan(
                run_id=run_id,
                plan=plan,
                dataset=self.dataset,
                index=self.index,
                settings=self.settings,
                suite=self._suite(budget),
                sink=sink,
                budget=budget,
                latency_s=latency,
                reuse=lambda rnd, sid: self.store.get_worker_result(run_id, rnd, sid),
                persist=lambda res: self.store.save_worker_result(run_id, res),
            )
        except asyncio.CancelledError:
            if self._shutting_down:  # server stopping: keep the run resumable rather than user-cancelled
                self.store.update_run(run_id, status=RunStatus.INTERRUPTED, budget=budget.snapshot())
                sink.emit("run_interrupted", "Server shutting down; run can be resumed")
            else:
                self.store.update_run(run_id, status=RunStatus.CANCELLED, budget=budget.snapshot())
                sink.emit("run_cancelled", "Run cancelled by user")
            raise
        except TimeoutError:
            msg = f"run exceeded the {self.settings.run_timeout_s:.0f}s time limit"
            self.store.update_run(run_id, status=RunStatus.FAILED, error=msg, budget=budget.snapshot())
            sink.emit("run_failed", msg)
            return
        except Exception as exc:  # top-level boundary of a background task: record, never crash the server
            log.exception("run %s failed", run_id)
            msg = f"{type(exc).__name__}: {exc}"
            self.store.update_run(run_id, status=RunStatus.FAILED, error=msg, budget=budget.snapshot())
            sink.emit("run_failed", f"Run failed — {msg}")
            return
        self.store.update_run(run_id, status=outcome.status, budget=outcome.brief.budget, brief=outcome.brief)
        sink.emit("run_completed", f"Run {outcome.status.value}: brief ready", status=outcome.status.value)

    def get_run(self, run_id: str) -> RunRecord:
        run = self.store.get_run(run_id)
        if run is None:
            raise not_found("run", run_id)
        return run

    def list_runs(self, limit: int = 20) -> list[RunRecord]:
        return self.store.list_runs(limit)

    def events(self, run_id: str, after: int) -> list[RunEvent]:
        self.get_run(run_id)
        return self.store.events(run_id, after)

    def report(self, run_id: str) -> Brief:
        run = self.get_run(run_id)
        if run.brief is None:
            raise ServiceError(409, "report_not_ready", f"run is {run.status.value}; no brief available yet")
        return run.brief

    async def cancel_run(self, run_id: str) -> RunRecord:
        run = self.get_run(run_id)
        task = self._tasks.get(run_id)
        if task is None or task.done():
            raise ServiceError(409, "not_running", f"run is {run.status.value}")
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return self.get_run(run_id)

    def resume_run(self, run_id: str) -> RunRecord:
        run = self.get_run(run_id)
        if run.status not in (RunStatus.INTERRUPTED, RunStatus.FAILED):
            raise ServiceError(
                409, "not_resumable", f"only interrupted or failed runs can resume (run is {run.status.value})"
            )
        if run_id in self._tasks and not self._tasks[run_id].done():
            raise ServiceError(409, "already_running", "run is already executing")
        if self._active() >= self.settings.max_active_runs:
            raise ServiceError(429, "too_many_runs", "too many active runs")
        plan = self.get_plan(run.plan_id)
        if plan.version != run.plan_version:
            raise ServiceError(409, "plan_changed", "the plan was edited after this run started; start a new run")
        self.store.update_run(run_id, status=RunStatus.QUEUED)
        self.store.add_event(
            run_id,
            {
                "ts": datetime.now(UTC),
                "type": "run_resumed",
                "message": "Resuming: completed worker results will be reused",
                "data": {},
            },
        )
        self._spawn(run_id, plan)
        return self.get_run(run_id)

    async def wait(self, run_id: str) -> None:
        """Await a background run (tests and CLI)."""
        task = self._tasks.get(run_id)
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    async def shutdown(self) -> None:
        self._shutting_down = True
        for task in self._tasks.values():
            task.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
