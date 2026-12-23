"""The capability set handed to one research worker.

A worker gets exactly this object: scoped search, read-back of passages *it* retrieved, and a place to put claims.
It has no reference to run state, other workers, the store, settings or credentials. Every limit is enforced here in
code (per-subtask search allowance, run-wide tool budget, source scope, flagged-passage exclusion), so a live model
cannot talk its way past them.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field

from evidencedesk.corpus.search import Hit, SearchIndex
from evidencedesk.domain.models import CellRef, Claim, Passage, SearchRecord, Subtask, TokenUsage
from evidencedesk.orchestration.budget import RunBudget

SearchListener = Callable[[str, SearchRecord], None]


class SearchAllowanceExceededError(RuntimeError):
    """This worker used all searches its subtask allows (other workers are unaffected)."""


@dataclass
class WorkerOutput:
    """What a researcher returns besides the claims it recorded via ``ResearchTools.add_claim``."""

    uncertainty: list[str]
    usage: TokenUsage = field(default_factory=TokenUsage)


class ResearchTools:
    def __init__(
        self,
        *,
        index: SearchIndex,
        subtask: Subtask,
        worker_id: str,
        budget: RunBudget,
        latency_s: float = 0.0,
        on_search: SearchListener | None = None,
    ) -> None:
        self._index = index
        self.subtask = subtask
        self.worker_id = worker_id
        self._budget = budget
        self._latency_s = latency_s
        self._on_search = on_search
        self.searches: list[SearchRecord] = []
        self.claims: list[Claim] = []
        self._retrieved: dict[str, Passage] = {}

    @property
    def searches_left(self) -> int:
        return self.subtask.max_searches - len(self.searches)

    async def search(self, query: str, top_k: int, cell: CellRef | None = None) -> list[Hit]:
        """Scoped search. Raises when this worker's allowance or the run budget is exhausted."""
        if self.searches_left <= 0:
            raise SearchAllowanceExceededError(f"subtask {self.subtask.id} allows {self.subtask.max_searches} searches")
        self._budget.charge_tool_call()  # raises BudgetExceededError for the whole run
        if self._latency_s:
            await asyncio.sleep(self._latency_s)  # simulated I/O latency (fixture mode only)
        else:
            await asyncio.sleep(0)  # still yield so sibling workers interleave
        hits = self._index.search(query, self.subtask.scope, top_k)
        usable = [h for h in hits if not h.flagged]
        for h in usable:
            self._retrieved[h.passage.id] = h.passage
        record = SearchRecord(
            query=query,
            cell=cell,
            result_passage_ids=[h.passage.id for h in usable],
            flagged_passage_ids=[h.passage.id for h in hits if h.flagged],
        )
        self.searches.append(record)
        if self._on_search:
            self._on_search(self.worker_id, record)
        return usable

    def retrieved_passage(self, passage_id: str) -> Passage | None:
        """Read-back is limited to passages this worker actually retrieved."""
        return self._retrieved.get(passage_id)

    def add_claim(self, claim: Claim) -> None:
        self.claims.append(claim)
