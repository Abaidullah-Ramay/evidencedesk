"""Evidence policy: validating claims, resolving disagreement, and computing TCO.

Pure functions only, so every rule is unit-tested in isolation.

Resolution policy (documented in the brief's assumptions):
1. Only claims in force on the reference date compete; future-dated official changes are reported as "announced".
2. Prefer authority (official > analyst > community), then the newest effective/published date.
3. Every disagreeing claim stays visible with its source ID and date — values are never averaged.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from evidencedesk.corpus.dataset import Dataset
from evidencedesk.domain.catalog import ATTRIBUTES
from evidencedesk.domain.models import (
    AUTHORITY_RANK,
    Authority,
    CellAssessment,
    CellRef,
    CellStatus,
    Citation,
    Claim,
    EvidenceItem,
    TcoRow,
)
from evidencedesk.domain.values import format_value, quote_supports, values_equal


@dataclass(frozen=True)
class ClaimVerdict:
    ok: bool
    reason: str = ""


def validate_claim(
    claim: Claim, *, dataset: Dataset, retrieved: set[str], allowed_cells: set[str], flagged: frozenset[str]
) -> ClaimVerdict:
    """Check that a claim is grounded in a passage this worker actually retrieved and that the quote states it.

    This is what catches invented citations: a model can name any source ID, but it cannot make the cited passage
    contain its value, nor cite a passage the search tool never returned to it.
    """
    if claim.cell.key not in allowed_cells:
        return ClaimVerdict(False, "out of scope: vendor/attribute not assigned to this run")
    passage = dataset.passages.get(claim.passage_id)
    if passage is None:
        return ClaimVerdict(False, f"cited passage {claim.passage_id} does not exist")
    if passage.source_id != claim.source_id:
        return ClaimVerdict(False, f"passage {claim.passage_id} does not belong to source {claim.source_id}")
    if claim.passage_id in flagged:
        return ClaimVerdict(False, "cited passage contains instruction-like text and is not citable")
    if claim.passage_id not in retrieved:
        return ClaimVerdict(False, f"passage {claim.passage_id} was never retrieved by this worker")
    quote = " ".join(claim.quote.split())
    if not quote or quote not in " ".join(passage.text.split()):
        return ClaimVerdict(False, "quote is not a verbatim excerpt of the cited passage")
    if not quote_supports(claim.attribute, quote, claim.value):
        return ClaimVerdict(False, "quote does not state the claimed value")
    source = dataset.sources[claim.source_id]
    if source.vendor_id is not None and source.vendor_id != claim.vendor_id:
        return ClaimVerdict(False, f"source {source.id} is about another vendor")
    if source.vendor_id is None and dataset.vendor_name(claim.vendor_id) not in quote:
        return ClaimVerdict(False, "cross-vendor quote does not name the vendor")
    return ClaimVerdict(True)


def _evidence(claim: Claim, dataset: Dataset) -> EvidenceItem:
    src = dataset.sources[claim.source_id]
    return EvidenceItem(
        value=claim.value,
        value_display=format_value(claim.attribute, claim.value),
        citation=Citation(
            source_id=src.id,
            passage_id=claim.passage_id,
            published=src.published,
            authority=src.authority,
            quote=claim.quote,
        ),
        effective=claim.effective,
    )


def _when(e: EvidenceItem) -> date:
    return e.effective or e.citation.published


def assess_cell(cell: CellRef, claims: Iterable[Claim], dataset: Dataset, reference: date) -> CellAssessment:
    """Apply the resolution policy to all accepted claims for one cell."""
    seen: set[tuple[str, str]] = set()
    evidence: list[EvidenceItem] = []
    for c in claims:
        key = (c.passage_id, format_value(c.attribute, c.value))
        if key in seen:
            continue
        seen.add(key)
        evidence.append(_evidence(c, dataset))
    evidence.sort(key=lambda e: (_when(e), e.citation.source_id), reverse=True)

    in_force = [e for e in evidence if _when(e) <= reference]
    announced = [e for e in evidence if _when(e) > reference and e.citation.authority is Authority.OFFICIAL]
    if not in_force:
        note = "No valid evidence found within budget."
        if announced:
            note += " A future-dated change is announced."
        return CellAssessment(cell=cell, status=CellStatus.GAP, evidence=evidence, announced=announced, note=note)

    best = min(
        in_force, key=lambda e: (AUTHORITY_RANK[e.citation.authority], -_when(e).toordinal(), e.citation.source_id)
    )
    conflicting = [e for e in in_force if not values_equal(e.value, best.value)]
    attr = ATTRIBUTES[cell.attribute]
    stale = (reference - _when(best)).days > attr.stale_after_days

    if best.citation.authority is not Authority.OFFICIAL:
        status = CellStatus.WEAK
        note = f"Only {best.citation.authority.value} evidence; treat as unverified."
    elif conflicting:
        status = CellStatus.RESOLVED_CONFLICT
        others = ", ".join(
            f"{e.value_display} ({e.citation.source_id}, {_when(e).isoformat()}, {e.citation.authority.value})"
            for e in conflicting
        )
        note = (
            f"Adopted {best.value_display} from the newest official source ({best.citation.source_id}, "
            f"{_when(best).isoformat()}); disagreeing: {others}."
        )
    else:
        status = CellStatus.SUPPORTED
        note = ""
    if stale:
        note = (note + f" Newest evidence is older than {attr.stale_after_days} days.").strip()
    if announced:
        a = announced[0]
        note = (
            note + f" Announced change: {a.value_display} effective {_when(a).isoformat()} ({a.citation.source_id})."
        ).strip()
    return CellAssessment(
        cell=cell,
        status=status,
        value=best.value,
        value_display=best.value_display,
        citation=best.citation,
        evidence=evidence,
        conflicting=conflicting,
        announced=announced,
        stale=stale,
        note=note,
    )


def compute_tco(vendor_id: str, cells: dict[str, CellAssessment], seats: int, years: int) -> TcoRow:
    """TCO = monthly list price × 12 × years × seats × (1 − annual discount) + one-time onboarding fee.

    Only official (supported or conflict-resolved) values are used; weak or missing inputs make the row incomplete
    rather than silently substituting a guess.
    """
    formula = f"price × 12 × {years} yr × {seats} seats × (1 − annual discount) + onboarding fee"
    inputs: dict[str, float] = {}
    caveats: list[str] = []
    for attr in ("price_business_usd", "annual_discount_pct", "onboarding_fee_usd"):
        a = cells.get(f"{vendor_id}.{attr}")
        if a is None or a.status not in (CellStatus.SUPPORTED, CellStatus.RESOLVED_CONFLICT) or a.value is None:
            caveats.append(f"{ATTRIBUTES[attr].label} not established from an official source")
            continue
        assert isinstance(a.value, float)
        inputs[attr] = a.value
        if a.announced:
            caveats.append(f"{ATTRIBUTES[attr].label}: {a.note.split('Announced change: ')[-1]}")
        if a.stale:
            caveats.append(f"{ATTRIBUTES[attr].label} evidence is stale")
    if len(inputs) < 3:
        return TcoRow(vendor_id=vendor_id, total_usd=None, formula=formula, inputs_complete=False, caveats=caveats)
    total = (
        inputs["price_business_usd"] * 12 * years * seats * (1 - inputs["annual_discount_pct"] / 100)
        + inputs["onboarding_fee_usd"]
    )
    return TcoRow(
        vendor_id=vendor_id, total_usd=round(total, 2), formula=formula, inputs_complete=True, caveats=caveats
    )
