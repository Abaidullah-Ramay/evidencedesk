# Evaluation — dev split (fixture mode)

- Generated: 2026-12-22T22:46:43.297441+00:00 · EvidenceDesk 0.1.0
- Dataset: `evidencedesk-corpus-v1` sha256 `10fc04da140900b9` · reference date 2026-06-30 · 8 task(s)
- Mode: fixture: deterministic rule planner + extractive pattern workers; NO language model. Measures orchestration, budgets, critique and conflict handling — not model reading quality.
- Plan approval: simulated (generated plan approved unchanged)

| Metric | Pipeline | Single-pass baseline |
|---|---|---|
| Coverage (cells with a value) | 100.0% (96/96) | 74.0% (71/96) |
| Accuracy vs. labels | 100.0% (96/96) | 58.3% (56/96) |
| Citation-supported claims | 100.0% (123/123) | 100.0% (71/71) |
| Reported values citing official sources | 100.0% (96/96) | 95.8% (68/71) |
| Conflicts acknowledged (≥2 dated sources) | 81.5% (22/27) | 0.0% (0/27) |
| Future-dated changes surfaced | 50.0% (1/2) | 0.0% (0/2) |
| Values adopted from injection passage | 0 | 0 |

## Process limits

- Runs completed: 8/8 (partial: 0)
- Peak concurrent workers: 3 (limit respected: True)
- Tool-call budget respected: True · revision-round limit respected: True
- Tool calls: 147 · critic revision requests: 51 cells · claims rejected by critic: 0
- Latency per task: p50 5 ms, max 18 ms · tokens: unavailable (no model) · cost: unavailable

## Per task

| Task | Status | Agent accuracy | Baseline accuracy | Conflicts (agent / baseline) | Tool calls | Revision cells |
|---|---|---|---|---|---|---|
| T01 Document platform selection (demo) | completed | 48/48 | 17/48 | 11/14 / 0/14 | 76 | 28 |
| T02 Pricing: Quillmesh vs Foliotrove | completed | 6/6 | 3/6 | 3/3 / 0/3 | 9 | 3 |
| T03 Security posture: Scrivora and Docklantern | completed | 6/6 | 5/6 | 1/1 / 0/1 | 6 | 0 |
| T04 Support commitments across all vendors | completed | 12/12 | 11/12 | 1/2 / 0/2 | 19 | 7 |
| T05 Limits: Quillmesh and Scrivora | completed | 6/6 | 5/6 | 2/2 / 0/2 | 10 | 4 |
| T06 TCO for an 80-seat team | completed | 6/6 | 4/6 | 2/2 / 0/2 | 9 | 3 |
| T07 SSO and data residency | completed | 8/8 | 7/8 | 1/2 / 0/2 | 10 | 2 |
| T08 Uploads and API throughput | completed | 4/4 | 4/4 | 1/1 / 0/1 | 8 | 4 |

## Pipeline errors (per cell)

- T01 `FT.eu_residency` — conflict_not_acknowledged: expected_values=['No', 'Yes'], expected_sources=['FT-FORUM', 'FT-TRUST']
- T01 `FT.uptime_sla_pct` — conflict_not_acknowledged: expected_values=['99.95%', '99.9%'], expected_sources=['FT-ANL', 'FT-SLA', 'X-MARKET']
- T01 `DL.api_rate_limit_rpm` — conflict_not_acknowledged: expected_values=['2,400 req/min', '2,000 req/min'], expected_sources=['DL-ANL', 'DL-SPEC']
- T01 `DL.price_business_usd` — announced_change_missed: 
- T04 `FT.uptime_sla_pct` — conflict_not_acknowledged: expected_values=['99.95%', '99.9%'], expected_sources=['FT-ANL', 'FT-SLA', 'X-MARKET']
- T07 `FT.eu_residency` — conflict_not_acknowledged: expected_values=['No', 'Yes'], expected_sources=['FT-FORUM', 'FT-TRUST']
