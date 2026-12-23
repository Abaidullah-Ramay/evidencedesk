"""Command-line entry point: ``evidencedesk <command>``.

seed      generate the fictional dataset and verify it against data/manifest.json
api       run the FastAPI server (127.0.0.1:8106 by default)
ui        run the Streamlit work surface (127.0.0.1:8506 by default)
demo      run one seeded task in-process and write the Markdown brief (fixture mode unless configured)
eval      evaluate pipeline vs. single-pass baseline on a split
smoke     drive a running API end to end: plan → approve → run → report
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from evidencedesk.config import PROJECT_ROOT, ExecutionMode, get_settings, live_credentials_present


def _seed(args: argparse.Namespace) -> int:
    from evidencedesk.corpus.dataset import DatasetError, seed

    settings = get_settings()
    try:
        manifest = seed(settings.data_dir, update_manifest=args.update_manifest)
    except DatasetError as exc:
        print(f"seed failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, **manifest}, indent=2))
    return 0


def _api(_: argparse.Namespace) -> int:
    import uvicorn

    from evidencedesk.api.app import create_app

    s = get_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run(create_app(s), host=s.api_host, port=s.api_port, log_level="info")
    return 0


def _ui(_: argparse.Namespace) -> int:
    s = get_settings()
    env = {**os.environ, "EVIDENCEDESK_API_BASE_URL": s.api_base_url}
    cmd = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(PROJECT_ROOT / "ui" / "app.py"),
        "--server.address",
        s.ui_host,
        "--server.port",
        str(s.ui_port),
        "--server.headless",
        "true",
        "--browser.gatherUsageStats",
        "false",
        "--client.toolbarMode",
        "minimal",
    ]
    return subprocess.call(cmd, env=env)  # noqa: S603 - fixed argv built from settings, no shell


def _require_live_ok(confirm: bool) -> str | None:
    if not confirm:
        return "live mode spends real API credits: re-run with --confirm-spend to proceed"
    if not live_credentials_present():
        return "no Anthropic credentials: set ANTHROPIC_API_KEY or run `ant auth login`"
    return None


def _demo(args: argparse.Namespace) -> int:
    from evidencedesk.agents.extractive import ExtractiveResearcher
    from evidencedesk.agents.planner import rule_plan
    from evidencedesk.corpus.dataset import load_dataset
    from evidencedesk.corpus.search import SearchIndex
    from evidencedesk.domain.models import Plan, PlanStatus, ResearchScope
    from evidencedesk.orchestration.events import ListSink
    from evidencedesk.orchestration.graph import AgentSuite, execute_plan
    from evidencedesk.report.markdown import render_markdown

    s = get_settings()
    ds = load_dataset(s.data_dir)
    task = ds.tasks.get(args.task)
    if task is None:
        print(f"unknown task {args.task!r}; choose from {', '.join(ds.tasks)}", file=sys.stderr)
        return 2
    names = {v: ds.vendor_name(v) for v in ds.vendors}
    scope = ResearchScope(
        question=task.question,
        vendor_ids=list(task.vendor_ids),
        attributes=list(task.attributes),
        seats=task.seats,
        years=task.years,
        task_id=task.id,
    )
    now = datetime.now(UTC)
    plan = Plan(
        id="demo",
        scope=scope,
        subtasks=rule_plan(scope, s, names),
        planner="rule",
        status=PlanStatus.APPROVED,
        approved_version=1,
        created_at=now,
        updated_at=now,
    )
    sink = ListSink()
    outcome = asyncio.run(
        execute_plan(
            run_id=f"demo-{task.id}",
            plan=plan,
            dataset=ds,
            index=SearchIndex(ds),
            settings=s,
            suite=AgentSuite(ExtractiveResearcher(names), None, "fixture"),
            sink=sink,
        )
    )
    for e in sink.events:
        if e.type in {
            "round_started",
            "worker_started",
            "worker_completed",
            "worker_failed",
            "critic_report",
            "revision_requested",
            "synthesis_completed",
        }:
            print(f"[{e.type:>19}] {e.message}")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_markdown(outcome.brief), encoding="utf-8")
    b = outcome.brief.budget
    print(
        f"\nstatus={outcome.status.value} tool_calls={b.tool_calls_used}/{b.tool_calls_max} "
        f"peak_workers={b.peak_concurrency}/{b.max_concurrency} rounds={b.rounds_used}/{b.max_rounds}"
    )
    print(f"brief written to {out}")
    return 0


def _eval(args: argparse.Namespace) -> int:
    from evidencedesk.corpus.dataset import load_dataset
    from evidencedesk.evaluation.runner import evaluate

    s = get_settings()
    if args.mode == "live" and (err := _require_live_ok(args.confirm_spend)):
        print(err, file=sys.stderr)
        return 2
    metrics = asyncio.run(
        evaluate(
            dataset=load_dataset(s.data_dir),
            settings=s,
            split=args.split,
            out_dir=Path(args.out),
            mode=args.mode,
            limit=args.limit,
        )
    )
    print(
        json.dumps(
            {"agent": metrics["agent"], "baseline": metrics["baseline"], "process": metrics["process"]}, indent=2
        )
    )
    print(f"report written to {Path(args.out) / 'report.md'}")
    return 0


def _smoke(args: argparse.Namespace) -> int:
    """HTTP end-to-end check against a running API (fixture or live)."""
    import httpx

    base = args.base_url.rstrip("/")
    with httpx.Client(base_url=base, timeout=30) as c:
        ready = c.get("/readyz")
        print("readyz", ready.status_code, ready.json().get("checks"))
        ready.raise_for_status()
        plan = c.post("/plans", json={"task_id": args.task}).raise_for_status().json()
        print(f"plan {plan['id']} v{plan['version']} planner={plan['planner']} subtasks={len(plan['subtasks'])}")
        c.post(f"/plans/{plan['id']}/approve", json={"version": plan["version"]}).raise_for_status()
        run = (
            c.post(
                "/research-runs", json={"plan_id": plan["id"]}, headers={"Idempotency-Key": f"smoke-{int(time.time())}"}
            )
            .raise_for_status()
            .json()
        )
        deadline = time.monotonic() + args.timeout
        while run["status"] in ("queued", "running") and time.monotonic() < deadline:
            time.sleep(0.5)
            run = c.get(f"/research-runs/{run['id']}").raise_for_status().json()
        print(f"run {run['id']} status={run['status']} budget={run['budget']}")
        if run["status"] not in ("completed", "partial"):
            print(f"smoke failed: run ended {run['status']} ({run.get('error')})", file=sys.stderr)
            return 1
        md = c.get(f"/research-runs/{run['id']}/report.md").raise_for_status().text
        events = c.get(f"/research-runs/{run['id']}/events").raise_for_status().json()
        print(f"report.md {len(md)} chars, {len(events)} events; first line: {md.splitlines()[0]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="evidencedesk", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("seed", help="generate and verify the synthetic dataset")
    p.add_argument("--update-manifest", action="store_true", help="re-baseline data/manifest.json (deliberate change)")
    p.set_defaults(fn=_seed)
    sub.add_parser("api", help="run the API server").set_defaults(fn=_api)
    sub.add_parser("ui", help="run the Streamlit UI").set_defaults(fn=_ui)
    p = sub.add_parser("demo", help="run one seeded task in-process (fixture) and write the brief")
    p.add_argument("--task", default="T01")
    p.add_argument("--out", default=str(PROJECT_ROOT / ".runtime" / "demo-brief.md"))
    p.set_defaults(fn=_demo)
    p = sub.add_parser("eval", help="evaluate pipeline vs. baseline")
    p.add_argument("--split", choices=["dev", "holdout", "all"], default="dev")
    p.add_argument("--out", default=str(PROJECT_ROOT / ".runtime" / "eval"))
    p.add_argument("--mode", choices=[m.value for m in ExecutionMode], default="fixture")
    p.add_argument("--limit", type=int, default=None, help="evaluate only the first N tasks (useful for live)")
    p.add_argument("--confirm-spend", action="store_true", help="required for --mode live")
    p.set_defaults(fn=_eval)
    p = sub.add_parser("smoke", help="end-to-end check against a running API")
    p.add_argument("--base-url", default=get_settings().api_base_url)
    p.add_argument("--task", default="T01")
    p.add_argument("--timeout", type=float, default=120)
    p.set_defaults(fn=_smoke)
    args = parser.parse_args(argv)
    code: int = args.fn(args)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
