"""Bounded delegation of subtasks to research workers.

* At most ``max_concurrency`` (≤ 3) workers run at once — an ``asyncio.Semaphore`` gates entry and the run budget
  asserts the invariant and records the observed peak.
* Each worker has its own timeout; a timeout, provider error or exhausted budget ends only that worker, keeping the
  claims it had already gathered (they are still validated by the critic).
* Run cancellation propagates as ``CancelledError`` through the task group and is never swallowed.
* Completed worker results are persisted as they finish so an interrupted run can resume without redoing them.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Protocol

from evidencedesk.agents.tools import ResearchTools, SearchAllowanceExceededError, WorkerOutput
from evidencedesk.corpus.search import SearchIndex
from evidencedesk.domain.models import SearchRecord, Subtask, WorkerResult, WorkerStatus
from evidencedesk.orchestration.budget import BudgetExceededError, RunBudget
from evidencedesk.orchestration.events import EventSink

log = logging.getLogger(__name__)


class Researcher(Protocol):
    async def run(self, tools: ResearchTools) -> WorkerOutput: ...


class WorkerProviderError(RuntimeError):
    """A provider failure inside a worker that should fail that worker, not the run."""


ReuseLookup = Callable[[int, str], WorkerResult | None]
PersistResult = Callable[[WorkerResult], None]


class Coordinator:
    def __init__(
        self,
        *,
        researcher: Researcher,
        index: SearchIndex,
        budget: RunBudget,
        sink: EventSink,
        worker_timeout_s: float,
        latency_s: float = 0.0,
        reuse: ReuseLookup | None = None,
        persist: PersistResult | None = None,
    ) -> None:
        self._researcher = researcher
        self._index = index
        self._budget = budget
        self._sink = sink
        self._timeout = worker_timeout_s
        self._latency = latency_s
        self._reuse = reuse
        self._persist = persist
        self._sem = asyncio.Semaphore(budget.max_concurrency)

    def _on_search(self, worker_id: str, record: SearchRecord) -> None:
        self._sink.emit(
            "tool_call",
            f"search “{record.query}” → {len(record.result_passage_ids)} passage(s)"
            + (f", {len(record.flagged_passage_ids)} flagged" if record.flagged_passage_ids else ""),
            subtask_id=worker_id,
            query=record.query,
            results=record.result_passage_ids,
            flagged=record.flagged_passage_ids,
            tool_calls_used=self._budget.tool_calls,
        )

    async def run_round(self, subtasks: list[Subtask]) -> list[WorkerResult]:
        enabled = [s for s in subtasks if s.enabled]
        for st in enabled:
            self._sink.emit(
                "worker_queued",
                f"{st.title} queued",
                subtask_id=st.id,
                round_=st.round,
                cells=len(st.cells()),
                max_searches=st.max_searches,
                strategy=st.strategy.value,
            )
        results: list[WorkerResult | None] = [None] * len(enabled)

        async def run_slot(i: int, st: Subtask) -> None:
            results[i] = await self._run_one(st)

        async with asyncio.TaskGroup() as tg:
            for i, st in enumerate(enabled):
                tg.create_task(run_slot(i, st))
        return [r for r in results if r is not None]

    async def _run_one(self, st: Subtask) -> WorkerResult:
        if self._reuse is not None and (cached := self._reuse(st.round, st.id)) is not None:
            self._sink.emit(
                "worker_reused",
                f"{st.title}: reused result from before the interruption",
                subtask_id=st.id,
                round_=st.round,
                claims=len(cached.claims),
            )
            return cached
        async with self._sem:
            self._budget.worker_started()
            self._sink.emit(
                "worker_started",
                f"{st.title} started",
                subtask_id=st.id,
                round_=st.round,
                active_workers=self._budget.active_workers,
            )
            tools = ResearchTools(
                index=self._index,
                subtask=st,
                worker_id=st.id,
                budget=self._budget,
                latency_s=self._latency,
                on_search=self._on_search,
            )
            t0 = time.perf_counter()
            status, error, output = WorkerStatus.COMPLETED, None, WorkerOutput(uncertainty=[])
            try:
                output = await asyncio.wait_for(self._researcher.run(tools), timeout=self._timeout)
            except TimeoutError:
                status, error = WorkerStatus.TIMED_OUT, f"exceeded {self._timeout:.0f}s worker timeout"
            except BudgetExceededError as exc:
                status, error = WorkerStatus.BUDGET_EXHAUSTED, str(exc)
            except SearchAllowanceExceededError as exc:
                output.uncertainty.append(f"Search allowance exhausted: {exc}.")
            except WorkerProviderError as exc:
                status, error = WorkerStatus.FAILED, str(exc)
            finally:
                self._budget.worker_finished()
            result = WorkerResult(
                subtask_id=st.id,
                round=st.round,
                status=status,
                claims=list(tools.claims),
                searches=list(tools.searches),
                uncertainty=output.uncertainty,
                error=error,
                usage=output.usage,
                duration_ms=round((time.perf_counter() - t0) * 1000),
            )
        level = "worker_completed" if status is WorkerStatus.COMPLETED else "worker_failed"
        self._sink.emit(
            level,
            f"{st.title}: {status.value} — {len(result.claims)} claim(s), "
            f"{len(result.searches)} search(es)" + (f" ({error})" if error else ""),
            subtask_id=st.id,
            round_=st.round,
            status=status.value,
            claims=len(result.claims),
            searches=len(result.searches),
            duration_ms=result.duration_ms,
            uncertainty=result.uncertainty[:5],
        )
        if self._persist is not None and status is WorkerStatus.COMPLETED:
            self._persist(result)
        return result
