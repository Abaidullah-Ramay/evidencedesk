"""Markdown export of a brief: self-contained, annotated and reproducible from the stored brief JSON."""

from __future__ import annotations

from evidencedesk.domain.catalog import ATTRIBUTES, DIMENSION_LABELS, Dimension
from evidencedesk.domain.models import Brief, CellStatus, Statement

STATUS_LABEL = {
    CellStatus.SUPPORTED: "✔ supported",
    CellStatus.RESOLVED_CONFLICT: "⚠ conflict resolved",
    CellStatus.WEAK: "? unverified",
    CellStatus.GAP: "✖ gap",
}


def _esc(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _refs(s: Statement) -> str:
    return f" [{', '.join(s.source_ids)}]" if s.source_ids else ""


def _bullets(items: list[Statement], empty: str) -> list[str]:
    return [f"- {_esc(s.text)}{_refs(s)}" for s in items] or [f"- _{empty}_"]


def render_markdown(brief: Brief) -> str:
    mode_note = (
        "**Fixture mode** — deterministic rule-based planner and extractive workers; no language model was called."
        if brief.mode == "fixture"
        else "**Live mode** — planner, research workers and narrative used the Anthropic API; every claim was "
        "re-validated by the deterministic critic."
    )
    names = brief.vendor_names
    lines = [
        f"# {_esc(brief.title)}",
        "",
        "> **Synthetic scenario.** All vendors, documents and figures are fictional and were generated for a "
        "portfolio demonstration. Nothing here is advice about real products.",
        "",
        f"- Question: {_esc(brief.question)}",
        f"- Run: `{brief.run_id}` · {mode_note}",
        f"- Facts as of: {brief.reference_date.isoformat()} · Dataset: `{brief.dataset_version}` · Generated: "
        f"{brief.generated_at.strftime('%Y-%m-%d %H:%M UTC')}",
        f"- Budget: {brief.budget.tool_calls_used}/{brief.budget.tool_calls_max} tool calls · peak "
        f"{brief.budget.peak_concurrency}/{brief.budget.max_concurrency} concurrent workers · "
        f"{brief.budget.rounds_used}/{brief.budget.max_rounds} revision rounds"
        + (
            f" · {brief.budget.usage.input_tokens + brief.budget.usage.output_tokens:,} tokens"
            if brief.budget.usage.calls
            else ""
        )
        + (f" · est. ${brief.budget.est_cost_usd:.2f}" if brief.budget.est_cost_usd is not None else ""),
        "",
        "## Summary",
        "",
    ]
    lines += [f"{_esc(p.text)}{_refs(p)}\n" for p in brief.narrative]
    if brief.narrative_source != "template":
        lines.append(f"_Narrative source: {brief.narrative_source.replace('_', ' ')}._\n")

    lines += ["## Comparison", ""]
    dims = [d for d in Dimension if any(ATTRIBUTES[a].dimension is d for a in brief.attributes)]
    for dim in dims:
        attrs = [a for a in brief.attributes if ATTRIBUTES[a].dimension is dim]
        lines += [
            f"### {DIMENSION_LABELS[dim]}",
            "",
            "| Criterion | " + " | ".join(names[v] for v in brief.vendor_ids) + " |",
            "|---|" + "---|" * len(brief.vendor_ids),
        ]
        for a in attrs:
            row = [ATTRIBUTES[a].label]
            for v in brief.vendor_ids:
                c = brief.cell(v, a)
                if c is None:
                    row.append("not researched")
                    continue
                ref = f" [{c.citation.source_id}]" if c.citation else ""
                row.append(f"{c.value_display}{ref}<br>{STATUS_LABEL[c.status]}")
            lines.append("| " + " | ".join(row) + " |")  # cell text is generated from typed values, no pipes
        lines.append("")

    conflicted = [c for c in brief.cells if c.conflicting or c.announced]
    lines += ["## Conflicting and dated evidence", ""]
    if not conflicted:
        lines.append("_No disagreeing sources were found among accepted evidence._")
    for c in conflicted:
        lines.append(f"**{names[c.cell.vendor_id]} — {ATTRIBUTES[c.cell.attribute].label}:** {_esc(c.note)}")
        for e in c.evidence:
            when = (e.effective or e.citation.published).isoformat()
            lines.append(
                f"  - {e.value_display} — {e.citation.source_id} ({e.citation.authority.value}, {when}): "
                f"“{_esc(e.citation.quote)}”"
            )
        for e in c.announced:
            lines.append(
                f"  - announced: {e.value_display} effective "
                f"{(e.effective or e.citation.published).isoformat()} — {e.citation.source_id}"
            )
    lines.append("")

    if brief.tco:
        lines += [
            "## Total cost of ownership",
            "",
            f"Formula: {brief.tco[0].formula}",
            "",
            "| Vendor | TCO (USD) | Notes |",
            "|---|---|---|",
        ]
        for tco_row in brief.tco:
            total = f"${tco_row.total_usd:,.0f}" if tco_row.total_usd is not None else "not computed"
            lines.append(f"| {names[tco_row.vendor_id]} | {total} | {_esc('; '.join(tco_row.caveats)) or '—'} |")
        lines.append("")

    lines += [
        "## Facts (official evidence)",
        "",
        *_bullets(brief.facts, "none"),
        "",
        "## Assumptions",
        "",
        *_bullets(brief.assumptions, "none"),
        "",
        "## Gaps and unverified evidence",
        "",
        *_bullets(brief.gaps, "no gaps"),
        "",
        "## Recommendations (fictional scenario; decision support only)",
        "",
        *_bullets(brief.recommendations, "no recommendation could be supported"),
        "",
    ]

    lines += ["## Critic log", ""]
    for r in brief.critic_rounds:
        lines.append(
            f"- Round {r.round}: **{r.decision}** — {_esc(r.reason)} Accepted {r.accepted_claims} claim(s), "
            f"rejected {len(r.rejected)}"
            + (f"; revision requested for {len(r.revision_cells)} cell(s)" if r.revision_cells else "")
            + "."
        )
        for rej in r.rejected[:10]:
            lines.append(f"  - rejected {rej.claim.cell.key} citing `{rej.claim.passage_id}`: {_esc(rej.reason)}")
    lines.append("")

    lines += ["## Sources", "", "| ID | Title | Publisher | Date | Type | Authority |", "|---|---|---|---|---|---|"]
    for s in brief.sources:
        lines.append(
            f"| {s.id} | {_esc(s.title)} | {_esc(s.publisher)} | {s.published.isoformat()} | "
            f"{s.doc_type.value.replace('_', ' ')} | {s.authority.value} |"
        )
    lines.append("")
    return "\n".join(lines)
