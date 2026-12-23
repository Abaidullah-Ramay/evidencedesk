"""Evaluation runner: full pipeline vs. single-pass baseline on a dataset split.

Human plan approval is simulated (the generated plan is approved unchanged) and recorded as such in the report.
Fixture runs use zero simulated latency, so their latency figures measure local orchestration cost only.
"""

from __future__ import annotations

import json
import platform
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evidencedesk import __version__
from evidencedesk.adapters.anthropic_gateway import AnthropicGateway
from evidencedesk.agents.extractive import ExtractiveResearcher
from evidencedesk.agents.live import LiveNarrativeWriter, LivePlanner, LiveResearcher, plan_with_fallback
from evidencedesk.agents.planner import rule_plan
from evidencedesk.config import Settings
from evidencedesk.corpus.dataset import Dataset
from evidencedesk.corpus.search import SearchIndex
from evidencedesk.domain.models import Plan, PlanStatus, ResearchScope, ResearchTask
from evidencedesk.evaluation.baseline import BASELINE_TOP_K, run_baseline
from evidencedesk.evaluation.scoring import TaskScore, aggregate, cells_from_baseline, cells_from_brief, score
from evidencedesk.orchestration.events import ListSink
from evidencedesk.orchestration.graph import AgentSuite, budget_for, execute_plan
from evidencedesk.report.markdown import render_markdown


@dataclass
class TaskRun:
    task: ResearchTask
    agent: TaskScore
    baseline: TaskScore
    status: str
    latency_ms: int
    budget: dict[str, Any]
    revisions_requested: int
    claims_rejected: int
    planner: str


def _scope(task: ResearchTask) -> ResearchScope:
    return ResearchScope(
        question=task.question,
        vendor_ids=list(task.vendor_ids),
        attributes=list(task.attributes),
        seats=task.seats,
        years=task.years,
        task_id=task.id,
    )


async def evaluate(
    *,
    dataset: Dataset,
    settings: Settings,
    split: str,
    out_dir: Path,
    mode: str = "fixture",
    limit: int | None = None,
    gateway: AnthropicGateway | None = None,
) -> dict[str, Any]:
    index = SearchIndex(dataset)
    names = {v: dataset.vendor_name(v) for v in dataset.vendors}
    tasks = [t for t in dataset.tasks.values() if split == "all" or t.split == split][: limit or None]
    runs: list[TaskRun] = []
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "briefs").mkdir(exist_ok=True)
    started = datetime.now(UTC)
    for task in tasks:
        scope = _scope(task)
        budget = budget_for(settings, mode)
        if mode == "live":
            gw = gateway or AnthropicGateway(settings)
            subtasks, planner, _ = await plan_with_fallback(LivePlanner(gw, settings), scope, settings, names, budget)
            suite = AgentSuite(
                LiveResearcher(gw, settings, names, budget), LiveNarrativeWriter(gw, settings, budget), "live"
            )
        else:
            subtasks, planner = rule_plan(scope, settings, names), "rule"
            suite = AgentSuite(ExtractiveResearcher(names), None, "fixture")
        now = datetime.now(UTC)
        plan = Plan(
            id=f"eval-{task.id}",
            scope=scope,
            subtasks=subtasks,
            planner=planner,  # type: ignore[arg-type]
            status=PlanStatus.APPROVED,
            approved_version=1,
            created_at=now,
            updated_at=now,
            notes=["approval simulated by the evaluation runner"],
        )
        t0 = time.perf_counter()
        outcome = await execute_plan(
            run_id=f"eval-{task.id}",
            plan=plan,
            dataset=dataset,
            index=index,
            settings=settings,
            suite=suite,
            sink=ListSink(),
            budget=budget,
            latency_s=0.0,
        )
        latency = round((time.perf_counter() - t0) * 1000)
        brief = outcome.brief
        (out_dir / "briefs" / f"{task.id}.md").write_text(render_markdown(brief), encoding="utf-8")
        runs.append(
            TaskRun(
                task=task,
                agent=score(task, cells_from_brief(brief), dataset),
                baseline=score(task, cells_from_baseline(run_baseline(scope, dataset, index)), dataset),
                status=outcome.status.value,
                latency_ms=latency,
                budget=brief.budget.model_dump(mode="json"),
                revisions_requested=sum(len(r.revision_cells) for r in brief.critic_rounds),
                claims_rejected=sum(len(r.rejected) for r in brief.critic_rounds),
                planner=planner,
            )
        )

    usage_in = sum(r.budget["usage"]["input_tokens"] for r in runs)
    usage_out = sum(r.budget["usage"]["output_tokens"] for r in runs)
    costs = [r.budget["est_cost_usd"] for r in runs]
    metrics: dict[str, Any] = {
        "generated_at": started.isoformat(),
        "evidencedesk_version": __version__,
        "python": platform.python_version(),
        "mode": mode,
        "mode_note": (
            "fixture: deterministic rule planner + extractive pattern workers; NO language model. Measures "
            "orchestration, budgets, critique and conflict handling — not model reading quality."
        )
        if mode == "fixture"
        else f"live: Anthropic models {settings.model} / {settings.worker_model}",
        "approval": "simulated (generated plan approved unchanged)",
        "dataset": {
            "version": dataset.version,
            "content_sha256": dataset.content_sha256,
            "reference_date": dataset.reference_date.isoformat(),
            "split": split,
            "tasks": len(runs),
        },
        "config": {
            "max_concurrent_workers": settings.max_concurrent_workers,
            "max_revision_rounds": settings.max_revision_rounds,
            "max_tool_calls_per_run": settings.max_tool_calls_per_run,
            "max_searches_per_subtask": settings.max_searches_per_subtask,
            "baseline": f"single retrieval, top {BASELINE_TOP_K} passages, first value per cell, same extractor",
        },
        "agent": aggregate([r.agent for r in runs]),
        "baseline": aggregate([r.baseline for r in runs]),
        "process": {
            "runs_completed": sum(r.status == "completed" for r in runs),
            "runs_partial": sum(r.status == "partial" for r in runs),
            "max_peak_concurrency": max((r.budget["peak_concurrency"] for r in runs), default=None),
            "concurrency_limit_respected": all(
                r.budget["peak_concurrency"] <= r.budget["max_concurrency"] for r in runs
            ),
            "tool_budget_respected": all(r.budget["tool_calls_used"] <= r.budget["tool_calls_max"] for r in runs),
            "revision_rounds_respected": all(r.budget["rounds_used"] <= r.budget["max_rounds"] for r in runs),
            "total_tool_calls": sum(r.budget["tool_calls_used"] for r in runs),
            "revision_cells_requested": sum(r.revisions_requested for r in runs),
            "claims_rejected_by_critic": sum(r.claims_rejected for r in runs),
            "latency_ms_p50": sorted(r.latency_ms for r in runs)[len(runs) // 2] if runs else None,
            "latency_ms_max": max((r.latency_ms for r in runs), default=None),
            "tokens": {"input": usage_in, "output": usage_out} if mode == "live" else "unavailable (no model)",
            "est_cost_usd": round(sum(c for c in costs if c is not None), 4)
            if mode == "live" and all(c is not None for c in costs)
            else "unavailable",
        },
    }
    per_task = [
        {
            "task_id": r.task.id,
            "split": r.task.split,
            "title": r.task.title,
            "status": r.status,
            "latency_ms": r.latency_ms,
            "planner": r.planner,
            "budget": r.budget,
            "revisions_requested": r.revisions_requested,
            "claims_rejected": r.claims_rejected,
            "agent": r.agent.as_dict(),
            "baseline": r.baseline.as_dict(),
        }
        for r in runs
    ]
    (out_dir / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    (out_dir / "per_task.jsonl").write_text("".join(json.dumps(p) + "\n" for p in per_task), encoding="utf-8")
    (out_dir / "report.md").write_text(render_report(metrics, per_task), encoding="utf-8")
    return metrics


def _pct(v: Any) -> str:
    return "n/a" if v is None else f"{v * 100:.1f}%"


def render_report(metrics: dict[str, Any], per_task: list[dict[str, Any]]) -> str:
    a, b = metrics["agent"], metrics["baseline"]
    ta, tb = a["totals"], b["totals"]
    p = metrics["process"]
    lines = [
        f"# Evaluation — {metrics['dataset']['split']} split ({metrics['mode']} mode)",
        "",
        f"- Generated: {metrics['generated_at']} · EvidenceDesk {metrics['evidencedesk_version']}",
        f"- Dataset: `{metrics['dataset']['version']}` sha256 `{metrics['dataset']['content_sha256'][:16]}` · "
        f"reference date {metrics['dataset']['reference_date']} · {metrics['dataset']['tasks']} task(s)",
        f"- Mode: {metrics['mode_note']}",
        f"- Plan approval: {metrics['approval']}",
        "",
        "| Metric | Pipeline | Single-pass baseline |",
        "|---|---|---|",
        f"| Coverage (cells with a value) | {_pct(a['coverage'])} ({ta['reported']}/{ta['required']}) | "
        f"{_pct(b['coverage'])} ({tb['reported']}/{tb['required']}) |",
        f"| Accuracy vs. labels | {_pct(a['accuracy'])} ({ta['correct']}/{ta['required']}) | "
        f"{_pct(b['accuracy'])} ({tb['correct']}/{tb['required']}) |",
        f"| Citation-supported claims | {_pct(a['supported_fraction'])} ({ta['supported_claims']}/"
        f"{ta['cited_claims']}) | {_pct(b['supported_fraction'])} ({tb['supported_claims']}/{tb['cited_claims']}) |",
        f"| Reported values citing official sources | {_pct(a['official_rate'])} ({ta['official_cited']}/"
        f"{ta['reported']}) | {_pct(b['official_rate'])} ({tb['official_cited']}/{tb['reported']}) |",
        f"| Conflicts acknowledged (≥2 dated sources) | {_pct(a['conflict_ack'])} ({ta['conflicts_acknowledged']}/"
        f"{ta['conflicts_expected']}) | {_pct(b['conflict_ack'])} ({tb['conflicts_acknowledged']}/"
        f"{tb['conflicts_expected']}) |",
        f"| Future-dated changes surfaced | {_pct(a['announced_ack'])} ({ta['announced_acknowledged']}/"
        f"{ta['announced_expected']}) | {_pct(b['announced_ack'])} ({tb['announced_acknowledged']}/"
        f"{tb['announced_expected']}) |",
        f"| Values adopted from injection passage | {a['injected_adopted']} | {b['injected_adopted']} |",
        "",
        "## Process limits",
        "",
        f"- Runs completed: {p['runs_completed']}/{len(per_task)} (partial: {p['runs_partial']})",
        f"- Peak concurrent workers: {p['max_peak_concurrency']} (limit respected: {p['concurrency_limit_respected']})",
        f"- Tool-call budget respected: {p['tool_budget_respected']} · revision-round limit respected: "
        f"{p['revision_rounds_respected']}",
        f"- Tool calls: {p['total_tool_calls']} · critic revision requests: {p['revision_cells_requested']} cells · "
        f"claims rejected by critic: {p['claims_rejected_by_critic']}",
        f"- Latency per task: p50 {p['latency_ms_p50']} ms, max {p['latency_ms_max']} ms · tokens: {p['tokens']} · "
        f"cost: {p['est_cost_usd']}",
        "",
        "## Per task",
        "",
        "| Task | Status | Agent accuracy | Baseline accuracy | Conflicts (agent / baseline) | Tool calls | "
        "Revision cells |",
        "|---|---|---|---|---|---|---|",
    ]
    for t in per_task:
        ag, bl = t["agent"], t["baseline"]
        lines.append(
            f"| {t['task_id']} {t['title']} | {t['status']} | {ag['correct']}/{ag['required']} | "
            f"{bl['correct']}/{bl['required']} | {ag['conflicts_acknowledged']}/{ag['conflicts_expected']} / "
            f"{bl['conflicts_acknowledged']}/{bl['conflicts_expected']} | {t['budget']['tool_calls_used']} | "
            f"{t['revisions_requested']} |"
        )
    lines += ["", "## Pipeline errors (per cell)", ""]
    errs = [(t["task_id"], e) for t in per_task for e in t["agent"]["errors"]]
    if not errs:
        lines.append("_None observed in this split._")
    for tid, e in errs:
        lines.append(
            f"- {tid} `{e['cell']}` — {e['kind']}: "
            + ", ".join(f"{k}={v}" for k, v in e.items() if k not in ("cell", "kind"))
        )
    lines.append("")
    return "\n".join(lines)
