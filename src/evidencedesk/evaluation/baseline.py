"""Single-pass baseline: one retrieval, no planning, no delegation, no critic.

It retrieves the top ``k`` passages for the whole question once (a "stuff the context" approach), then for every
cell takes the first value found in rank order. It uses the *same* extractor as the fixture workers so the
comparison isolates the effect of decomposition, scoped search, critique and conflict handling.
"""

from __future__ import annotations

from evidencedesk.agents.extractive import claims_from_hit
from evidencedesk.corpus.dataset import Dataset
from evidencedesk.corpus.search import SearchIndex
from evidencedesk.domain.catalog import ATTRIBUTES
from evidencedesk.domain.models import Claim, ResearchScope, SourceScope

BASELINE_TOP_K = 20


def run_baseline(scope: ResearchScope, dataset: Dataset, index: SearchIndex) -> dict[str, Claim | None]:
    names = {v: dataset.vendor_name(v) for v in scope.vendor_ids}
    query = " ".join([scope.question, *names.values(), *(ATTRIBUTES[a].query_terms for a in scope.attributes)])
    # Deliberately naive: no injection guard, no authority or date handling. The evaluation reports whether it adopts
    # the planted injected value, which is part of what the full pipeline is meant to prevent.
    hits = index.rank(query, SourceScope(vendor_ids=list(scope.vendor_ids)), BASELINE_TOP_K)
    out: dict[str, Claim | None] = {}
    for cell in scope.cells():
        first: Claim | None = None
        for hit in hits:
            claims = claims_from_hit(hit, cell, names[cell.vendor_id], "baseline", 0)
            if claims:
                first = claims[0]
                break
        out[cell.key] = first
    return out
