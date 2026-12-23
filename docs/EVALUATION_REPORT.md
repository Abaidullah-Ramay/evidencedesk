# Evaluation report — EvidenceDesk

**What these numbers are:** fixture-mode runs, which are deterministic and call no language model. They measure
orchestration, budgets, the critic, the resolution policy and conflict handling on a synthetic corpus. **They do
not measure how well a language model reads documents.** Live (Claude) mode has not been evaluated yet (see
[Live mode](#live-mode-not-yet-measured)).

## Setup

| | |
|---|---|
| Dataset | `evidencedesk-corpus-v1`, sha256 `10fc04da1409…` (`data/manifest.json`), generator seed `20260630`, reference date 2026-06-30 |
| Corpus | 4 fictional vendors, 36 sources (8 per vendor + 4 cross-vendor), 74 passages, 86 labelled facts, 1 planted prompt-injection passage |
| Tasks | 12: **dev** T01–T08 (96 vendor × criterion cells), **holdout** H01–H04 (66 cells) |
| Labels | Produced by the generator, not by the agent: expected in-force value per cell, expected conflicting sources, announced (future-dated) changes, injected values |
| Pipeline config | ≤3 concurrent workers, ≤2 revision rounds, 90 tool calls/run, 24 searches/subtask, rule planner, plan approved unchanged (simulated reviewer) |
| Baseline | Single pass, no plan/critic/revision: one BM25 query per task (top 20 passages), first extracted value per cell, same extractor. Deliberately has **no** injection guard. |
| Run | 2026-12-22, EvidenceDesk 0.1.0, Python 3.12, macOS. Artifacts: [`reports/fixture-dev/`](../reports/fixture-dev/report.md), [`reports/fixture-holdout/`](../reports/fixture-holdout/report.md) (`metrics.json`, `per_task.jsonl`, `report.md`, one Markdown brief per task) |

Reproduce from the project folder:

```bash
uv run evidencedesk seed
uv run evidencedesk eval --split dev --out reports/fixture-dev
uv run evidencedesk eval --split holdout --out reports/fixture-holdout
# CI checks that a fresh run reproduces the committed metrics (timestamps and latencies ignored):
uv run python scripts/check_eval_reproducible.py reports/fixture-dev .runtime/eval-check-dev
```

## Metrics

| Metric (denominators in brackets) | Dev — pipeline | Dev — baseline | Holdout — pipeline | Holdout — baseline |
|---|---|---|---|---|
| Coverage: cells with a value | **100%** (96/96) | 74.0% (71/96) | **100%** (66/66) | 87.9% (58/66) |
| Accuracy vs. labels | **100%** (96/96) | 58.3% (56/96) | **100%** (66/66) | 66.7% (44/66) |
| Citation-supported claims | 100% (123/123) | 100% (71/71) | 100% (90/90) | 100% (58/58) |
| Reported values citing official sources | 100% (96/96) | 95.8% (68/71) | 100% (66/66) | 98.3% (57/58) |
| Conflicts acknowledged | **81.5%** (22/27) | 0% (0/27) | **95.0%** (19/20) | 0% (0/20) |
| Future-dated changes surfaced | 50% (1/2) | 0% (0/2) | 50% (1/2) | 0% (0/2) |
| Values adopted from the injection passage | 0 | 0 | 0 | 0 |
| Runs completed (not partial/failed) | 8/8 | — | 4/4 | — |
| Peak concurrent workers (limit 3) | 3 | — | 3 | — |
| Tool-call budget / round limit respected | yes / yes | — | yes / yes | — |
| Tool calls · critic revision requests | 147 · 51 cells | — | 102 · 36 cells | — |
| Latency per task (p50 / max) | 5 / 18 ms | — | 6 / 9 ms | — |
| Tokens / cost | unavailable (no model) | — | unavailable | — |

Against the targets in `docs/DATA_AND_EVAL.md`: evidence-supported claim fraction ≥ 0.85 → **1.00** on both splits;
100% worker/budget limits → **met** on both splits. Both are fixture-mode results only.

### Why the 100% figures are less impressive than they look

* The fixture workers use the same value parsers the generator was verified against (every labelled fact is
  recoverable by them, which a test checks). In fixture mode, accuracy is therefore a test of **retrieval,
  scoping, the critic and the resolution policy**, not of reading comprehension. The baseline uses the same
  extractor, so the difference between the two is a fair measure of what plan → critic → revision adds.
* "Citation-supported" is 100% for the baseline as well, because the extractor only ever quotes real sentences.
  The critic's rejection of invented or misattributed citations is exercised by tests
  (`tests/unit/test_policy.py`, `test_critic_and_planner.py`, `test_live_adapter_contract.py`). The fixture eval
  never triggers it: 0 claims rejected.
* The injection metric is 0 for the baseline too, but only by luck. The injected passage does reach the baseline's
  top 20 in some tasks (e.g. T06, H04). A higher-ranked passage wins its first-value rule instead: the stale 2025
  price sheet, so the baseline reports $30, which is also wrong. The pipeline's guard is tested directly (the planted
  passage is flagged and never returned to workers).
* The corpus is small (74 passages) and the conflicts were planted deliberately. A real corpus would be messier.

## Failure analysis

All pipeline errors (both splits) fall into two classes:

1. **Conflict not acknowledged (dev 5, holdout 1).** Example: dev T01 / holdout H03 `FT.eu_residency`. The
   adopted value ("No", FT-TRUST, official) is correct, but the dissenting community post (FT-FORUM, "Yes") was
   never retrieved. Once a cell has current official evidence, workers stop searching it, and the critic only
   requests revisions for weak, missing or stale cells. This is a deliberate trade of budget for completeness. It
   means low-authority dissent can go unmentioned. Similar cases: `FT.uptime_sla_pct` (an analyst and a market
   report say 99.9%, the official SLA says 99.95%), `DL.api_rate_limit_rpm`.
2. **Announced change missed (dev 1, holdout 1).** `DL.price_business_usd`: the release note announcing $35
   from 2026-08-01 is not retrieved, so the brief adopts $33 without the warning. **This one matters.** In holdout
   H04 (2-year TCO, 500 seats) the Docklantern TCO is computed at $33/user. The planted price rise would raise it.
   The TCO row should at least carry the announced-change caveat (the code supports this when the evidence is
   found).

Possible fixes, not applied, to avoid tuning against the holdout: a cheap "date sweep" revision that searches each
vendor's release notes once per run, and a dissent probe for criteria where official evidence exists but only one
source was seen.

## Manual review of holdout briefs

Done by Claude, the coding agent that built the project, **not by a human reviewer**. It was a read-through of all
four holdout briefs (`reports/fixture-holdout/briefs/`) against the rubric: values cited and dated; conflicts named,
not averaged; facts, assumptions, gaps and recommendations kept separate; no claims beyond the evidence; fictional
disclaimer present.

* All four briefs carry the synthetic-scenario disclaimer and the fixture-mode note, and cite a dated source ID for
  every cell.
* Conflicts are shown with both values and source IDs. For example, H04: "Adopted $21 (QM-PRICE-26, 2026-03-01);
  disagreeing $18 (QM-PRICE-25, 2025-07-01)". None were averaged.
* Recommendations stay within scope. H04 (pricing only) recommends on TCO alone and does not invoke the security
  baseline. H03 states "Foliotrove does not meet the security baseline (EU data residency)" with sources.
* Weakness: H04's "confirm in writing" list names the conflicting price cells but cannot mention the missed
  Docklantern price rise. The brief is internally consistent yet incomplete (failure class 2).
* Weakness: the template narrative lists only the first three conflicts in prose. The rest appear only in the
  "Conflicting and dated evidence" section.

## Live mode (not yet measured)

The live path (Claude planner, tool-loop workers, narrative) is implemented and contract-tested against a fake
client: request shape, error mapping, refusals, turn and budget limits, invented-citation rejection, narrative
validation. **No live run has been made**, because that needs an Anthropic credential and approval to spend. To
measure it under the per-run caps ($3 estimated cost, 400k tokens):

```bash
ant auth login            # or: export ANTHROPIC_API_KEY=...
EVIDENCEDESK_RUN_LIVE_TESTS=1 uv run pytest -m live -s          # one small task (T03), ≤ $1 cap
uv run evidencedesk eval --split dev --mode live --limit 2 --confirm-spend --out reports/live-dev
```

A live report must record the model, date, token usage, estimated cost and failures, and must not be tuned on the
holdout.
