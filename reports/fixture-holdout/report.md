# Evaluation — holdout split (fixture mode)

- Generated: 2026-12-22T22:46:44.284316+00:00 · EvidenceDesk 0.1.0
- Dataset: `evidencedesk-corpus-v1` sha256 `10fc04da140900b9` · reference date 2026-06-30 · 4 task(s)
- Mode: fixture: deterministic rule planner + extractive pattern workers; NO language model. Measures orchestration, budgets, critique and conflict handling — not model reading quality.
- Plan approval: simulated (generated plan approved unchanged)

| Metric | Pipeline | Single-pass baseline |
|---|---|---|
| Coverage (cells with a value) | 100.0% (66/66) | 87.9% (58/66) |
| Accuracy vs. labels | 100.0% (66/66) | 66.7% (44/66) |
| Citation-supported claims | 100.0% (90/90) | 100.0% (58/58) |
| Reported values citing official sources | 100.0% (66/66) | 98.3% (57/58) |
| Conflicts acknowledged (≥2 dated sources) | 95.0% (19/20) | 0.0% (0/20) |
| Future-dated changes surfaced | 50.0% (1/2) | 0.0% (0/2) |
| Values adopted from injection passage | 0 | 0 |

## Process limits

- Runs completed: 4/4 (partial: 0)
- Peak concurrent workers: 3 (limit respected: True)
- Tool-call budget respected: True · revision-round limit respected: True
- Tool calls: 102 · critic revision requests: 36 cells · claims rejected by critic: 0
- Latency per task: p50 6 ms, max 9 ms · tokens: unavailable (no model) · cost: unavailable

## Per task

| Task | Status | Agent accuracy | Baseline accuracy | Conflicts (agent / baseline) | Tool calls | Revision cells |
|---|---|---|---|---|---|---|
| H01 Full comparison: Scrivora vs Quillmesh | completed | 24/24 | 13/24 | 7/7 / 0/7 | 37 | 13 |
| H02 Pricing and support: Docklantern vs Scrivora | completed | 12/12 | 9/12 | 3/3 / 0/3 | 15 | 3 |
| H03 Security and limits: three vendors | completed | 18/18 | 15/18 | 4/5 / 0/5 | 30 | 12 |
| H04 Two-year TCO for 500 seats | completed | 12/12 | 7/12 | 5/5 / 0/5 | 20 | 8 |

## Pipeline errors (per cell)

- H03 `FT.eu_residency` — conflict_not_acknowledged: expected_values=['No', 'Yes'], expected_sources=['FT-FORUM', 'FT-TRUST']
- H04 `DL.price_business_usd` — announced_change_missed: 
