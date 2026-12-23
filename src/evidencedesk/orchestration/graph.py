"""The research loop as a LangGraph state machine.

    START → research → critique ─┬─(revise, round ≤ max)→ research
                                 └─(otherwise)──────────→ synthesize → END

Planning and human approval happen *before* this graph runs (see ``services.research``): the graph only ever receives
an approved plan. Routing and round limits are code; the critic's decision is re-checked here (defence in depth) and
LangGraph's ``recursion_limit`` is a final backstop against a looping bug.
"""

from __future__ import annotations

import asyncio
import operator
from dataclasses import dataclass
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from evidencedesk.agents.critic import review
from evidencedesk.agents.synthesizer import NarrativeWriter, synthesize
from evidencedesk.config import Settings
from evidencedesk.corpus.dataset import Dataset
from evidencedesk.corpus.search import SearchIndex
from evidencedesk.domain.models import (
    Brief,
    CellAssessment,
    CellRef,
    CriticReport,
    Plan,
    RunStatus,
    Subtask,
    WorkerResult,
    WorkerStatus,
)
from evidencedesk.orchestration.budget import RunBudget
from evidencedesk.orchestration.coordinator import Coordinator, PersistResult, Researcher, ReuseLookup
from evidencedesk.orchestration.events import EventSink

RECURSION_LIMIT = 20


class ResearchState(TypedDict, total=False):
    round: int
    pending: list[Subtask]
    executed: Annotated[list[Subtask], operator.add]
    results: Annotated[list[WorkerResult], operator.add]
    critic_reports: Annotated[list[CriticReport], operator.add]
    assessments: dict[str, CellAssessment]
    accepted_count: int | None
    decision: str
    brief: Brief
    narrative_error: str | None


@dataclass
class AgentSuite:
    """Mode-specific components plugged into the same graph."""

    researcher: Researcher
    narrative_writer: NarrativeWriter | None
    mode: str  # "fixture" or "live"


@dataclass
class RunOutcome:
    status: RunStatus
    brief: Brief
    results: list[WorkerResult]
    narrative_error: str | None


def build_graph(
    *,
    run_id: str,
    plan: Plan,
    dataset: Dataset,
    coordinator: Coordinator,
    budget: RunBudget,
    sink: EventSink,
    suite: AgentSuite,
    flagged: frozenset[str],
) -> CompiledStateGraph[Any, Any, Any, Any]:
    required = [
        CellRef(vendor_id=c.vendor_id, attribute=c.attribute) for s in plan.subtasks if s.enabled for c in s.cells()
    ]
    max_rounds = budget.max_rounds

    async def research(state: ResearchState) -> dict[str, Any]:
        rnd = state["round"]
        pending = state["pending"]
        sink.emit(
            "round_started",
            f"Round {rnd}: dispatching {len(pending)} subtask(s) to ≤{budget.max_concurrency} concurrent workers",
            round_=rnd,
        )
        results = await coordinator.run_round(pending)
        budget.rounds_used = rnd
        return {"results": results, "executed": pending, "pending": []}

    async def critique(state: ResearchState) -> dict[str, Any]:
        rnd = state["round"]
        outcome = review(
            required=required,
            executed=state["executed"],
            results=state["results"],
            round_=rnd,
            max_rounds=max_rounds,
            dataset=dataset,
            flagged=flagged,
            reference=dataset.reference_date,
            previous_accepted=state.get("accepted_count"),
        )
        report = outcome.report
        pending = outcome.revision_subtasks
        if report.decision == "revise" and budget.exhausted_reason:
            report = report.model_copy(
                update={
                    "decision": "synthesize",
                    "revision_cells": [],
                    "reason": f"Budget exhausted ({budget.exhausted_reason}); no further revision possible.",
                }
            )
            pending = []
        sink.emit(
            "critic_report",
            f"Critic round {rnd}: {report.decision} — {report.reason}",
            round_=rnd,
            accepted=report.accepted_claims,
            rejected=len(report.rejected),
            issues={k: sum(i.kind == k for i in report.issues) for k in {i.kind for i in report.issues}},
            revision_cells=[c.key for c in report.revision_cells],
        )
        for st in pending:
            sink.emit(
                "revision_requested",
                f"{st.title}: {len(st.cells())} cell(s) via {st.strategy.value}",
                subtask_id=st.id,
                round_=st.round,
                cells=[c.key for c in st.cells()],
            )
        return {
            "critic_reports": [report],
            "assessments": outcome.assessments,
            "accepted_count": report.accepted_claims,
            "pending": pending,
            "decision": report.decision,
            "round": rnd + 1 if report.decision == "revise" else rnd,
        }

    def route(state: ResearchState) -> str:
        if state["decision"] == "revise" and state["pending"] and state["round"] <= max_rounds:
            return "research"
        return "synthesize"

    async def synthesize_node(state: ResearchState) -> dict[str, Any]:
        brief, narrative_error = await synthesize(
            run_id=run_id,
            title=f"Research brief: {plan.scope.question}",
            scope=plan.scope,
            dataset=dataset,
            assessments=state["assessments"],
            critic_rounds=state["critic_reports"],
            budget=budget.snapshot(),
            mode=suite.mode,
            narrative_writer=suite.narrative_writer,
        )
        if narrative_error:
            sink.emit("narrative_rejected", f"Model narrative rejected ({narrative_error}); template used instead")
        sink.emit(
            "synthesis_completed",
            f"Brief synthesized: {len(brief.cells)} cells, {len(brief.sources)} sources",
            narrative_source=brief.narrative_source,
        )
        return {"brief": brief, "narrative_error": narrative_error}

    g = StateGraph(ResearchState)
    g.add_node("research", research)
    g.add_node("critique", critique)
    g.add_node("synthesize", synthesize_node)
    g.add_edge(START, "research")
    g.add_edge("research", "critique")
    g.add_conditional_edges("critique", route, {"research": "research", "synthesize": "synthesize"})
    g.add_edge("synthesize", END)
    return g.compile(name="evidencedesk-research")


async def execute_plan(
    *,
    run_id: str,
    plan: Plan,
    dataset: Dataset,
    index: SearchIndex,
    settings: Settings,
    suite: AgentSuite,
    sink: EventSink,
    budget: RunBudget | None = None,
    latency_s: float = 0.0,
    reuse: ReuseLookup | None = None,
    persist: PersistResult | None = None,
) -> RunOutcome:
    """Run an approved plan end to end and return the brief plus a run status."""
    budget = budget or budget_for(settings, suite.mode)
    coordinator = Coordinator(
        researcher=suite.researcher,
        index=index,
        budget=budget,
        sink=sink,
        worker_timeout_s=settings.worker_timeout_s,
        latency_s=latency_s,
        reuse=reuse,
        persist=persist,
    )
    graph = build_graph(
        run_id=run_id,
        plan=plan,
        dataset=dataset,
        coordinator=coordinator,
        budget=budget,
        sink=sink,
        suite=suite,
        flagged=index.flagged_passage_ids,
    )
    initial: ResearchState = {
        "round": 0,
        "pending": [s for s in plan.subtasks if s.enabled],
        "executed": [],
        "results": [],
        "critic_reports": [],
        "accepted_count": None,
    }
    final = await asyncio.wait_for(
        graph.ainvoke(initial, config={"recursion_limit": RECURSION_LIMIT}), timeout=settings.run_timeout_s
    )
    results: list[WorkerResult] = final["results"]
    degraded = any(r.status is not WorkerStatus.COMPLETED for r in results) or budget.exhausted_reason
    return RunOutcome(
        status=RunStatus.PARTIAL if degraded else RunStatus.COMPLETED,
        brief=final["brief"],
        results=results,
        narrative_error=final.get("narrative_error"),
    )


def budget_for(settings: Settings, mode: str) -> RunBudget:
    live = mode == "live"
    return RunBudget(
        max_tool_calls=settings.max_tool_calls_per_run,
        max_concurrency=settings.max_concurrent_workers,
        max_rounds=settings.max_revision_rounds,
        max_tokens=settings.max_tokens_per_run if live else None,
        max_cost_usd=settings.max_cost_usd_per_run if live else None,
    )
