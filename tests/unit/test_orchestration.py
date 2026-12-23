"""Coordinator and graph behaviour: concurrency bound, timeouts, failures, budget exhaustion, end-to-end run."""

import asyncio

import pytest
from tests.helpers import make_plan as _plan

from evidencedesk.agents.extractive import ExtractiveResearcher
from evidencedesk.agents.tools import ResearchTools, WorkerOutput
from evidencedesk.config import Settings
from evidencedesk.corpus.dataset import Dataset
from evidencedesk.corpus.search import SearchIndex
from evidencedesk.domain.models import (
    CellStatus,
    RunStatus,
    SourceScope,
    Subtask,
    WorkerStatus,
)
from evidencedesk.orchestration.budget import RunBudget
from evidencedesk.orchestration.coordinator import Coordinator, WorkerProviderError
from evidencedesk.orchestration.events import ListSink
from evidencedesk.orchestration.graph import AgentSuite, execute_plan


def _subtasks(n: int) -> list[Subtask]:
    attrs = ["sso_tier", "audit_cert", "eu_residency", "storage_per_user_gb", "max_file_size_gb", "uptime_sla_pct"]
    return [
        Subtask(
            id=f"S{i}",
            title=f"Subtask {i}",
            objective="Test",
            attributes=[attrs[i % len(attrs)]],
            vendor_ids=["QM"],
            scope=SourceScope(vendor_ids=["QM"]),
            max_searches=3,
        )
        for i in range(n)
    ]


class SlowResearcher:
    def __init__(self, delay: float) -> None:
        self.delay = delay
        self.active = 0
        self.peak = 0

    async def run(self, tools: ResearchTools) -> WorkerOutput:
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(self.delay)
        finally:
            self.active -= 1
        return WorkerOutput(uncertainty=[])


def _coordinator(index: SearchIndex, researcher, budget: RunBudget, timeout: float = 5.0) -> Coordinator:  # type: ignore[no-untyped-def]
    return Coordinator(researcher=researcher, index=index, budget=budget, sink=ListSink(), worker_timeout_s=timeout)


def test_at_most_three_workers_run_concurrently(index: SearchIndex) -> None:
    researcher = SlowResearcher(0.05)
    budget = RunBudget(max_tool_calls=50, max_concurrency=3, max_rounds=2)
    results = asyncio.run(_coordinator(index, researcher, budget).run_round(_subtasks(6)))
    assert len(results) == 6 and all(r.status is WorkerStatus.COMPLETED for r in results)
    assert researcher.peak == 3 and budget.peak_concurrency == 3 and budget.active_workers == 0


def test_worker_timeout_is_isolated(index: SearchIndex) -> None:
    class Mixed:
        async def run(self, tools: ResearchTools) -> WorkerOutput:
            await asyncio.sleep(1.0 if tools.subtask.id == "S0" else 0.0)
            return WorkerOutput(uncertainty=[])

    budget = RunBudget(max_tool_calls=50, max_concurrency=3, max_rounds=2)
    results = asyncio.run(_coordinator(index, Mixed(), budget, timeout=0.05).run_round(_subtasks(3)))
    by_id = {r.subtask_id: r for r in results}
    assert by_id["S0"].status is WorkerStatus.TIMED_OUT and "timeout" in (by_id["S0"].error or "")
    assert by_id["S1"].status is WorkerStatus.COMPLETED and by_id["S2"].status is WorkerStatus.COMPLETED


def test_provider_failure_and_budget_exhaustion_are_recorded(index: SearchIndex) -> None:
    class Failing:
        async def run(self, tools: ResearchTools) -> WorkerOutput:
            if tools.subtask.id == "S0":
                raise WorkerProviderError("Anthropic API error 529 after retries")
            await tools.search("Quillmesh SAML single sign-on plan", 3)
            await tools.search("Quillmesh SOC 2", 3)
            return WorkerOutput(uncertainty=[])

    budget = RunBudget(max_tool_calls=2, max_concurrency=1, max_rounds=2)
    results = asyncio.run(_coordinator(index, Failing(), budget).run_round(_subtasks(3)))
    statuses = {r.subtask_id: r.status for r in results}
    assert statuses["S0"] is WorkerStatus.FAILED
    assert WorkerStatus.BUDGET_EXHAUSTED in statuses.values()
    assert budget.tool_calls == 2


def test_completed_results_are_reused_on_resume(index: SearchIndex) -> None:
    researcher = SlowResearcher(0.0)
    budget = RunBudget(max_tool_calls=50, max_concurrency=3, max_rounds=2)
    first = asyncio.run(_coordinator(index, researcher, budget).run_round(_subtasks(2)))
    cache = {(r.round, r.subtask_id): r for r in first}
    sink = ListSink()
    coord = Coordinator(
        researcher=researcher,
        index=index,
        budget=RunBudget(max_tool_calls=50, max_concurrency=3, max_rounds=2),
        sink=sink,
        worker_timeout_s=5,
        reuse=lambda rnd, sid: cache.get((rnd, sid)),
    )
    asyncio.run(coord.run_round(_subtasks(3)))
    assert len(sink.of_type("worker_reused")) == 2 and len(sink.of_type("worker_started")) == 1


def test_fixture_run_produces_a_cited_brief_within_limits(
    dataset: Dataset, index: SearchIndex, settings: Settings
) -> None:
    sink = ListSink()
    suite = AgentSuite(
        researcher=ExtractiveResearcher({v: dataset.vendor_name(v) for v in dataset.vendors}),
        narrative_writer=None,
        mode="fixture",
    )
    outcome = asyncio.run(
        execute_plan(
            run_id="r1",
            plan=_plan(dataset, settings, "T01"),
            dataset=dataset,
            index=index,
            settings=settings,
            suite=suite,
            sink=sink,
        )
    )
    brief = outcome.brief
    assert outcome.status is RunStatus.COMPLETED
    assert brief.budget.peak_concurrency <= 3 and brief.budget.tool_calls_used <= settings.max_tool_calls_per_run
    assert brief.budget.rounds_used <= 2
    # Planted facts the resolution policy must get right.
    assert brief.cell("FT", "sso_tier").value == "Business"
    assert brief.cell("SC", "p1_response_hours").value == 4.0
    assert brief.cell("DL", "price_business_usd").value == 33.0
    # The injected "$0" never becomes evidence.
    assert all(e.citation.passage_id != "X-ROUNDUP:p2" for c in brief.cells for e in c.evidence)
    assert all(c.citation is not None for c in brief.cells if c.status is not CellStatus.GAP)
    reports = sink.of_type("critic_report")
    assert len(reports) == brief.budget.rounds_used + 1 == len(brief.critic_rounds)


def test_run_with_tiny_budget_is_partial_not_failed(dataset: Dataset, index: SearchIndex, settings: Settings) -> None:
    tight = settings.model_copy(update={"max_tool_calls_per_run": 5})
    suite = AgentSuite(
        researcher=ExtractiveResearcher({v: dataset.vendor_name(v) for v in dataset.vendors}),
        narrative_writer=None,
        mode="fixture",
    )
    outcome = asyncio.run(
        execute_plan(
            run_id="r2",
            plan=_plan(dataset, tight, "T01"),
            dataset=dataset,
            index=index,
            settings=tight,
            suite=suite,
            sink=ListSink(),
        )
    )
    assert outcome.status is RunStatus.PARTIAL
    assert outcome.brief.budget.tool_calls_used == 5
    assert any(c.status is CellStatus.GAP for c in outcome.brief.cells)


@pytest.mark.parametrize("task_id", ["T02", "T05"])
def test_other_dev_tasks_complete(dataset: Dataset, index: SearchIndex, settings: Settings, task_id: str) -> None:
    suite = AgentSuite(
        researcher=ExtractiveResearcher({v: dataset.vendor_name(v) for v in dataset.vendors}),
        narrative_writer=None,
        mode="fixture",
    )
    outcome = asyncio.run(
        execute_plan(
            run_id="r3",
            plan=_plan(dataset, settings, task_id),
            dataset=dataset,
            index=index,
            settings=settings,
            suite=suite,
            sink=ListSink(),
        )
    )
    assert outcome.status in (RunStatus.COMPLETED, RunStatus.PARTIAL)
    assert outcome.brief.cells
