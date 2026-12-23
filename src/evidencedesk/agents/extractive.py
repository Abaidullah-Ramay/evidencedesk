"""Fixture-mode research worker: deterministic search + pattern extraction, no model.

It is a genuine worker (it issues real scoped searches and only extracts from what it retrieved), but its "reading"
is the shared value parser rather than a language model. It is therefore exactly as good as the parser on the
generator's templates; fixture metrics measure orchestration, budgets, critique and synthesis — not language
understanding. That limitation is stated wherever fixture results are shown.
"""

from __future__ import annotations

import re
from datetime import date

from evidencedesk.agents.tools import ResearchTools, WorkerOutput
from evidencedesk.corpus.search import Hit
from evidencedesk.domain.catalog import ATTRIBUTES, label_in_sentence
from evidencedesk.domain.models import CellRef, Claim, SearchStrategy
from evidencedesk.domain.values import extract_values, format_value, split_sentences

STRATEGY_TOP_K = {SearchStrategy.PRIMARY: 3, SearchStrategy.OFFICIAL_ALT: 5, SearchStrategy.OFFICIAL_WIDE: 8}
_EFFECTIVE = re.compile(r"[Ee]ffective (\d{4}-\d{2}-\d{2})")


def build_query(vendor_name: str, attribute: str, strategy: SearchStrategy) -> str:
    attr = ATTRIBUTES[attribute]
    if strategy is SearchStrategy.PRIMARY:
        terms = attr.query_terms
    elif strategy is SearchStrategy.OFFICIAL_ALT:
        terms = attr.alt_terms
    else:
        terms = f"{attr.query_terms} {attr.alt_terms}"
    return f"{vendor_name} {terms}"


def claims_from_hit(hit: Hit, cell: CellRef, vendor_name: str, worker_id: str, round_: int) -> list[Claim]:
    """Extract claims for ``cell`` from one retrieved passage, sentence by sentence.

    Vendor attribution: a vendor-specific source speaks only about its vendor; a cross-vendor source must name the
    vendor in the same sentence. This prevents, e.g., a Quillmesh price in a market report being credited to Scrivora.
    """
    if hit.source.vendor_id is not None and hit.source.vendor_id != cell.vendor_id:
        return []
    out: list[Claim] = []
    for sentence in split_sentences(hit.passage.text):
        if hit.source.vendor_id is None and vendor_name not in sentence:
            continue
        m = _EFFECTIVE.search(sentence)
        effective = date.fromisoformat(m.group(1)) if m else None
        for value in extract_values(cell.attribute, sentence):
            out.append(
                Claim(
                    vendor_id=cell.vendor_id,
                    attribute=cell.attribute,
                    value=value,
                    source_id=hit.source.id,
                    passage_id=hit.passage.id,
                    quote=sentence,
                    effective=effective,
                    worker_id=worker_id,
                    round=round_,
                )
            )
    return out


class ExtractiveResearcher:
    """Deterministic worker used in fixture mode (and by the single-pass baseline's extraction step)."""

    def __init__(self, vendor_names: dict[str, str]) -> None:
        self._names = vendor_names

    async def run(self, tools: ResearchTools) -> WorkerOutput:
        st = tools.subtask
        uncertainty: list[str] = []
        cells = st.cells()
        for i, cell in enumerate(cells):
            if tools.searches_left <= 0:
                uncertainty.append(
                    f"Search allowance of {st.max_searches} exhausted; {len(cells) - i} cell(s) "
                    f"not researched in this subtask."
                )
                break
            name = self._names[cell.vendor_id]
            query = build_query(name, cell.attribute, st.strategy)
            hits = await tools.search(query, STRATEGY_TOP_K[st.strategy], cell)
            found = 0
            for hit in hits:
                for claim in claims_from_hit(hit, cell, name, tools.worker_id, st.round):
                    tools.add_claim(claim)
                    found += 1
            if not found:
                uncertainty.append(
                    f"No statement of {label_in_sentence(cell.attribute)} for {name} in "
                    f"{len(hits)} retrieved passage(s) for query “{query}”."
                )
        values: dict[str, set[str]] = {}
        for c in tools.claims:
            values.setdefault(c.cell.key, set()).add(format_value(c.attribute, c.value))
        for key, vals in values.items():
            if len(vals) > 1:
                uncertainty.append(f"{key}: sources disagree ({', '.join(sorted(vals))}).")
        return WorkerOutput(uncertainty=uncertainty)
