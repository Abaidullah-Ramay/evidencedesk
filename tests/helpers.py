"""Small builders shared by tests (claims taken from real corpus passages, never hand-typed values)."""

from __future__ import annotations

from datetime import UTC, datetime

from evidencedesk.agents.extractive import claims_from_hit
from evidencedesk.agents.planner import rule_plan
from evidencedesk.config import Settings
from evidencedesk.corpus.dataset import Dataset
from evidencedesk.corpus.search import Hit
from evidencedesk.domain.models import CellRef, Claim, Plan, PlanStatus, ResearchScope


def claims_from(dataset: Dataset, passage_id: str, vendor_id: str, attribute: str, worker: str = "W1") -> list[Claim]:
    passage = dataset.passages[passage_id]
    hit = Hit(passage=passage, source=dataset.sources[passage.source_id], score=1.0, flagged=False)
    cell = CellRef(vendor_id=vendor_id, attribute=attribute)
    claims = claims_from_hit(hit, cell, dataset.vendor_name(vendor_id), worker, 0)
    assert claims, f"{passage_id} states no {attribute} for {vendor_id}"
    return claims


def make_plan(dataset: Dataset, settings: Settings, task_id: str) -> Plan:
    task = dataset.tasks[task_id]
    scope = ResearchScope(
        question=task.question,
        vendor_ids=task.vendor_ids,
        attributes=task.attributes,
        seats=task.seats,
        years=task.years,
        task_id=task.id,
    )
    now = datetime.now(UTC)
    return Plan(
        id="p" * 32,
        scope=scope,
        subtasks=rule_plan(scope, settings, {v: dataset.vendor_name(v) for v in dataset.vendors}),
        planner="rule",
        status=PlanStatus.APPROVED,
        approved_version=1,
        created_at=now,
        updated_at=now,
    )
