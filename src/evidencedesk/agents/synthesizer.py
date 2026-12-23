"""Synthesis: turn critic-approved cell assessments into a decision brief.

Everything except the narrative prose is computed deterministically from validated evidence: the comparison table,
facts, assumptions, gaps, TCO and recommendations. In live mode a model may write the narrative, but its output is
validated (it may only cite sources already in the evidence table) and replaced by the template on failure.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from evidencedesk.corpus.dataset import Dataset
from evidencedesk.domain.catalog import ATTRIBUTES, DIMENSION_LABELS, Dimension, label_in_sentence
from evidencedesk.domain.models import (
    Brief,
    BudgetSnapshot,
    CellAssessment,
    CellStatus,
    CriticReport,
    ResearchScope,
    SourceRef,
    Statement,
    TcoRow,
)
from evidencedesk.domain.policy import compute_tco

NarrativeWriter = Callable[["BriefDraft"], Awaitable[list[Statement]]]


class NarrativeRejectedError(ValueError):
    """Model-written narrative failed validation; the template narrative is used instead."""


class BriefDraft:
    """Everything the narrative may draw on — and the only sources it may cite."""

    def __init__(
        self,
        scope: ResearchScope,
        dataset: Dataset,
        cells: list[CellAssessment],
        tco: list[TcoRow],
        facts: list[Statement],
        gaps: list[Statement],
        recommendations: list[Statement],
        critic_rounds: list[CriticReport],
    ) -> None:
        self.scope = scope
        self.dataset = dataset
        self.cells = cells
        self.tco = tco
        self.facts = facts
        self.gaps = gaps
        self.recommendations = recommendations
        self.critic_rounds = critic_rounds

    @property
    def citable_source_ids(self) -> set[str]:
        return {e.citation.source_id for c in self.cells for e in [*c.evidence, *c.announced]}


def _name(ds: Dataset, vendor_id: str) -> str:
    return ds.vendor_name(vendor_id)


def _label(attr: str) -> str:
    return ATTRIBUTES[attr].label


def _facts(cells: list[CellAssessment], ds: Dataset) -> list[Statement]:
    out = []
    for c in cells:
        if c.status in (CellStatus.SUPPORTED, CellStatus.RESOLVED_CONFLICT) and c.citation:
            text = (
                f"{_name(ds, c.cell.vendor_id)} — {_label(c.cell.attribute)}: {c.value_display} "
                f"(official, {c.citation.source_id}, {c.citation.published.isoformat()})"
            )
            if c.status is CellStatus.RESOLVED_CONFLICT:
                text += f". {c.note}"
            out.append(
                Statement(
                    text=text, source_ids=sorted({c.citation.source_id, *(e.citation.source_id for e in c.conflicting)})
                )
            )
    return out


def _assumptions(scope: ResearchScope, ds: Dataset) -> list[Statement]:
    out = [
        Statement(
            text=f"Facts are evaluated as of the scenario reference date {ds.reference_date.isoformat()}. All "
            f"vendors, documents and figures are fictional."
        ),
        Statement(
            text="Resolution policy: only claims in force on the reference date compete; official sources "
            "outrank analyst and community sources; among equals the newest wins. Disagreeing claims are "
            "listed, never averaged."
        ),
        Statement(
            text="Analyst and community statements are treated as unverified context unless corroborated by an "
            "official source."
        ),
    ]
    if any(ATTRIBUTES[a].dimension is Dimension.PRICING for a in scope.attributes):
        out.append(
            Statement(
                text=f"TCO uses list prices for {scope.seats} seats over {scope.years} year(s), applies the published "
                f"annual-billing discount and adds the one-time onboarding fee; negotiated rates, taxes and "
                f"add-ons are excluded."
            )
        )
    return out


def _gaps(cells: list[CellAssessment], tco: list[TcoRow], ds: Dataset) -> list[Statement]:
    out = []
    for c in cells:
        who = f"{_name(ds, c.cell.vendor_id)} — {_label(c.cell.attribute)}"
        if c.status is CellStatus.GAP:
            out.append(Statement(text=f"{who}: no valid evidence found. {c.note}".strip()))
        elif c.status is CellStatus.WEAK and c.citation:
            out.append(
                Statement(
                    text=f"{who}: only {c.citation.authority.value} evidence ({c.value_display}, "
                    f"{c.citation.source_id}, {c.citation.published.isoformat()}); verify with the vendor.",
                    source_ids=[c.citation.source_id],
                )
            )
        elif c.stale and c.citation:
            out.append(
                Statement(
                    text=f"{who}: newest official evidence ({c.citation.source_id}, "
                    f"{c.citation.published.isoformat()}) may be out of date.",
                    source_ids=[c.citation.source_id],
                )
            )
    for row in tco:
        if not row.inputs_complete:
            out.append(Statement(text=f"{_name(ds, row.vendor_id)} TCO not computed: {'; '.join(row.caveats)}."))
    return out


SECURITY_BASELINE = (
    "SAML SSO below the Enterprise plan, a SOC 2 Type II or ISO 27001 attestation, and EU data residency"
)
# Fictional scenario's baseline, one predicate per security attribute (see SECURITY_BASELINE).
BASELINE_CHECKS: dict[str, Callable[[object], bool]] = {
    "sso_tier": lambda v: v in ("Team", "Business"),
    "audit_cert": lambda v: v in ("SOC 2 Type II", "ISO 27001"),
    "eu_residency": lambda v: v is True,
}
_OFFICIAL_STATUSES = (CellStatus.SUPPORTED, CellStatus.RESOLVED_CONFLICT)


def _security_verdicts(scope: ResearchScope, by_key: dict[str, CellAssessment], ds: Dataset) -> dict[str, bool | None]:
    """True = meets the baseline, False = fails it, None = cannot be confirmed from official evidence."""
    relevant = [a for a in BASELINE_CHECKS if a in scope.attributes]
    verdicts: dict[str, bool | None] = {}
    for v in scope.vendor_ids:
        result: bool | None = True
        for a in relevant:
            cell = by_key.get(f"{v}.{a}")
            if cell is None or cell.status not in _OFFICIAL_STATUSES:
                result = None if result is not False else False
            elif not BASELINE_CHECKS[a](cell.value):
                result = False
        verdicts[v] = result
    return verdicts


def _recommendations(
    scope: ResearchScope, cells: list[CellAssessment], tco: list[TcoRow], ds: Dataset
) -> list[Statement]:
    by_key = {c.cell.key: c for c in cells}
    recs: list[Statement] = []
    security_in_scope = any(a in scope.attributes for a in ("sso_tier", "audit_cert", "eu_residency"))
    verdicts = _security_verdicts(scope, by_key, ds) if security_in_scope else {}
    if security_in_scope:
        for v, ok in verdicts.items():
            srcs = sorted(
                {
                    c.citation.source_id
                    for a in ("sso_tier", "audit_cert", "eu_residency")
                    if (c := by_key.get(f"{v}.{a}")) and c.citation
                }
            )
            if ok is True:
                text = f"{_name(ds, v)} meets the evaluated security baseline on official evidence."
            elif ok is False:
                failing = [
                    label_in_sentence(a)
                    for a, check in BASELINE_CHECKS.items()
                    if (c := by_key.get(f"{v}.{a}")) and c.status in _OFFICIAL_STATUSES and not check(c.value)
                ]
                text = f"{_name(ds, v)} does not meet the security baseline ({', '.join(failing)})."
            else:
                text = f"{_name(ds, v)}: security baseline cannot be confirmed from official evidence."
            recs.append(Statement(text=text, source_ids=srcs))

    complete = [r for r in tco if r.inputs_complete and r.total_usd is not None]
    eligible = [r for r in complete if verdicts.get(r.vendor_id) is not False]
    if eligible:
        best = min(eligible, key=lambda r: (r.total_usd or 0.0, r.vendor_id))
        qualifier = " among vendors not failing the security baseline" if security_in_scope else ""
        srcs = sorted(
            {
                c.citation.source_id
                for a in ("price_business_usd", "annual_discount_pct", "onboarding_fee_usd")
                if (c := by_key.get(f"{best.vendor_id}.{a}")) and c.citation
            }
        )
        text = (
            f"Shortlist {_name(ds, best.vendor_id)}: lowest {scope.years}-year TCO{qualifier} "
            f"(${best.total_usd:,.0f} for {scope.seats} seats)."
        )
        if best.caveats:
            text += f" Caveat: {'; '.join(best.caveats)}."
        recs.append(Statement(text=text, source_ids=srcs))
    elif security_in_scope and verdicts:
        passing = [v for v, ok in verdicts.items() if ok]
        if passing:
            recs.append(
                Statement(text="Shortlist on security grounds: " + ", ".join(_name(ds, v) for v in passing) + ".")
            )

    verify = [
        c
        for c in cells
        if c.status in (CellStatus.WEAK, CellStatus.GAP)
        or c.announced
        or (c.status is CellStatus.RESOLVED_CONFLICT and ATTRIBUTES[c.cell.attribute].dimension is Dimension.PRICING)
    ]
    if verify:
        items = ", ".join(f"{_name(ds, c.cell.vendor_id)} {label_in_sentence(c.cell.attribute)}" for c in verify[:6])
        more = f" (+{len(verify) - 6} more)" if len(verify) > 6 else ""
        recs.append(Statement(text=f"Before deciding, confirm in writing: {items}{more}."))
    return recs


def template_narrative(draft: BriefDraft) -> list[Statement]:
    """Deterministic narrative used in fixture mode and as the fallback for rejected model prose."""
    ds, scope, cells = draft.dataset, draft.scope, draft.cells
    count = {s: sum(c.status is s for c in cells) for s in CellStatus}
    dims = sorted({ATTRIBUTES[a].dimension for a in scope.attributes}, key=list(Dimension).index)
    names = ", ".join(_name(ds, v) for v in scope.vendor_ids)
    paragraphs = [
        Statement(
            text=(
                f"This brief compares {names} on {len(scope.attributes)} criteria "
                f"({', '.join(DIMENSION_LABELS[d] for d in dims)}) as of {ds.reference_date.isoformat()}. "
                f"Of {len(cells)} vendor-criterion cells, {count[CellStatus.SUPPORTED]} are supported by official "
                f"evidence, "
                f"{count[CellStatus.RESOLVED_CONFLICT]} required resolving disagreeing sources, "
                f"{count[CellStatus.WEAK]} rest on unverified evidence and {count[CellStatus.GAP]} remain gaps."
            )
        )
    ]

    conflicts = [c for c in cells if c.status is CellStatus.RESOLVED_CONFLICT]
    if conflicts:
        # Each note is a complete sentence ending in "."; join as sentences.
        lines = " ".join(f"{_name(ds, c.cell.vendor_id)} — {_label(c.cell.attribute)}: {c.note}" for c in conflicts[:3])
        paragraphs.append(
            Statement(
                text=f"Sources disagree on {len(conflicts)} cell(s). {lines}",
                source_ids=sorted(
                    {e.citation.source_id for c in conflicts[:3] for e in [*c.conflicting, *c.evidence[:1]]}
                ),
            )
        )
    complete = sorted((r for r in draft.tco if r.total_usd is not None), key=lambda r: r.total_usd or 0.0)
    if complete:
        ranking = ", ".join(f"{_name(ds, r.vendor_id)} ${r.total_usd:,.0f}" for r in complete)
        paragraphs.append(
            Statement(text=f"Estimated {scope.years}-year TCO for {scope.seats} seats, lowest first: {ranking}.")
        )
    rejected = sum(len(r.rejected) for r in draft.critic_rounds)
    revised = sum(len(r.revision_cells) for r in draft.critic_rounds)
    paragraphs.append(
        Statement(
            text=(
                f"The independent critic ran {len(draft.critic_rounds)} review round(s), rejected {rejected} "
                f"claim(s) whose citations did not hold, and requested better evidence for {revised} cell(s)."
            )
        )
    )
    shortlist = next((r for r in draft.recommendations if r.text.startswith("Shortlist")), None)
    if shortlist:
        paragraphs.append(Statement(text=f"Recommendation: {shortlist.text}", source_ids=shortlist.source_ids))
    return paragraphs


def validate_narrative(statements: list[Statement], draft: BriefDraft) -> None:
    """Model-written narrative must be short, cite at least once, and cite only sources in the evidence table."""
    if not 1 <= len(statements) <= 8:
        raise NarrativeRejectedError("narrative must have 1–8 paragraphs")
    allowed = draft.citable_source_ids
    cited: set[str] = set()
    for s in statements:
        if len(s.text) > 1500:
            raise NarrativeRejectedError("paragraph too long")
        unknown = set(s.source_ids) - allowed
        if unknown:
            raise NarrativeRejectedError(f"cites sources outside the validated evidence: {sorted(unknown)}")
        cited |= set(s.source_ids)
    if not cited:
        raise NarrativeRejectedError("narrative cites no sources")


async def synthesize(
    *,
    run_id: str,
    title: str,
    scope: ResearchScope,
    dataset: Dataset,
    assessments: dict[str, CellAssessment],
    critic_rounds: list[CriticReport],
    budget: BudgetSnapshot,
    mode: str,
    narrative_writer: NarrativeWriter | None = None,
) -> tuple[Brief, str | None]:
    """Assemble the brief. Returns ``(brief, narrative_error)``; the error is set when model prose was rejected."""
    cells = list(assessments.values())
    by_key = {c.cell.key: c for c in cells}
    tco: list[TcoRow] = []
    if all(f"{v}.price_business_usd" in by_key for v in scope.vendor_ids):
        tco = [compute_tco(v, by_key, scope.seats, scope.years) for v in scope.vendor_ids]
    facts = _facts(cells, dataset)
    gaps = _gaps(cells, tco, dataset)
    recs = _recommendations(scope, cells, tco, dataset)
    draft = BriefDraft(scope, dataset, cells, tco, facts, gaps, recs, critic_rounds)

    narrative_error: str | None = None
    source_label = "template"
    narrative = template_narrative(draft)
    if narrative_writer is not None:
        try:
            candidate = await narrative_writer(draft)
            validate_narrative(candidate, draft)
            narrative, source_label = candidate, "live_model"
        except NarrativeRejectedError as exc:
            narrative_error, source_label = str(exc), "template_after_live_rejected"

    cited = sorted(draft.citable_source_ids)
    sources = [
        SourceRef(
            id=s.id,
            title=s.title,
            publisher=s.publisher,
            published=s.published,
            doc_type=s.doc_type,
            authority=s.authority,
            vendor_id=s.vendor_id,
        )
        for s in (dataset.sources[i] for i in cited)
    ]
    brief = Brief(
        run_id=run_id,
        title=title,
        question=scope.question,
        mode=mode,
        reference_date=dataset.reference_date,
        dataset_version=dataset.version,
        vendor_ids=list(scope.vendor_ids),
        vendor_names={v: dataset.vendor_name(v) for v in scope.vendor_ids},
        attributes=list(dict.fromkeys(c.cell.attribute for c in cells)),
        cells=cells,
        facts=facts,
        assumptions=_assumptions(scope, dataset),
        gaps=gaps,
        recommendations=recs,
        narrative=narrative,
        narrative_source=source_label,  # type: ignore[arg-type]
        tco=tco,
        sources=sources,
        critic_rounds=critic_rounds,
        budget=budget,
        generated_at=datetime.now(UTC),
    )
    return brief, narrative_error
