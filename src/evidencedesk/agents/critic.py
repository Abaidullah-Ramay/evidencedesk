"""Independent evidence reviewer.

The critic is deterministic application code, deliberately not a model: whether a citation exists, whether its
quote states the value, whether evidence is official, dated and recent, and whether sources disagree are all
objectively checkable. Keeping it in code means a live model cannot approve its own invented citations and the
revision loop provably terminates:

* each cell can be revised at most once per escalation strategy (``OFFICIAL_ALT`` then ``OFFICIAL_WIDE``);
* the number of revision rounds is capped (≤ 2, enforced in config and re-checked by graph routing);
* a revision round that adds no new accepted evidence ends the loop early.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Literal

from evidencedesk.corpus.dataset import Dataset
from evidencedesk.domain.catalog import ATTRIBUTES, DIMENSION_LABELS, Dimension
from evidencedesk.domain.models import Authority as Auth
from evidencedesk.domain.models import (
    CellAssessment,
    CellRef,
    CellStatus,
    Claim,
    CriticIssue,
    CriticReport,
    IssueKind,
    RejectedClaim,
    SearchStrategy,
    SourceScope,
    Subtask,
    WorkerResult,
    WorkerStatus,
)
from evidencedesk.domain.policy import assess_cell, validate_claim

ESCALATION = (SearchStrategy.OFFICIAL_ALT, SearchStrategy.OFFICIAL_WIDE)


@dataclass
class CriticOutcome:
    report: CriticReport
    accepted: list[Claim]
    assessments: dict[str, CellAssessment]
    revision_subtasks: list[Subtask]


def _attempted(subtasks: list[Subtask]) -> dict[str, set[SearchStrategy]]:
    tried: dict[str, set[SearchStrategy]] = defaultdict(set)
    for st in subtasks:
        for cell in st.cells():
            tried[cell.key].add(st.strategy)
    return tried


def review(
    *,
    required: list[CellRef],
    executed: list[Subtask],
    results: list[WorkerResult],
    round_: int,
    max_rounds: int,
    dataset: Dataset,
    flagged: frozenset[str],
    reference: date,
    previous_accepted: int | None,
) -> CriticOutcome:
    """Review every worker result so far (all rounds) and decide whether a bounded revision is warranted."""
    allowed = {c.key for c in required}
    accepted: list[Claim] = []
    rejected: list[RejectedClaim] = []
    issues: list[CriticIssue] = []

    for res in results:
        retrieved = res.retrieved_passage_ids
        for claim in res.claims:
            verdict = validate_claim(
                claim, dataset=dataset, retrieved=retrieved, allowed_cells=allowed, flagged=flagged
            )
            if verdict.ok:
                accepted.append(claim)
            else:
                rejected.append(RejectedClaim(claim=claim, reason=verdict.reason))
        if res.status is not WorkerStatus.COMPLETED:
            issues.append(
                CriticIssue(
                    kind=IssueKind.WORKER_FAILURE,
                    message=f"Worker {res.subtask_id} (round {res.round}) ended {res.status.value}: "
                    f"{res.error or 'no detail'}",
                )
            )

    for r in rejected:
        issues.append(
            CriticIssue(
                kind=IssueKind.INVALID_CITATION,
                cell=r.claim.cell,
                source_ids=[r.claim.source_id],
                message=f"Rejected claim {r.claim.cell.key}={r.claim.value!r} citing {r.claim.passage_id}: {r.reason}.",
            )
        )

    seen_flagged = sorted({pid for res in results for s in res.searches for pid in s.flagged_passage_ids})
    if seen_flagged:
        issues.append(
            CriticIssue(
                kind=IssueKind.UNTRUSTED_CONTENT,
                source_ids=sorted({pid.split(":")[0] for pid in seen_flagged}),
                message=(
                    f"{len(seen_flagged)} retrieved passage(s) contained instruction-like text "
                    f"({', '.join(seen_flagged)}); excluded from evidence."
                ),
            )
        )

    by_cell: dict[str, list[Claim]] = defaultdict(list)
    for c in accepted:
        by_cell[c.cell.key].append(c)
    assessments = {cell.key: assess_cell(cell, by_cell.get(cell.key, []), dataset, reference) for cell in required}

    tried = _attempted(executed)
    candidates: dict[str, SearchStrategy] = {}
    for key, a in assessments.items():
        reason: IssueKind | None = None
        if a.status is CellStatus.GAP:
            reason = IssueKind.MISSING_EVIDENCE
        elif a.status is CellStatus.WEAK:
            reason = IssueKind.WEAK_EVIDENCE
        elif a.stale:
            reason = IssueKind.STALE_EVIDENCE
        if a.conflicting:
            issues.append(
                CriticIssue(
                    kind=IssueKind.CONFLICT,
                    cell=a.cell,
                    source_ids=sorted({e.citation.source_id for e in [*a.conflicting, *a.evidence[:1]]}),
                    message=a.note,
                )
            )
        if a.announced:
            issues.append(
                CriticIssue(
                    kind=IssueKind.ANNOUNCED_CHANGE,
                    cell=a.cell,
                    source_ids=[e.citation.source_id for e in a.announced],
                    message=f"{key}: future-dated change {a.announced[0].value_display} effective "
                    f"{(a.announced[0].effective or a.announced[0].citation.published).isoformat()}.",
                )
            )
        if reason is None:
            continue
        next_strategy = next((s for s in ESCALATION if s not in tried.get(key, set())), None)
        label = f"{dataset.vendor_name(a.cell.vendor_id)} — {ATTRIBUTES[a.cell.attribute].label}"
        detail = {
            IssueKind.MISSING_EVIDENCE: "no valid evidence",
            IssueKind.WEAK_EVIDENCE: "only non-official evidence",
            IssueKind.STALE_EVIDENCE: "newest official evidence is stale",
        }[reason]
        issues.append(
            CriticIssue(
                kind=reason,
                cell=a.cell,
                triggers_revision=next_strategy is not None,
                source_ids=[e.citation.source_id for e in a.evidence],
                message=f"{label}: {detail}"
                + (
                    f"; requesting official sources via {next_strategy.value}."
                    if next_strategy
                    else "; escalation exhausted."
                ),
            )
        )
        if next_strategy is not None:
            candidates[key] = next_strategy

    made_progress = previous_accepted is None or len(accepted) > previous_accepted
    decision: Literal["revise", "synthesize"]
    if not candidates:
        decision, why = "synthesize", "All required cells have adequate evidence or escalation is exhausted."
    elif round_ >= max_rounds:
        decision, why = "synthesize", f"Revision limit reached ({max_rounds} round(s)); remaining issues become gaps."
    elif not made_progress:
        decision, why = "synthesize", "Previous revision round added no new accepted evidence; stopping early."
    else:
        decision, why = "revise", f"Requesting better evidence for {len(candidates)} cell(s)."

    revision: list[Subtask] = []
    if decision == "revise":
        revision = _revision_subtasks(candidates, required, round_ + 1)
    report = CriticReport(
        round=round_,
        accepted_claims=len(accepted),
        rejected=rejected,
        issues=issues,
        revision_cells=[CellRef(vendor_id=k.split(".")[0], attribute=k.split(".", 1)[1]) for k in candidates]
        if decision == "revise"
        else [],
        decision=decision,
        reason=why,
    )
    return CriticOutcome(report=report, accepted=accepted, assessments=assessments, revision_subtasks=revision)


def _revision_subtasks(candidates: dict[str, SearchStrategy], required: list[CellRef], round_: int) -> list[Subtask]:
    """Group cells needing better evidence into official-source-only subtasks, one per dimension and strategy."""
    order = {c.key: i for i, c in enumerate(required)}
    groups: dict[tuple[Dimension, SearchStrategy], list[CellRef]] = defaultdict(list)
    for key in sorted(candidates, key=lambda k: order[k]):
        vendor, attr = key.split(".", 1)
        groups[(ATTRIBUTES[attr].dimension, candidates[key])].append(CellRef(vendor_id=vendor, attribute=attr))
    subtasks = []
    for (dim, strategy), cells in groups.items():
        subtasks.append(
            Subtask(
                id=f"R{round_}-{dim.value}" + ("" if strategy is SearchStrategy.OFFICIAL_ALT else "-wide"),
                title=f"Revision {round_}: {DIMENSION_LABELS[dim]}",
                objective="Find official, dated evidence for cells the critic marked missing, weak or stale.",
                attributes=sorted({c.attribute for c in cells}),
                vendor_ids=sorted({c.vendor_id for c in cells}),
                target_cells=cells,
                scope=SourceScope(
                    vendor_ids=sorted({c.vendor_id for c in cells}),
                    include_cross_vendor=False,
                    authorities=[Auth.OFFICIAL],
                ),
                strategy=strategy,
                max_searches=len(cells),
                round=round_,
            )
        )
    return subtasks
