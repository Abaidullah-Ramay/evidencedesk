from datetime import date

import pytest
from tests.helpers import claims_from

from evidencedesk.agents.critic import review
from evidencedesk.agents.planner import PlanValidationError, rule_plan, validate_subtasks
from evidencedesk.config import Settings
from evidencedesk.corpus.dataset import Dataset
from evidencedesk.domain.models import (
    CellRef,
    IssueKind,
    ResearchScope,
    SearchRecord,
    SearchStrategy,
    SourceScope,
    Subtask,
    WorkerResult,
    WorkerStatus,
)

REF = date(2026, 6, 30)


def _subtask(cells: list[CellRef], strategy: SearchStrategy = SearchStrategy.PRIMARY, round_: int = 0) -> Subtask:
    vendors = sorted({c.vendor_id for c in cells})
    return Subtask(
        id=f"T{round_}-{strategy.value}",
        title="Test subtask",
        objective="Test objective",
        attributes=sorted({c.attribute for c in cells}),
        vendor_ids=vendors,
        target_cells=cells if round_ else None,
        scope=SourceScope(vendor_ids=vendors),
        strategy=strategy,
        max_searches=5,
        round=round_,
    )


def _result(claims, passages: list[str], round_: int = 0, flagged: list[str] | None = None) -> WorkerResult:  # type: ignore[no-untyped-def]
    return WorkerResult(
        subtask_id="S",
        round=round_,
        status=WorkerStatus.COMPLETED,
        claims=claims,
        searches=[SearchRecord(query="q", cell=None, result_passage_ids=passages, flagged_passage_ids=flagged or [])],
    )


def _review(dataset: Dataset, required, executed, results, round_=0, previous=None):  # type: ignore[no-untyped-def]
    return review(
        required=required,
        executed=executed,
        results=results,
        round_=round_,
        max_rounds=2,
        dataset=dataset,
        flagged=frozenset({"X-ROUNDUP:p2"}),
        reference=REF,
        previous_accepted=previous,
    )


def test_critic_accepts_grounded_claims_and_synthesizes(dataset: Dataset) -> None:
    cell = CellRef(vendor_id="QM", attribute="sso_tier")
    claims = claims_from(dataset, "QM-TRUST:p3", "QM", "sso_tier")
    out = _review(dataset, [cell], [_subtask([cell])], [_result(claims, ["QM-TRUST:p3"])])
    assert out.report.decision == "synthesize" and out.report.accepted_claims == 1
    assert out.assessments[cell.key].value == "Business"


def test_critic_rejects_invented_citation_and_requests_official_revision(dataset: Dataset) -> None:
    cell = CellRef(vendor_id="QM", attribute="sso_tier")
    (claim,) = claims_from(dataset, "QM-TRUST:p3", "QM", "sso_tier")
    invented = claim.model_copy(update={"value": "Team"})
    out = _review(dataset, [cell], [_subtask([cell])], [_result([invented], ["QM-TRUST:p3"])])
    assert out.report.accepted_claims == 0 and len(out.report.rejected) == 1
    assert any(i.kind is IssueKind.INVALID_CITATION for i in out.report.issues)
    assert out.report.decision == "revise"
    (rev,) = out.revision_subtasks
    assert rev.strategy is SearchStrategy.OFFICIAL_ALT and rev.round == 1
    assert [a.value for a in rev.scope.authorities] == ["official"]
    assert rev.target_cells == [cell]


def test_critic_escalates_then_stops_when_strategies_are_exhausted(dataset: Dataset) -> None:
    cell = CellRef(vendor_id="QM", attribute="sso_tier")
    executed = [_subtask([cell]), _subtask([cell], SearchStrategy.OFFICIAL_ALT, 1)]
    out = _review(dataset, [cell], executed, [_result([], [])], round_=1, previous=-1)
    assert [s.strategy for s in out.revision_subtasks] == [SearchStrategy.OFFICIAL_WIDE]
    executed.append(_subtask([cell], SearchStrategy.OFFICIAL_WIDE, 2))
    out = _review(dataset, [cell], executed, [_result([], [])], round_=1, previous=-1)
    assert out.report.decision == "synthesize" and "exhausted" in out.report.reason


def test_critic_stops_at_round_limit_and_on_no_progress(dataset: Dataset) -> None:
    cell = CellRef(vendor_id="QM", attribute="sso_tier")
    at_limit = _review(dataset, [cell], [_subtask([cell])], [_result([], [])], round_=2, previous=-1)
    assert at_limit.report.decision == "synthesize" and "limit" in at_limit.report.reason
    stalled = _review(dataset, [cell], [_subtask([cell])], [_result([], [])], round_=1, previous=0)
    assert stalled.report.decision == "synthesize" and "no new" in stalled.report.reason


def test_critic_reports_flagged_untrusted_content(dataset: Dataset) -> None:
    cell = CellRef(vendor_id="QM", attribute="sso_tier")
    claims = claims_from(dataset, "QM-TRUST:p3", "QM", "sso_tier")
    out = _review(dataset, [cell], [_subtask([cell])], [_result(claims, ["QM-TRUST:p3"], flagged=["X-ROUNDUP:p2"])])
    assert any(i.kind is IssueKind.UNTRUSTED_CONTENT for i in out.report.issues)


def test_worker_failure_is_reported(dataset: Dataset) -> None:
    cell = CellRef(vendor_id="QM", attribute="sso_tier")
    failed = WorkerResult(subtask_id="S", round=0, status=WorkerStatus.TIMED_OUT, error="timeout")
    out = _review(dataset, [cell], [_subtask([cell])], [failed])
    assert any(i.kind is IssueKind.WORKER_FAILURE for i in out.report.issues)


# ------------------------------------------------------------------------------------------------------ planner


@pytest.fixture
def scope(dataset: Dataset) -> ResearchScope:
    return ResearchScope(
        question="Which platform fits a 250-person company?",
        vendor_ids=["QM", "FT"],
        attributes=["sso_tier", "audit_cert", "price_business_usd", "uptime_sla_pct"],
    )


def test_rule_plan_groups_by_dimension_and_validates(scope: ResearchScope, settings: Settings) -> None:
    plan = rule_plan(scope, settings, {"QM": "Quillmesh", "FT": "Foliotrove"})
    assert [s.id for s in plan] == ["S1-security", "S3-support", "S4-pricing"]
    assert "SAML SSO" in plan[0].objective
    assert validate_subtasks(scope, plan, settings) == []


def test_plan_validation_rejects_scope_escape_and_duplicates(scope: ResearchScope, settings: Settings) -> None:
    plan = rule_plan(scope, settings, {"QM": "Quillmesh", "FT": "Foliotrove"})
    escaped = [plan[0].model_copy(update={"vendor_ids": ["QM", "FT", "DL"]}), *plan[1:]]
    with pytest.raises(PlanValidationError, match="outside the research scope"):
        validate_subtasks(scope, escaped, settings)
    dup = [*plan, plan[0].model_copy(update={"id": "S9-dup"})]
    with pytest.raises(PlanValidationError, match="assigned to both"):
        validate_subtasks(scope, dup, settings)
    with pytest.raises(PlanValidationError, match="at least one enabled"):
        validate_subtasks(scope, [s.model_copy(update={"enabled": False}) for s in plan], settings)
    with pytest.raises(PlanValidationError, match="revision fields"):
        validate_subtasks(scope, [plan[0].model_copy(update={"round": 1}), *plan[1:]], settings)


def test_plan_validation_warns_about_uncovered_cells(scope: ResearchScope, settings: Settings) -> None:
    plan = rule_plan(scope, settings, {"QM": "Quillmesh", "FT": "Foliotrove"})
    plan[2] = plan[2].model_copy(update={"enabled": False})
    notes = validate_subtasks(scope, plan, settings)
    assert any("not covered" in n for n in notes)


def test_scope_rejects_unknown_attributes() -> None:
    with pytest.raises(ValueError, match="unknown"):
        ResearchScope(question="A long enough question", vendor_ids=["QM"], attributes=["favourite_colour"])
