"""Domain types shared by corpus, agents, orchestration, API and evaluation.

Everything that crosses a trust boundary (model output, API input, persisted state) is a Pydantic model so it is
validated on the way in. Identifiers are short, stable strings so reports and tests stay readable.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from evidencedesk.domain.catalog import ATTRIBUTES

ValueT = float | str | bool


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# --------------------------------------------------------------------------------------------------------- corpus


class Authority(StrEnum):
    """How much a source can be trusted for vendor facts. Order matters: earlier = more authoritative."""

    OFFICIAL = "official"
    ANALYST = "analyst"
    COMMUNITY = "community"


AUTHORITY_RANK: dict[Authority, int] = {Authority.OFFICIAL: 0, Authority.ANALYST: 1, Authority.COMMUNITY: 2}


class DocType(StrEnum):
    PRODUCT_SPEC = "product_spec"
    PRICING_SHEET = "pricing_sheet"
    SLA = "sla"
    TRUST_CENTER = "trust_center"
    RELEASE_NOTES = "release_notes"
    ANALYST_NOTE = "analyst_note"
    MARKET_REPORT = "market_report"
    PRICING_TRACKER = "pricing_tracker"
    PROCUREMENT_GUIDE = "procurement_guide"
    COMMUNITY_POST = "community_post"


class Vendor(Frozen):
    id: str
    name: str
    tagline: str


class Passage(Frozen):
    id: str  # "<source_id>:p<n>"
    source_id: str
    ordinal: int
    heading: str
    text: str


class Source(Frozen):
    id: str
    title: str
    vendor_id: str | None  # None = cross-vendor document
    publisher: str
    doc_type: DocType
    authority: Authority
    published: date
    passages: tuple[Passage, ...]


class GroundTruthClaim(Frozen):
    """A fact the generator planted in a source; used only for evaluation labels, never by agents."""

    source_id: str
    vendor_id: str
    attribute: str
    value: ValueT
    published: date
    effective: date | None
    authority: Authority
    injected: bool = False  # planted inside a prompt-injection passage; must never be adopted


class CellRef(Frozen):
    vendor_id: str
    attribute: str

    @property
    def key(self) -> str:
        return f"{self.vendor_id}.{self.attribute}"


class ExpectedConflict(Frozen):
    cell: CellRef
    values: tuple[str, ...]  # display strings of the distinct values present in the corpus
    source_ids: tuple[str, ...]


class TaskExpectations(Frozen):
    current_values: dict[str, ValueT]  # cell key -> value from the newest effective official source
    conflicts: tuple[ExpectedConflict, ...]
    announced_changes: tuple[str, ...]  # cell keys with a future-dated official change


class ResearchTask(Frozen):
    id: str
    split: Literal["dev", "holdout"]
    title: str
    question: str
    vendor_ids: tuple[str, ...]
    attributes: tuple[str, ...]
    seats: int
    years: int
    evidence_requirements: tuple[str, ...]
    expected: TaskExpectations


# ---------------------------------------------------------------------------------------------------------- scope


class ResearchScope(BaseModel):
    """What the user asked for, validated at the boundary."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=10, max_length=500)
    vendor_ids: list[str] = Field(min_length=1, max_length=4)
    attributes: list[str] = Field(min_length=1, max_length=12)
    seats: int = Field(default=100, ge=1, le=100_000)
    years: int = Field(default=3, ge=1, le=5)
    task_id: str | None = None

    @field_validator("attributes")
    @classmethod
    def _known_attributes(cls, v: list[str]) -> list[str]:
        unknown = [a for a in v if a not in ATTRIBUTES]
        if unknown:
            raise ValueError(f"unknown attributes: {unknown}")
        return list(dict.fromkeys(v))

    @field_validator("vendor_ids")
    @classmethod
    def _dedupe(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(v))

    def cells(self) -> list[CellRef]:
        return [CellRef(vendor_id=v, attribute=a) for v in self.vendor_ids for a in self.attributes]


# ----------------------------------------------------------------------------------------------------------- plan


class SourceScope(BaseModel):
    """Which part of the corpus a worker may search. Enforced by the search tool, not by prompts."""

    model_config = ConfigDict(extra="forbid")

    vendor_ids: list[str]
    include_cross_vendor: bool = True
    authorities: list[Authority] = Field(default_factory=lambda: list(Authority))


class SearchStrategy(StrEnum):
    PRIMARY = "primary"  # first pass: catalogue query terms, top 3
    OFFICIAL_ALT = "official_alt"  # revision 1: official sources only, synonyms, top 5
    OFFICIAL_WIDE = "official_wide"  # revision 2: official sources only, all terms, top 8


class Subtask(BaseModel):
    """An independently executable research assignment for one worker."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")
    title: str = Field(min_length=3, max_length=120)
    objective: str = Field(min_length=3, max_length=600)
    attributes: list[str] = Field(min_length=1)
    vendor_ids: list[str] = Field(min_length=1)
    target_cells: list[CellRef] | None = None  # revision subtasks research only these cells
    scope: SourceScope
    strategy: SearchStrategy = SearchStrategy.PRIMARY
    max_searches: int = Field(ge=1, le=60)
    expected_output: str = "One cited claim per vendor × attribute, or an explicit 'not found' with the searches tried."
    enabled: bool = True
    round: int = 0

    @field_validator("attributes")
    @classmethod
    def _known(cls, v: list[str]) -> list[str]:
        unknown = [a for a in v if a not in ATTRIBUTES]
        if unknown:
            raise ValueError(f"unknown attributes: {unknown}")
        return list(dict.fromkeys(v))

    def cells(self) -> list[CellRef]:
        if self.target_cells is not None:
            return list(self.target_cells)
        return [CellRef(vendor_id=v, attribute=a) for a in self.attributes for v in self.vendor_ids]


class PlanStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    version: int = 1
    status: PlanStatus = PlanStatus.DRAFT
    approved_version: int | None = None
    scope: ResearchScope
    subtasks: list[Subtask]
    planner: Literal["rule", "live", "live_fallback_rule"]
    notes: list[str] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="after")
    def _unique_ids(self) -> Plan:
        ids = [s.id for s in self.subtasks]
        if len(ids) != len(set(ids)):
            raise ValueError("subtask ids must be unique")
        return self


# ---------------------------------------------------------------------------------------------------- worker output


class Claim(BaseModel):
    """One cited finding from a worker. Untrusted until the critic validates it."""

    model_config = ConfigDict(extra="forbid")

    vendor_id: str
    attribute: str
    value: ValueT
    source_id: str
    passage_id: str
    quote: str = Field(max_length=1200)
    effective: date | None = None
    worker_id: str
    round: int

    @property
    def cell(self) -> CellRef:
        return CellRef(vendor_id=self.vendor_id, attribute=self.attribute)


class SearchRecord(BaseModel):
    query: str
    cell: CellRef | None
    result_passage_ids: list[str]
    flagged_passage_ids: list[str] = Field(default_factory=list)


class WorkerStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    BUDGET_EXHAUSTED = "budget_exhausted"


class TokenUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0

    def add(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            calls=self.calls + other.calls,
        )


class WorkerResult(BaseModel):
    subtask_id: str
    round: int
    status: WorkerStatus
    claims: list[Claim] = Field(default_factory=list)
    searches: list[SearchRecord] = Field(default_factory=list)
    uncertainty: list[str] = Field(default_factory=list)
    error: str | None = None
    usage: TokenUsage = Field(default_factory=TokenUsage)
    duration_ms: int = 0

    @property
    def retrieved_passage_ids(self) -> set[str]:
        return {pid for s in self.searches for pid in s.result_passage_ids}


# ---------------------------------------------------------------------------------------------------------- critic


class IssueKind(StrEnum):
    INVALID_CITATION = "invalid_citation"
    MISSING_EVIDENCE = "missing_evidence"
    WEAK_EVIDENCE = "weak_evidence"
    STALE_EVIDENCE = "stale_evidence"
    CONFLICT = "conflict"
    ANNOUNCED_CHANGE = "announced_change"
    UNTRUSTED_CONTENT = "untrusted_content"
    WORKER_FAILURE = "worker_failure"


class CriticIssue(BaseModel):
    kind: IssueKind
    cell: CellRef | None = None
    message: str
    source_ids: list[str] = Field(default_factory=list)
    triggers_revision: bool = False


class RejectedClaim(BaseModel):
    claim: Claim
    reason: str


class CriticReport(BaseModel):
    round: int
    accepted_claims: int
    rejected: list[RejectedClaim]
    issues: list[CriticIssue]
    revision_cells: list[CellRef]
    decision: Literal["revise", "synthesize"]
    reason: str


# ----------------------------------------------------------------------------------------------------------- brief


class CellStatus(StrEnum):
    SUPPORTED = "supported"  # official, current, no disagreement
    RESOLVED_CONFLICT = "resolved_conflict"  # disagreement exists; newest official source adopted, others listed
    WEAK = "weak"  # only analyst/community evidence; reported as unverified
    GAP = "gap"  # no valid evidence


class Citation(BaseModel):
    source_id: str
    passage_id: str
    published: date
    authority: Authority
    quote: str


class EvidenceItem(BaseModel):
    value: ValueT
    value_display: str
    citation: Citation
    effective: date | None = None


class CellAssessment(BaseModel):
    cell: CellRef
    status: CellStatus
    value: ValueT | None = None
    value_display: str = "—"
    citation: Citation | None = None
    evidence: list[EvidenceItem] = Field(default_factory=list)  # every accepted claim, newest first
    conflicting: list[EvidenceItem] = Field(default_factory=list)  # accepted claims that disagree with `value`
    announced: list[EvidenceItem] = Field(default_factory=list)  # future-dated official changes
    stale: bool = False
    note: str = ""


class TcoRow(BaseModel):
    vendor_id: str
    total_usd: float | None
    formula: str
    inputs_complete: bool
    caveats: list[str] = Field(default_factory=list)


class Statement(BaseModel):
    text: str
    source_ids: list[str] = Field(default_factory=list)


class SourceRef(BaseModel):
    id: str
    title: str
    publisher: str
    published: date
    doc_type: DocType
    authority: Authority
    vendor_id: str | None


class BudgetSnapshot(BaseModel):
    tool_calls_used: int = 0
    tool_calls_max: int = 0
    peak_concurrency: int = 0
    max_concurrency: int = 0
    rounds_used: int = 0
    max_rounds: int = 0
    usage: TokenUsage = Field(default_factory=TokenUsage)
    tokens_max: int | None = None
    est_cost_usd: float | None = None
    cost_max_usd: float | None = None


class Brief(BaseModel):
    run_id: str
    title: str
    question: str
    mode: str
    reference_date: date
    dataset_version: str
    vendor_ids: list[str]
    vendor_names: dict[str, str]
    attributes: list[str]
    cells: list[CellAssessment]
    facts: list[Statement]
    assumptions: list[Statement]
    gaps: list[Statement]
    recommendations: list[Statement]
    narrative: list[Statement]
    narrative_source: Literal["template", "live_model", "template_after_live_rejected"]
    tco: list[TcoRow]
    sources: list[SourceRef]
    critic_rounds: list[CriticReport]
    budget: BudgetSnapshot
    generated_at: datetime

    def cell(self, vendor_id: str, attribute: str) -> CellAssessment | None:
        return next(
            (c for c in self.cells if c.cell.vendor_id == vendor_id and c.cell.attribute == attribute),
            None,
        )


# ------------------------------------------------------------------------------------------------------------ runs


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"  # finished with budget/timeout truncation; brief still produced
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"  # process stopped mid-run; resumable


TERMINAL_RUN_STATUSES = {RunStatus.COMPLETED, RunStatus.PARTIAL, RunStatus.FAILED, RunStatus.CANCELLED}


class RunEvent(BaseModel):
    seq: int
    ts: datetime
    type: str
    message: str
    subtask_id: str | None = None
    round: int | None = None
    data: dict[str, object] = Field(default_factory=dict)
