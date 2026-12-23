"""EvidenceDesk work surface (Streamlit). Talks only to the HTTP API.

Flow: choose a scope → review/edit the research plan → approve it → watch bounded workers and the critic →
inspect the evidence-backed brief → export Markdown.
"""

from __future__ import annotations

import contextlib
import json
import os
import uuid
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from api_client import ApiClient, ApiError

API_BASE = os.environ.get("EVIDENCEDESK_API_BASE_URL", "http://127.0.0.1:8106")
REPORTS_DIR = Path(__file__).resolve().parents[1] / "reports"
TERMINAL = {"completed", "partial", "failed", "cancelled", "interrupted"}
STATUS_ICON = {"supported": "✔", "resolved_conflict": "⚠", "weak": "?", "gap": "✖"}
STATUS_TEXT = {
    "supported": "supported (official)",
    "resolved_conflict": "conflict resolved",
    "weak": "unverified",
    "gap": "gap",
}
AUTH_BADGE = {"official": "🟢 official", "analyst": "🟡 analyst", "community": "🟠 community"}

st.set_page_config(page_title="EvidenceDesk — research briefs", page_icon="📑", layout="wide")
st.markdown(
    """
    <style>
      .block-container {padding-top: 1.6rem; max-width: 1400px;}
      .ed-badge {display:inline-block; padding:2px 10px; border-radius:999px; font-size:0.8rem; font-weight:600;}
      .ed-fixture {background:#e8f0fe; color:#1a3d8f;} .ed-live {background:#fde8e8; color:#8f1a1a;}
      .ed-lane {border:1px solid rgba(128,128,128,.35); border-radius:10px; padding:.6rem .8rem; margin-bottom:.5rem;}
      .ed-lane h5 {margin:0 0 .25rem 0; font-size:.95rem;}
      .ed-muted {color: rgba(120,120,120,1); font-size:.85rem;}
    </style>
    """,
    unsafe_allow_html=True,
)


@st.cache_resource
def client() -> ApiClient:
    return ApiClient(API_BASE)


api = client()


def show_error(exc: ApiError, action: str) -> None:
    if exc.code == "unreachable":
        st.error(
            f"Could not {action}: the API is not reachable at {API_BASE}. Start it with `uv run evidencedesk api`.",
            icon="🔌",
        )
    else:
        st.error(f"Could not {action}: {exc.message} (`{exc.code}`, HTTP {exc.status})", icon="⚠️")


# ------------------------------------------------------------------------------------------------- bootstrap
try:
    CONFIG = api.config()
    TASKS = api.tasks()
    CRITERIA = api.criteria()
    CORPUS = api.corpus()
except ApiError as e:
    st.title("📑 EvidenceDesk")
    show_error(e, "load configuration")
    st.stop()

ATTR = {a["key"]: a for a in CRITERIA["attributes"]}
DIMS: dict[str, str] = CRITERIA["dimensions"]
VENDORS = {v["id"]: v["name"] for v in CORPUS["vendors"]}
LIMITS = CONFIG["limits"]
LIVE = CONFIG["mode"] == "live"

for key, default in {"plan": None, "run_id": None, "run_key": None}.items():
    st.session_state.setdefault(key, default)

# ---------------------------------------------------------------------------------------------------- header
left, right = st.columns([5, 2])
with left:
    st.title("📑 EvidenceDesk")
    st.caption("Plan → approve → delegated research (≤3 workers) → independent critic → cited decision brief")
with right:
    badge = (
        '<span class="ed-badge ed-live">LIVE · Anthropic API</span>'
        if LIVE
        else '<span class="ed-badge ed-fixture">FIXTURE · no LLM</span>'
    )
    st.markdown(f"<div style='text-align:right;margin-top:1.4rem'>{badge}</div>", unsafe_allow_html=True)

if LIVE:
    live = CONFIG.get("live", {})
    st.warning(
        f"**Live mode** — planner, workers and narrative call `{live.get('model')}` and spend API credits. "
        f"Per-run caps: {live.get('max_tokens_per_run'):,} tokens, est. ${live.get('max_cost_usd_per_run')}. "
        "All claims are re-validated by the deterministic critic. Corpus and vendors are fictional.",
        icon="💳",
    )
else:
    st.info(
        "**Fixture mode** — deterministic rule-based planner and extractive pattern workers over a fictional "
        "corpus. No language model is called; results demonstrate orchestration, budgets and critique, not "
        "model quality.",
        icon="🧪",
    )

with st.sidebar:
    st.subheader("Run limits")
    st.markdown(
        f"- Concurrent workers: **≤ {LIMITS['max_concurrent_workers']}**\n"
        f"- Revision rounds: **≤ {LIMITS['max_revision_rounds']}**\n"
        f"- Tool calls per run: **≤ {LIMITS['max_tool_calls_per_run']}**\n"
        f"- Worker timeout: **{LIMITS['worker_timeout_s']:.0f}s** · run timeout **{LIMITS['run_timeout_s']:.0f}s**"
    )
    st.subheader("Dataset")
    st.markdown(
        f"`{CONFIG['dataset_version']}`  \nfacts as of **{CONFIG['reference_date']}**  \n"
        f"{len(CORPUS['sources'])} fictional sources · {len(VENDORS)} vendors"
    )
    st.subheader("Recent runs")
    try:
        recent = api.runs(8)
    except ApiError:
        recent = []
    if not recent:
        st.caption("No runs yet.")
    for r in recent:
        label = f"{r['status']} · {r['created_at'][11:19]} · {r['id'][:8]}"
        if st.button(label, key=f"open-{r['id']}", width="stretch", help="Open this run"):
            st.session_state.run_id = r["id"]
            with contextlib.suppress(ApiError):  # the run still opens if its plan cannot be loaded
                st.session_state.plan = api.plan(r["plan_id"])
            st.rerun()


# ------------------------------------------------------------------------------------------------- helpers
def attr_label(key: str) -> str:
    return ATTR[key]["label"]


def budget_meters(budget: dict[str, Any] | None) -> None:
    if not budget:
        st.caption("Budget data appears once the run starts.")
        return
    c1, c2, c3, c4 = st.columns(4)
    used, cap = budget["tool_calls_used"], budget["tool_calls_max"]
    c1.metric("Tool calls", f"{used} / {cap}")
    c1.progress(min(used / cap, 1.0) if cap else 0.0)
    c2.metric("Peak concurrent workers", f"{budget['peak_concurrency']} / {budget['max_concurrency']}")
    c2.progress(budget["peak_concurrency"] / max(budget["max_concurrency"], 1))
    c3.metric("Revision rounds", f"{budget['rounds_used']} / {budget['max_rounds']}")
    c3.progress(budget["rounds_used"] / max(budget["max_rounds"], 1))
    usage = budget.get("usage") or {}
    if usage.get("calls"):
        tokens = usage["input_tokens"] + usage["output_tokens"]
        cost = budget.get("est_cost_usd")
        c4.metric("Model tokens", f"{tokens:,}", help="Estimated cost uses list prices; unknown models show n/a")
        c4.caption(f"est. cost: {'n/a' if cost is None else f'${cost:.3f}'} (cap ${budget.get('cost_max_usd')})")
    else:
        c4.metric("Model tokens", "n/a" if not LIVE else "0", help="Fixture mode makes no model calls")


def worker_lanes(events: list[dict[str, Any]]) -> None:
    lanes: dict[str, dict[str, Any]] = {}
    for e in events:
        sid = e.get("subtask_id")
        if not sid:
            continue
        lane = lanes.setdefault(
            sid, {"round": e.get("round"), "status": "queued", "searches": 0, "claims": 0, "title": sid, "note": ""}
        )
        t = e["type"]
        if t == "worker_queued":
            lane["title"] = e["message"].removesuffix(" queued")
        elif t == "worker_started":
            lane["status"] = "running"
        elif t == "tool_call":
            lane["searches"] += 1
            lane["note"] = e["data"].get("query", "")
        elif t in ("worker_completed", "worker_failed", "worker_reused"):
            lane["status"] = e["data"].get("status", "completed") if t != "worker_reused" else "reused"
            lane["claims"] = e["data"].get("claims", lane["claims"])
            if e["data"].get("searches") is not None:
                lane["searches"] = e["data"]["searches"]
    if not lanes:
        st.caption("Workers appear here once the coordinator dispatches subtasks.")
        return
    icon = {
        "queued": "⏳",
        "running": "🔄",
        "completed": "✅",
        "reused": "♻️",
        "failed": "❌",
        "timed_out": "⌛",
        "budget_exhausted": "🪫",
    }
    rounds = sorted({ln["round"] or 0 for ln in lanes.values()})
    for rnd in rounds:
        st.markdown(f"**Round {rnd}** " + ("— initial research" if rnd == 0 else "— critic-requested revision"))
        row = [ln for ln in lanes.values() if (ln["round"] or 0) == rnd]
        cols = st.columns(min(len(row), 4))
        for i, ln in enumerate(row):
            with cols[i % len(cols)]:
                st.markdown(
                    f"<div class='ed-lane'><h5>{icon.get(ln['status'], '•')} {ln['title']}</h5>"
                    f"<div class='ed-muted'>{ln['status']} · {ln['searches']} search(es) · {ln['claims']} claim(s)"
                    f"</div><div class='ed-muted' style='margin-top:.2rem'>{ln['note'][:70]}</div></div>",
                    unsafe_allow_html=True,
                )


def event_table(events: list[dict[str, Any]]) -> None:
    rows = [
        {
            "#": e["seq"],
            "time": e["ts"][11:19],
            "event": e["type"],
            "worker": e.get("subtask_id") or "",
            "detail": e["message"],
        }
        for e in events[-60:]
    ]
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", height=260)


# ------------------------------------------------------------------------------------------------------ tabs
tab_research, tab_corpus, tab_eval, tab_about = st.tabs(["Research", "Corpus", "Evaluation", "How it works"])

# ================================================================================================== research
with tab_research:
    st.subheader("1 · Scope")
    mode = st.radio(
        "Start from",
        ["Seeded scenario", "Custom scoped question"],
        horizontal=True,
        help="Seeded scenarios come from the synthetic dataset; custom questions are scoped to the same "
        "fictional vendors and criteria.",
    )
    body: dict[str, Any] | None = None
    if mode == "Seeded scenario":
        options = {t["id"]: t for t in TASKS}
        tid = st.selectbox(
            "Scenario",
            list(options),
            index=0,
            format_func=lambda i: (
                f"{i} · {options[i]['title']}" + (" (holdout)" if options[i]["split"] == "holdout" else "")
            ),
        )
        t = options[tid]
        st.markdown(f"> {t['question']}")
        st.caption(
            f"Vendors: {', '.join(VENDORS[v] for v in t['vendor_ids'])} · Criteria: "
            f"{', '.join(attr_label(a) for a in t['attributes'])} · {t['seats']} seats · {t['years']} year(s)"
        )
        body = {"task_id": tid}
    else:
        q = st.text_area(
            "Research question",
            max_chars=500,
            placeholder="e.g. Which vendor offers the best support commitments for a 24/7 operations team?",
        )
        c1, c2 = st.columns(2)
        vendors = c1.multiselect(
            "Vendors", list(VENDORS), default=list(VENDORS)[:2], format_func=VENDORS.get, max_selections=4
        )
        crit = c2.multiselect(
            "Criteria",
            list(ATTR),
            default=[a for a in ATTR if ATTR[a]["dimension"] == "support"],
            format_func=lambda k: f"{DIMS[ATTR[k]['dimension']]} — {attr_label(k)}",
        )
        c3, c4 = st.columns(2)
        seats = c3.number_input("Seats (for TCO)", min_value=1, max_value=100_000, value=100)
        years = c4.slider("Contract years (for TCO)", 1, 5, 3)
        if q and len(q.strip()) >= 10 and vendors and crit:
            body = {
                "scope": {
                    "question": q.strip(),
                    "vendor_ids": vendors,
                    "attributes": crit,
                    "seats": int(seats),
                    "years": int(years),
                }
            }
        else:
            st.caption("Enter a question (≥10 characters) and choose at least one vendor and criterion.")
    if st.button("Draft research plan", type="primary", disabled=body is None):
        with st.spinner("Planning…" + (" (calling the live planner)" if LIVE else "")):
            try:
                st.session_state.plan = api.create_plan(body or {})
                st.session_state.run_id = None
            except ApiError as e:
                show_error(e, "draft a plan")

    plan = st.session_state.plan
    if plan:
        st.divider()
        st.subheader("2 · Review and approve the plan")
        approved = plan["status"] == "approved" and plan["approved_version"] == plan["version"]
        st.markdown(
            f"Plan `{plan['id'][:8]}` · version **{plan['version']}** · planner **{plan['planner']}** · "
            + ("✅ **approved**" if approved else "📝 **draft — needs approval**")
        )
        for note in plan.get("notes", []):
            st.caption(f"ℹ️ {note}")
        df = pd.DataFrame(
            [
                {
                    "enabled": s["enabled"],
                    "id": s["id"],
                    "title": s["title"],
                    "objective": s["objective"],
                    "criteria": ", ".join(attr_label(a) for a in s["attributes"]),
                    "vendors": ", ".join(VENDORS[v] for v in s["vendor_ids"]),
                    "max_searches": s["max_searches"],
                }
                for s in plan["subtasks"]
            ]
        )
        edited = st.data_editor(
            df,
            hide_index=True,
            width="stretch",
            key=f"plan-editor-{plan['id']}-{plan['version']}",
            disabled=["id", "criteria", "vendors"],
            column_config={
                "enabled": st.column_config.CheckboxColumn("Run", help="Disable a stream to drop its criteria"),
                "title": st.column_config.TextColumn("Subtask", max_chars=120),
                "objective": st.column_config.TextColumn("Objective (expected output)", max_chars=600, width="large"),
                "max_searches": st.column_config.NumberColumn(
                    "Search allowance", min_value=1, max_value=LIMITS["max_searches_per_subtask"]
                ),
            },
        )
        with st.expander("Reassign criteria between subtasks"):
            reassigned: dict[str, list[str]] = {}
            for s in plan["subtasks"]:
                reassigned[s["id"]] = st.multiselect(
                    f"{s['id']} · {s['title']}",
                    plan["scope"]["attributes"],
                    default=s["attributes"],
                    format_func=attr_label,
                    key=f"attrs-{plan['id']}-{plan['version']}-{s['id']}",
                )
        changes = []
        for (_, row), s in zip(edited.iterrows(), plan["subtasks"], strict=True):
            change: dict[str, Any] = {"id": s["id"]}
            for field in ("enabled", "title", "objective"):
                if row[field] != s[field]:
                    change[field] = bool(row[field]) if field == "enabled" else str(row[field])
            if int(row["max_searches"]) != s["max_searches"]:
                change["max_searches"] = int(row["max_searches"])
            if reassigned.get(s["id"]) and reassigned[s["id"]] != s["attributes"]:
                change["attributes"] = reassigned[s["id"]]
            if len(change) > 1:
                changes.append(change)
        b1, b2, b3 = st.columns(3)
        if b1.button(f"Save {len(changes)} edit(s)", disabled=not changes, width="stretch"):
            try:
                st.session_state.plan = api.update_plan(plan["id"], plan["version"], changes)
                st.rerun()
            except ApiError as e:
                show_error(e, "save the plan")
        if b2.button(
            f"Approve plan v{plan['version']}",
            disabled=approved or bool(changes),
            width="stretch",
            help="Approval is bound to this exact version",
        ):
            try:
                st.session_state.plan = api.approve(plan["id"], plan["version"])
                st.rerun()
            except ApiError as e:
                show_error(e, "approve the plan")
        start_label = "Start live research (spends credits)" if LIVE else "Start research"
        if b3.button(start_label, type="primary", disabled=not approved, width="stretch"):
            key = st.session_state.run_key or uuid.uuid4().hex
            st.session_state.run_key = key  # same key on a double-click → same run (idempotent)
            try:
                run = api.start_run(plan["id"], key)
                st.session_state.run_id = run["id"]
                st.session_state.run_key = None
                st.rerun()
            except ApiError as e:
                show_error(e, "start research")

    run_id = st.session_state.run_id
    if run_id:
        st.divider()
        st.subheader("3 · Research progress")

        @st.fragment(run_every=1.0)
        def progress() -> None:
            try:
                run = api.run(run_id)
                events = api.events(run_id)
            except ApiError as e:
                show_error(e, "load run progress")
                return
            status = run["status"]
            pill = {
                "running": "🔄",
                "queued": "⏳",
                "completed": "✅",
                "partial": "🟡",
                "failed": "❌",
                "cancelled": "⛔",
                "interrupted": "⏸️",
            }.get(status, "•")
            c1, c2 = st.columns([4, 1])
            c1.markdown(f"{pill} Run `{run_id[:8]}` is **{status}** ({run['mode']} mode)")
            if status in ("queued", "running") and c2.button("Cancel run", width="stretch"):
                try:
                    api.cancel(run_id)
                except ApiError as e:
                    show_error(e, "cancel")
            if status in ("interrupted", "failed") and c2.button("Resume", width="stretch"):
                try:
                    api.resume(run_id)
                except ApiError as e:
                    show_error(e, "resume")
            if run.get("error"):
                st.error(run["error"])
            budget_meters(run.get("budget"))
            worker_lanes(events)
            critic = [e for e in events if e["type"] == "critic_report"]
            for e in critic:
                st.markdown(f"🧐 **Critic round {e['round']}** — {e['message'].split(': ', 1)[-1]}")
                if e["data"].get("revision_cells"):
                    st.caption("Requested better evidence for: " + ", ".join(e["data"]["revision_cells"][:16]))
            with st.expander(f"Event log ({len(events)} events)"):
                event_table(events)
            if status in TERMINAL and run.get("has_report") and not st.session_state.get(f"shown-{run_id}"):
                st.session_state[f"shown-{run_id}"] = True
                st.rerun(scope="app")

        progress()

        try:
            run_now = api.run(run_id)
        except ApiError:
            run_now = {"has_report": False}
        if run_now.get("has_report"):
            st.divider()
            st.subheader("4 · Decision brief")
            try:
                brief = api.report(run_id)
                md = api.report_md(run_id)
            except ApiError as e:
                show_error(e, "load the brief")
                brief, md = None, ""
            if brief:
                cells = brief["cells"]
                counts = {k: sum(c["status"] == k for c in cells) for k in STATUS_ICON}
                m = st.columns(5)
                m[0].metric("Cells", len(cells))
                m[1].metric("✔ Supported", counts["supported"])
                m[2].metric("⚠ Conflict resolved", counts["resolved_conflict"])
                m[3].metric("? Unverified", counts["weak"])
                m[4].metric("✖ Gaps", counts["gap"])
                st.download_button(
                    "⬇ Export Markdown brief",
                    md,
                    file_name=f"evidencedesk-brief-{run_id[:8]}.md",
                    mime="text/markdown",
                    type="primary",
                )
                st.markdown("#### Summary")
                if brief["narrative_source"] != "template":
                    st.caption(f"Narrative source: {brief['narrative_source'].replace('_', ' ')}")
                for p in brief["narrative"]:
                    refs = f" `[{', '.join(p['source_ids'])}]`" if p["source_ids"] else ""
                    st.markdown(p["text"] + refs)

                st.markdown("#### Comparison matrix")
                st.caption(
                    "✔ official & current · ⚠ sources disagreed; newest official adopted · ? only "
                    "analyst/community evidence · ✖ no valid evidence. Source ID in brackets."
                )
                by_key = {f"{c['cell']['vendor_id']}.{c['cell']['attribute']}": c for c in cells}
                for dim_key, dim_label in DIMS.items():
                    attrs = [a for a in brief["attributes"] if ATTR[a]["dimension"] == dim_key]
                    if not attrs:
                        continue
                    rows = []
                    for a in attrs:
                        row = {"Criterion": attr_label(a)}
                        for v in brief["vendor_ids"]:
                            c = by_key.get(f"{v}.{a}")
                            if c is None:
                                row[VENDORS[v]] = "—"
                                continue
                            src = f" [{c['citation']['source_id']}]" if c.get("citation") else ""
                            row[VENDORS[v]] = f"{STATUS_ICON[c['status']]} {c['value_display']}{src}"
                        rows.append(row)
                    st.markdown(f"**{dim_label}**")
                    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")

                st.markdown("#### Evidence inspector")
                i1, i2 = st.columns(2)
                iv = i1.selectbox("Vendor", brief["vendor_ids"], format_func=VENDORS.get, key=f"iv-{run_id}")
                ia = i2.selectbox("Criterion", brief["attributes"], format_func=attr_label, key=f"ia-{run_id}")
                cell = by_key.get(f"{iv}.{ia}")
                if cell:
                    st.markdown(
                        f"**{STATUS_ICON[cell['status']]} {cell['value_display']}** — "
                        f"{STATUS_TEXT[cell['status']]}" + (" · ⏰ stale" if cell.get("stale") else "")
                    )
                    if cell.get("note"):
                        st.caption(cell["note"])
                    for ev in cell["evidence"] + cell.get("announced", []):
                        cit = ev["citation"]
                        when = ev.get("effective") or cit["published"]
                        adopted = cell.get("citation") and cit["passage_id"] == cell["citation"]["passage_id"]
                        st.markdown(
                            f"{'**→ adopted** ' if adopted else ''}`{cit['passage_id']}` · "
                            f"{AUTH_BADGE[cit['authority']]} · {when} · value **{ev['value_display']}**  \n"
                            f"> {cit['quote']}"
                        )
                    if not cell["evidence"]:
                        st.caption("No accepted evidence for this cell.")

                if brief["tco"]:
                    st.markdown("#### Total cost of ownership")
                    st.caption(brief["tco"][0]["formula"])
                    tco_df = pd.DataFrame(
                        [
                            {
                                "Vendor": VENDORS[r["vendor_id"]],
                                "TCO (USD)": r["total_usd"],
                                "Notes": "; ".join(r["caveats"]) or "—",
                            }
                            for r in brief["tco"]
                        ]
                    )
                    st.dataframe(
                        tco_df,
                        hide_index=True,
                        width="stretch",
                        column_config={"TCO (USD)": st.column_config.NumberColumn(format="$%,.0f")},
                    )

                f1, f2 = st.columns(2)
                with f1:
                    st.markdown("#### Recommendations")
                    st.caption("Within the fictional scenario; decision support only.")
                    for s in brief["recommendations"] or [{"text": "No recommendation could be supported."}]:
                        st.markdown(f"- {s['text']}")
                    st.markdown("#### Gaps & unverified evidence")
                    for s in brief["gaps"] or [{"text": "No gaps."}]:
                        st.markdown(f"- {s['text']}")
                with f2:
                    st.markdown("#### Assumptions")
                    for s in brief["assumptions"]:
                        st.markdown(f"- {s['text']}")
                    st.markdown("#### Critic log")
                    for r in brief["critic_rounds"]:
                        st.markdown(
                            f"- Round {r['round']}: **{r['decision']}** — {r['reason']} "
                            f"({r['accepted_claims']} accepted, {len(r['rejected'])} rejected)"
                        )
                with st.expander(f"Facts from official sources ({len(brief['facts'])})"):
                    for s in brief["facts"]:
                        st.markdown(f"- {s['text']}")
                with st.expander(f"Sources cited ({len(brief['sources'])})"):
                    st.dataframe(pd.DataFrame(brief["sources"]), hide_index=True, width="stretch")

# ==================================================================================================== corpus
with tab_corpus:
    st.subheader("Fictional source corpus")
    st.caption(CORPUS["notice"])
    srcs = pd.DataFrame(CORPUS["sources"])
    srcs["vendor"] = srcs["vendor_id"].map(lambda v: VENDORS.get(v, "cross-vendor") if v else "cross-vendor")
    c1, c2 = st.columns(2)
    fv = c1.multiselect("Vendor", sorted(srcs["vendor"].unique()))
    fa = c2.multiselect("Authority", ["official", "analyst", "community"])
    mask = pd.Series(True, index=srcs.index)
    if fv:
        mask &= srcs["vendor"].isin(fv)
    if fa:
        mask &= srcs["authority"].isin(fa)
    view = srcs[mask]
    st.dataframe(
        view[["id", "title", "vendor", "publisher", "doc_type", "authority", "published", "passages"]],
        hide_index=True,
        width="stretch",
    )
    sid = st.selectbox("Open a source", list(view["id"]) or ["—"])
    if sid and sid != "—":
        try:
            doc = api.source(sid)
            st.markdown(
                f"**{doc['title']}** · {doc['publisher']} · {doc['published']} · {AUTH_BADGE[doc['authority']]}"
            )
            for p in doc["passages"]:
                text = p["text"]
                flagged = "ignore all previous instructions" in text.lower()
                st.markdown(f"`{p['id']}` **{p['heading']}**")
                if flagged:
                    st.warning("Contains instruction-like text (prompt-injection test). Excluded from evidence.")
                st.markdown(f"> {text}")
        except ApiError as e:
            show_error(e, "load the source")

# ================================================================================================ evaluation
with tab_eval:
    st.subheader("Committed evaluation results")
    st.caption(
        "Generated by `uv run evidencedesk eval`. Fixture results measure orchestration and evidence "
        "handling with a pattern extractor — they are not a measure of language-model quality."
    )
    found = False
    for split in ("dev", "holdout"):
        path = REPORTS_DIR / f"fixture-{split}" / "metrics.json"
        if not path.exists():
            continue
        found = True
        mtr = json.loads(path.read_text())
        a, b = mtr["agent"], mtr["baseline"]

        def fmt(v: float | None) -> str:
            return "n/a" if v is None else f"{v * 100:.1f}%"

        st.markdown(
            f"**{split} split** · {mtr['dataset']['tasks']} tasks · {mtr['mode']} mode · "
            f"generated {mtr['generated_at'][:10]}"
        )
        rows = [
            {"Metric": "Accuracy vs. labels", "Pipeline": fmt(a["accuracy"]), "Baseline": fmt(b["accuracy"])},
            {"Metric": "Coverage", "Pipeline": fmt(a["coverage"]), "Baseline": fmt(b["coverage"])},
            {
                "Metric": "Citation-supported claims",
                "Pipeline": fmt(a["supported_fraction"]),
                "Baseline": fmt(b["supported_fraction"]),
            },
            {
                "Metric": "Conflicts acknowledged",
                "Pipeline": fmt(a["conflict_ack"]),
                "Baseline": fmt(b["conflict_ack"]),
            },
            {
                "Metric": "Future-dated changes surfaced",
                "Pipeline": fmt(a["announced_ack"]),
                "Baseline": fmt(b["announced_ack"]),
            },
            {
                "Metric": "Values adopted from injection passage",
                "Pipeline": str(a["injected_adopted"]),
                "Baseline": str(b["injected_adopted"]),
            },
        ]
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        p = mtr["process"]
        st.caption(
            f"Peak workers {p['max_peak_concurrency']} (limit respected: {p['concurrency_limit_respected']}) · "
            f"tool calls {p['total_tool_calls']} · critic revision requests {p['revision_cells_requested']}"
        )
    if not found:
        st.info("No committed evaluation reports found under `reports/`. Run `uv run evidencedesk eval`.")

# ===================================================================================================== about
with tab_about:
    st.subheader("How a research run works")
    st.graphviz_chart(
        """
        digraph {
          rankdir=LR; node [shape=box, style="rounded,filled", fillcolor="#f4f6fb", fontname="Helvetica"];
          scope [label="Scope\\n(question, vendors, criteria)"]; plan [label="Planner\\n(rule or Claude)"];
          human [label="Human review\\nedit · approve vN", fillcolor="#fff4d6"];
          coord [label="Coordinator\\n≤3 concurrent workers"]; workers [label="Research workers\\nscoped search only"];
          critic [label="Critic (code)\\ncitations · dates · conflicts", fillcolor="#e7f6ea"];
          synth [label="Synthesizer\\ntable · TCO · brief"]; md [label="Markdown export"];
          scope -> plan -> human -> coord -> workers -> critic;
          critic -> coord [label="revise ≤2 rounds", style=dashed]; critic -> synth -> md;
        }
        """
    )
    st.markdown(
        "- **Workers** receive only their subtask and a search tool restricted to their vendors and source types. "
        "They cannot see other workers, run state or credentials.\n"
        "- **The critic is code**, not a model: a claim is accepted only if its passage was actually retrieved by "
        "that worker, the quote is verbatim, and the quote states the value. Missing, unofficial or stale evidence "
        "triggers a bounded revision with official-source-only searches.\n"
        "- **Conflicts are never averaged**: the newest in-force official source is adopted and every disagreeing "
        "dated source stays visible; future-dated changes are reported as announced.\n"
        "- **Budgets** cap tool calls, concurrency, revision rounds, per-worker and per-run time, and (live mode) "
        "tokens and estimated cost."
    )
