# EvidenceDesk — build status

Living implementation log. Updated at each milestone. Dates are build dates (2026-12-23).

## Plan (milestones)

- [x] M1 Scope & design — read guides, verify dependency APIs, ADRs, guardrail list, contracts
- [x] M2 Foundations — uv project + lock, config, domain models, deterministic synthetic corpus + tasks + manifest, data tests
- [x] M3 Vertical slice — rule planner → bounded coordinator (≤3 workers) → critic → synthesizer → Markdown, via CLI and API
- [x] M4 Core features — plan edit/approve, SQLite run state + events + resume, live Anthropic adapters (planner, researcher tool loop, narrative), budgets, Streamlit work surface _(live adapters contract-tested only; live smoke pending approval)_
- [x] M5 Evaluation & red-team — dev/holdout scoring vs single-pass baseline, negative tests (invented citations, injection, budget, timeouts, stale approvals)
- [x] M6 Delivery — lint/format/types/tests/eval from clean state, Docker/Compose, CI, README, CASE_STUDY, DEPLOYMENT, EVALUATION_REPORT, screenshots _(no push/deploy, by instruction)_

## Architecture decisions (summary — details in docs/ARCHITECTURE.md)

| # | Decision | Why |
|---|---|---|
| D1 | Python 3.12, uv lockfile, `src/evidencedesk` package | Matches brief; reproducible installs |
| D2 | LangGraph 1.3 `StateGraph` for the research → critique → (revise ⟲ ≤2) → synthesize loop; coordinator fan-out is an explicit `asyncio` semaphore inside the research node | Routing/round limits live in code and are inspectable; semaphore makes the ≤3-worker bound measurable (peak concurrency is recorded) |
| D3 | Plan approval is an HTTP resource (versioned plan, approve-by-version) rather than a LangGraph interrupt | Human gate survives restarts; stale approvals are rejected with 409 |
| D4 | Critic is deterministic code, not an LLM | Citation validity, coverage, dates and conflicts are objectively checkable; prevents a model from approving its own invented citations |
| D5 | Fixture mode = rule-based planner + extractive pattern workers over the same corpus/search tools; live mode = Claude planner, Claude tool-loop workers, Claude narrative; both pass through the same validators | Fixture is deterministic, keyless and exercises real orchestration; live is a separate, opt-in adapter |
| D6 | Anthropic Messages API (manual tool loop), not Managed Agents | The corpus is local, tool scope must be enforced in-process, and no hosted sandbox is wanted |
| D7 | SQLite under `.runtime/` for plans, runs, events and per-worker results | Resumable runs, no external service |
| D8 | Stale-evidence window 270 days (pricing 180) | **Dev-split tuning**: T01 missed two superseded values with a pricing-only rule. Holdout run once afterwards, not used for tuning |
| D9 | API verification by introspecting locked packages + bundled Claude API reference; no web fetch | Recorded limitation; versions pinned in `uv.lock` |

## Risks

- Fixture extractor is pattern-based against generator templates → fixture metrics validate orchestration, not language understanding (documented, not hidden).
- Live mode cost/latency/quality unmeasured until a key and spend are approved (still open).
- Synthetic data bias: conflicts are deliberately planted; real corpora are messier.

## Progress log

### 2026-12-23

**M1 Scope & design.** Read all guides and rules. Resolved versions with uv and introspected the installed packages
(langgraph 1.3.6, fastapi 0.168.4, pydantic 2.14.4, anthropic 2.25.0, streamlit 1.69, pytest 9.2, ruff 0.17.8,
mypy 2.5). No web docs were fetched. Decisions D1–D9 above; the threat list is in `docs/ARCHITECTURE.md`.

**M2 Foundations.** uv project + `uv.lock`, settings, domain models, a deterministic generator (36 sources,
74 passages, 86 labelled facts, 12 tasks), and `data/manifest.json` (sha256 `10fc04da1409…`). Every planted fact is
recoverable by the value parsers, and none are spurious.

**M3 Vertical slice.** Rule planner → coordinator (≤3) → critic → synthesizer → Markdown, via CLI and API. T01 first
scored 46/48 (two superseded values were not refreshed). After the stale window was extended to all criteria (D8):
48/48, 76/90 tool calls, peak 3/3, 2/2 rounds.

**M4 Core features.** Plan edit/approve-by-version, SQLite runs/events/resume, idempotency, cancel. Anthropic gateway
(budget check, error mapping, refusal handling, fallback beta), live planner, tool-loop researcher and narrative.
Streamlit work surface. Fixes found while running: the SQLite WAL pragma inside a transaction crashed the API
startup; a pandas boolean-mask bug in the Corpus filter; deprecated `use_container_width`; acronym-safe labels in
objectives ("SAML SSO", not "saml sso"); unknown-route 404s did not use the error envelope.

**M5 Evaluation & red-team.** Fixture eval on dev, and holdout run once. Dev: accuracy 96/96 vs baseline 56/96,
conflicts 22/27 vs 0/27. Holdout: 66/66 vs 44/66, conflicts 19/20 vs 0/20. Limits respected on every run. Failure
classes (unacknowledged low-authority dissent; one missed announced price rise) are documented, not tuned away. The
holdout brief review was done by Claude (the coding agent), not a human. Negative tests cover invented, paraphrased,
unretrieved and misattributed citations, flagged passages, critic termination, timeouts, provider errors, budget
exhaustion, stale approvals, scope escape, duplicate runs and restart/resume.

**M6 Delivery.** Verified results:

| Check | Result |
|---|---|
| `ruff check` / `ruff format --check` (src, tests, ui, scripts) | clean |
| `mypy` (strict, 38 files) | clean |
| `pytest` | 90 passed, 1 skipped (live, opt-in) |
| `evidencedesk seed` | manifest hash verified |
| `evidencedesk eval` dev + holdout | committed under `reports/`; a fresh run reproduces them (`scripts/check_eval_reproducible.py`) |
| `evidencedesk smoke` vs local API | completed (T01: 121 events, report.md ≈20 KB) |
| Playwright UI smoke (`scripts/ui_smoke.py`) | passed vs local servers and vs Compose; screenshots in `docs/screenshots/` |
| `docker build` + `docker compose up` | api + ui healthy, non-root uid 10001, smoke completed; stack torn down |
| Clean-copy run (fresh folder without .venv/.runtime/generated data: `uv sync --frozen`, lint, types, seed, tests, eval reproduction, demo) | passed; it caught one unformatted script, now fixed |

**Pending (needs the user):** a live Anthropic run (credentials + spend approval), a license choice, and any
push/deploy.
