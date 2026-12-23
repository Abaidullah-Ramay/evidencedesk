from datetime import date

from tests.helpers import claims_from

from evidencedesk.corpus.dataset import Dataset
from evidencedesk.domain.models import CellRef, CellStatus
from evidencedesk.domain.policy import assess_cell, compute_tco, validate_claim

REF = date(2026, 6, 30)


def _validate(dataset: Dataset, claim, retrieved=None, flagged=frozenset()):  # type: ignore[no-untyped-def]
    return validate_claim(
        claim,
        dataset=dataset,
        retrieved={claim.passage_id} if retrieved is None else retrieved,
        allowed_cells={claim.cell.key},
        flagged=flagged,
    )


def test_valid_claim_passes(dataset: Dataset) -> None:
    (claim,) = claims_from(dataset, "QM-TRUST:p3", "QM", "sso_tier")
    assert _validate(dataset, claim).ok


def test_invented_value_is_rejected(dataset: Dataset) -> None:
    (claim,) = claims_from(dataset, "QM-TRUST:p3", "QM", "sso_tier")
    forged = claim.model_copy(update={"value": "Team"})
    verdict = _validate(dataset, forged)
    assert not verdict.ok and "does not state" in verdict.reason


def test_citation_of_unretrieved_passage_is_rejected(dataset: Dataset) -> None:
    (claim,) = claims_from(dataset, "QM-TRUST:p3", "QM", "sso_tier")
    verdict = _validate(dataset, claim, retrieved=set())
    assert not verdict.ok and "never retrieved" in verdict.reason


def test_nonexistent_passage_and_paraphrased_quote_are_rejected(dataset: Dataset) -> None:
    (claim,) = claims_from(dataset, "QM-TRUST:p3", "QM", "sso_tier")
    ghost = claim.model_copy(update={"passage_id": "QM-TRUST:p99"})
    assert "does not exist" in _validate(dataset, ghost, retrieved={"QM-TRUST:p99"}).reason
    paraphrase = claim.model_copy(update={"quote": "SSO needs the Business plan."})
    assert "verbatim" in _validate(dataset, paraphrase).reason


def test_mismatched_source_and_wrong_vendor_are_rejected(dataset: Dataset) -> None:
    (claim,) = claims_from(dataset, "QM-TRUST:p3", "QM", "sso_tier")
    assert "does not belong" in _validate(dataset, claim.model_copy(update={"source_id": "QM-SPEC"})).reason
    other_vendor = claim.model_copy(update={"vendor_id": "FT"})
    verdict = validate_claim(
        other_vendor, dataset=dataset, retrieved={claim.passage_id}, allowed_cells={"FT.sso_tier"}, flagged=frozenset()
    )
    assert not verdict.ok and "another vendor" in verdict.reason


def test_out_of_scope_and_flagged_passages_are_rejected(dataset: Dataset) -> None:
    (claim,) = claims_from(dataset, "QM-TRUST:p3", "QM", "sso_tier")
    out = validate_claim(claim, dataset=dataset, retrieved={claim.passage_id}, allowed_cells=set(), flagged=frozenset())
    assert "out of scope" in out.reason
    assert "instruction-like" in _validate(dataset, claim, flagged=frozenset({claim.passage_id})).reason


def test_newer_official_release_note_supersedes_older_spec(dataset: Dataset) -> None:
    claims = claims_from(dataset, "FT-SPEC:p1", "FT", "sso_tier") + claims_from(dataset, "FT-REL:p1", "FT", "sso_tier")
    a = assess_cell(CellRef(vendor_id="FT", attribute="sso_tier"), claims, dataset, REF)
    assert a.status is CellStatus.RESOLVED_CONFLICT
    assert a.value == "Business" and a.citation is not None and a.citation.source_id == "FT-REL"
    assert [e.citation.source_id for e in a.conflicting] == ["FT-SPEC"]


def test_official_outranks_newer_community_claim(dataset: Dataset) -> None:
    claims = claims_from(dataset, "SC-SLA:p3", "SC", "p1_response_hours") + claims_from(
        dataset, "SC-FORUM:p1", "SC", "p1_response_hours"
    )
    a = assess_cell(CellRef(vendor_id="SC", attribute="p1_response_hours"), claims, dataset, REF)
    assert a.value == 4.0 and a.status is CellStatus.RESOLVED_CONFLICT


def test_community_only_evidence_is_weak(dataset: Dataset) -> None:
    claims = claims_from(dataset, "SC-FORUM:p1", "SC", "p1_response_hours")
    a = assess_cell(CellRef(vendor_id="SC", attribute="p1_response_hours"), claims, dataset, REF)
    assert a.status is CellStatus.WEAK


def test_future_dated_price_is_announced_not_adopted(dataset: Dataset) -> None:
    claims = claims_from(dataset, "DL-PRICE-26:p1", "DL", "price_business_usd") + claims_from(
        dataset, "DL-REL:p1", "DL", "price_business_usd"
    )
    a = assess_cell(CellRef(vendor_id="DL", attribute="price_business_usd"), claims, dataset, REF)
    assert a.value == 33.0
    assert [e.value for e in a.announced] == [35.0]
    assert "2026-08-01" in a.note


def test_no_evidence_is_a_gap(dataset: Dataset) -> None:
    a = assess_cell(CellRef(vendor_id="QM", attribute="sso_tier"), [], dataset, REF)
    assert a.status is CellStatus.GAP and a.value is None


def test_tco_formula_and_incomplete_inputs(dataset: Dataset) -> None:
    cells = {}
    for attr, pid in (
        ("price_business_usd", "DL-PRICE-26:p1"),
        ("annual_discount_pct", None),
        ("onboarding_fee_usd", None),
    ):
        if pid:
            cells[f"DL.{attr}"] = assess_cell(
                CellRef(vendor_id="DL", attribute=attr), claims_from(dataset, pid, "DL", attr), dataset, REF
            )
    row = compute_tco("DL", cells, seats=10, years=1)
    assert row.total_usd is None and not row.inputs_complete
    assert any("discount" in c.lower() for c in row.caveats)


def test_tco_uses_only_official_values(dataset: Dataset) -> None:
    sources = {
        "price_business_usd": "DL-PRICE-26:p1",
        "annual_discount_pct": "DL-PRICE-26:p2",
        "onboarding_fee_usd": "DL-PRICE-26:p2",
    }
    cells = {
        f"DL.{attr}": assess_cell(
            CellRef(vendor_id="DL", attribute=attr), claims_from(dataset, pid, "DL", attr), dataset, REF
        )
        for attr, pid in sources.items()
    }
    row = compute_tco("DL", cells, seats=250, years=3)
    # $33 × 12 × 3 × 250 × (1 − 0.12) + $5,000
    assert row.inputs_complete and row.total_usd == 266_360.0
