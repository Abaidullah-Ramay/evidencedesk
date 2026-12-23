"""Scoped lexical search over corpus passages (Okapi BM25).

BM25 is enough for a 36-document corpus, is deterministic (ties broken by passage id) and needs no model download.
Scope filtering happens *before* ranking, so a worker can never receive a passage outside its assignment no matter
what query it sends.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from evidencedesk.corpus.dataset import Dataset
from evidencedesk.corpus.guard import looks_like_injection
from evidencedesk.domain.models import Passage, Source, SourceScope

_TOKEN = re.compile(r"[a-z0-9]+(?:[.-][a-z0-9]+)*")
_STOP = frozenset(
    "a an and are as at be by for from has have in is it its of on or our the their this to we with what which "
    "how do does who".split()
)
MAX_QUERY_CHARS = 300
MAX_TOP_K = 8


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]


@dataclass(frozen=True)
class Hit:
    passage: Passage
    source: Source
    score: float
    flagged: bool  # instruction-like text detected; never citable


class SearchIndex:
    """BM25 index; document text = source title + section heading + passage text."""

    def __init__(self, dataset: Dataset, k1: float = 1.4, b: float = 0.75) -> None:
        self._ds = dataset
        self._k1, self._b = k1, b
        self._docs: dict[str, Counter[str]] = {}
        self._len: dict[str, int] = {}
        df: Counter[str] = Counter()
        for pid, p in dataset.passages.items():
            src = dataset.sources[p.source_id]
            toks = tokenize(f"{src.title} {p.heading} {p.text}")
            self._docs[pid] = Counter(toks)
            self._len[pid] = len(toks)
            df.update(set(toks))
        n = len(self._docs)
        self._avg = sum(self._len.values()) / max(n, 1)
        self._idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self._flagged = {pid for pid, p in dataset.passages.items() if looks_like_injection(p.text)}

    def _in_scope(self, source: Source, scope: SourceScope) -> bool:
        if source.authority not in scope.authorities:
            return False
        if source.vendor_id is None:
            return scope.include_cross_vendor
        return source.vendor_id in scope.vendor_ids

    def search(self, query: str, scope: SourceScope, top_k: int) -> list[Hit]:
        """Worker-facing search: query length and ``top_k`` are capped."""
        if not query.strip():
            raise ValueError("query must not be empty")
        return self.rank(query[:MAX_QUERY_CHARS], scope, max(1, min(top_k, MAX_TOP_K)))

    def rank(self, query: str, scope: SourceScope, k: int) -> list[Hit]:
        """Uncapped ranking, used only by the evaluation baseline's single large retrieval."""
        terms = tokenize(query)
        scored: list[tuple[float, str]] = []
        for pid, tf in self._docs.items():
            src = self._ds.sources[self._ds.passages[pid].source_id]
            if not self._in_scope(src, scope):
                continue
            score = 0.0
            for t in terms:
                f = tf.get(t, 0)
                if f:
                    denom = f + self._k1 * (1 - self._b + self._b * self._len[pid] / self._avg)
                    score += self._idf.get(t, 0.0) * f * (self._k1 + 1) / denom
            if score > 0:
                scored.append((score, pid))
        scored.sort(key=lambda x: (-x[0], x[1]))
        hits = []
        for score, pid in scored[:k]:
            p = self._ds.passages[pid]
            hits.append(
                Hit(
                    passage=p, source=self._ds.sources[p.source_id], score=round(score, 4), flagged=pid in self._flagged
                )
            )
        return hits

    @property
    def flagged_passage_ids(self) -> frozenset[str]:
        return frozenset(self._flagged)
