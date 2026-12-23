# Architecture — EvidenceDesk

This document describes the system **as built**. The original design brief is preserved verbatim in the
[appendix](#appendix-original-design-brief-preserved).

## Overview

EvidenceDesk turns a scoped vendor-comparison question into a cited decision brief:

**scope → plan → human edit/approve → ≤3 parallel research workers → independent critic → ≤2 bounded revision rounds → synthesis → Markdown export.**

Everything runs over a local, fictional corpus (36 documents, 74 passages). Two execution modes share one
orchestrator, one tool layer and the same validators:

| | Fixture mode (default) | Live mode (opt-in) |
|---|---|---|
| Planner | Rule-based: one subtask per requested dimension | Claude (`claude-opus-5-5`, structured output) → normalised by code; falls back to the rule plan |
| Workers | Deterministic extractive pattern workers | Claude tool loop over `search_corpus` (≤6 turns per worker) |
| Critic | Deterministic code | **Same** deterministic code |
| Narrative | Template | Claude paragraphs, validated; template if rejected |
| Network | None | Anthropic API only |

## Component diagram

```mermaid
flowchart LR
    subgraph Client["Client (loopback)"]
        UI["Streamlit UI :8506<br/>ui/app.py"]
        CLI["CLI<br/>evidencedesk demo · eval · smoke"]
    end

    subgraph API["FastAPI :8106 — api/app.py"]
        R["Routes + error envelope<br/>id/path validation"]
    end

    subgraph Service["services/research.py"]
        S["ResearchService<br/>plan versions · approval gate<br/>run lifecycle · idempotency · resume"]
    end

    subgraph Orchestration["orchestration/"]
        G["LangGraph StateGraph<br/>research → critique → (revise ⟲ ≤2) → synthesize"]
        C["Coordinator<br/>Semaphore(≤3) · per-worker timeout<br/>TaskGroup · reuse on resume"]
        B["RunBudget<br/>tool calls · tokens · est. cost · peak concurrency"]
    end

    subgraph Agents["agents/"]
        P["Planner<br/>rule | live"]
        W["Workers<br/>extractive | live tool loop"]
        K["Critic (code)<br/>citation validity · coverage · dates · conflicts"]
        Y["Synthesizer<br/>policy · TCO · facts/assumptions/gaps/recs"]
    end

    subgraph Tools["Trust boundary: the only thing workers can touch"]
        T["ResearchTools.search<br/>scoped BM25 · per-subtask allowance<br/>injection-flagged passages excluded"]
    end

    subgraph Data["Local state"]
        DS[("Fictional corpus<br/>data/generated/*.json<br/>hash-checked vs manifest")]
        DB[("SQLite .runtime/<br/>plans · runs · events · worker_results")]
    end

    LLM(["Anthropic Messages API<br/>live mode only"])

    UI -->|HTTP JSON| R
    CLI -->|HTTP / in-process| R
    R --> S
    S --> P
    S --> G
    S <--> DB
    G --> C --> W
    G --> K
    G --> Y
    C --> B
    W --> T --> DS
    K --> DS
    P -.live.-> LLM
    W -.live.-> LLM
    Y -.live narrative.-> LLM
```

Trust boundaries: retrieved document text, model output and user text are untrusted. Workers never see the
filesystem, the network or other workers' state — only `ResearchTools`, scoped to the vendors and source
authorities of their subtask. Routing, round limits, budgets and approval live in code, not prompts.

## Run graph

```mermaid
stateDiagram-v2
    [*] --> research: approved plan (enabled subtasks, round 0)
    research --> critique: WorkerResults (claims, searches, uncertainty)
    critique --> research: decision = revise<br/>(round < 2, new evidence last round,<br/>escalation strategy left)
    critique --> synthesize: decision = synthesize
    synthesize --> [*]: Brief + Markdown
```

* **research** — the coordinator runs the round's subtasks with `asyncio.TaskGroup` under an
  `asyncio.Semaphore(max_concurrent_workers ≤ 3)`. `RunBudget.worker_started()` records peak concurrency and
  asserts the bound. Each worker has a timeout; timeouts, provider errors and budget exhaustion become worker
  statuses, not crashes.
* **critique** — `agents/critic.py` validates every claim from every round (below), applies the resolution
  policy per cell and decides `revise` or `synthesize`. Revision subtasks target only weak/missing/stale cells, are
  restricted to **official** sources and escalate strategy: `official_alt` (synonym terms, top 5) then
  `official_wide` (all terms, top 8). Termination is guaranteed three ways: the round limit (≤2), a no-progress
  check (a revision that added no accepted claim stops the loop) and exhaustion of escalation strategies. LangGraph's
  `recursion_limit=20` is a backstop.
* **synthesize** — builds the comparison matrix, TCO, facts, assumptions, gaps and recommendations
  deterministically, then the narrative (template, or validated live prose).

### Citation validation (the critic)

A claim is accepted only if **all** hold (`domain/policy.py::validate_claim`):

1. the vendor × criterion is in the run's scope;
2. the cited passage exists and belongs to the cited source;
3. the passage is not flagged as instruction-like (prompt-injection guard);
4. **this worker actually retrieved it** (from its own search records);
5. the quote is a verbatim excerpt of the passage, and the quote itself states the claimed value;
6. vendor attribution holds (vendor-specific sources speak only about their vendor; cross-vendor sources must name it).

This is what makes invented citations fail: a model can name any passage ID, but it cannot make the passage contain
its value or appear in its own search history.

### Resolution policy

Per cell, among accepted claims: evidence dated after the reference date (2026-06-30) is reported as an
**announced change**, never adopted. Of in-force evidence, the best is official > analyst > community, then newest.
Disagreeing in-force values are listed with their dated source IDs (**resolved conflict**), never averaged. Only
analyst/community evidence → **weak / unverified**. Newest official evidence older than 270 days (180 for pricing)
is flagged **stale** and triggers a revision request. TCO uses only official values:
`price × 12 × years × seats × (1 − annual discount) + onboarding fee`; any missing input makes the row incomplete
rather than guessed.

## Decisions (ADRs)

| # | Decision | Rationale / trade-off |
|---|---|---|
| D1 | Python 3.12, uv lockfile, `src/evidencedesk` | Reproducible installs (`uv sync --frozen`) |
| D2 | **LangGraph 1.3 `StateGraph`** for the loop; fan-out is an explicit semaphore inside the research node | Routing and round limits are inspectable graph code; a semaphore makes the ≤3 bound measurable. LangGraph's own `Send` fan-out has no built-in concurrency cap. |
| D3 | Plan approval as a versioned HTTP resource (approve **by version**; edit resets approval; stale version → 409) instead of a LangGraph interrupt | The human gate survives restarts and cannot be satisfied by a stale approval |
| D4 | **Critic in code**, not an LLM | Citation validity, coverage, dates and conflicts are objectively checkable; a model must not approve its own citations |
| D5 | Fixture mode = rule planner + extractive workers through the same tools/critic | Deterministic, keyless, exercises real orchestration. It cannot measure language understanding — documented everywhere it is reported. |
| D6 | Anthropic **Messages API** with a manual tool loop; not Managed Agents or the Agent SDK | The corpus is local and tool scope must be enforced in-process; no hosted sandbox or session storage is wanted. The manual loop lets code count turns, searches and tokens. |
| D7 | `claude-opus-5-5`; planner/narrative effort `medium`, workers `low`; thinking left at the model default (adaptive, always on for this model); server-side refusal fallback beta (`fallbacks: "default"`) | Workers do simple extraction; effort is the cost lever. Forced `tool_choice` is not allowed on this model, so the tool is `strict` and the prompt steers. Configurable via env. |
| D8 | SQLite (WAL) under `.runtime/` for plans, runs, events, per-worker results | Resumable runs without an external service. A restart marks in-flight runs `interrupted`; resume reuses completed worker results. |
| D9 | Stale window 270 days (pricing 180) | **Tuned on the dev split** (T01 missed two superseded values with a pricing-only rule). Holdout was run once after this choice and not used for tuning. |

**How dependency APIs were verified.** No web documentation was fetched during the build. APIs were verified by
introspecting the installed, locked package versions (signatures, a runnable LangGraph graph, `draw_mermaid()`), and
the Anthropic request shape against the bundled Claude API reference available to the build tooling. Versions:
langgraph 1.3.6, fastapi 0.168.4, pydantic 2.14.4, anthropic 2.25.0, streamlit 1.69 (see `uv.lock`).

## API contract

All errors use one envelope: `{"error": {"code", "message", "details"}}` (including unknown routes and validation
errors). Path IDs are validated (`^[0-9a-f]{32}$`; source IDs `^[A-Z0-9-]{2,24}$`). OpenAPI is served at `/docs`.

| Method & path | Purpose | Notable errors |
|---|---|---|
| `GET /healthz` | Liveness | — |
| `GET /readyz` | Readiness: dataset hash matches manifest, store reachable (live mode: credentials present) | 503 |
| `GET /config` | Mode, limits, model settings (no secrets) | — |
| `GET /corpus`, `GET /corpus/sources/{id}`, `GET /criteria`, `GET /tasks` | Corpus browser; tasks exclude evaluation labels | 404 |
| `POST /plans` | `{task_id}` **or** `{scope}` → draft plan | 404, 422 |
| `GET/PUT /plans/{id}` | Read / edit subtasks (title, objective, criteria, enabled, search allowance) with `version` | 409 `stale_plan`, 422 `invalid_plan` |
| `POST /plans/{id}/approve` | Approve a specific `version` | 409 |
| `POST /research-runs` | Start; optional `Idempotency-Key` header returns the same run on retry | 409 `plan_not_approved`, 429 `too_many_runs` |
| `GET /research-runs[/{id}]` | Status + budget snapshot | 404 |
| `GET /research-runs/{id}/events?after=n` | Ordered structured events (tool calls, worker status, critic reports) | — |
| `GET /research-runs/{id}/report[.md]` | Brief JSON / Markdown | 409 `report_not_ready` |
| `POST /research-runs/{id}/cancel` · `/resume` | Cancel a running run; resume an interrupted/failed one (plan version must match) | 409 |

Run statuses: `queued → running → completed | partial | failed | cancelled | interrupted`. `partial` means the brief
was produced but a worker failed/timed out or a budget was exhausted.

## Guardrails and threats

| Threat | Control | Residual risk |
|---|---|---|
| Invented / misattributed citations | Code critic (six checks above); rejected claims listed in the brief | A model could cite a real passage whose sentence supports a value for the wrong reason (parsers check value presence, not semantics) |
| Prompt injection in documents | Regex guard flags instruction-like passages at index time; flagged passages are never returned to workers or citable; tool results wrapped as untrusted data; system prompts say documents are data | Regex guards are bypassable; the critic's verbatim/retrieval checks still bound what can enter the brief |
| Runaway agents / cost | ≤3 workers (hard cap), ≤2 revision rounds (hard cap), 90 tool calls/run, per-subtask search allowance, ≤6 model turns/worker, per-worker and per-run timeouts, token cap (400k) and estimated-cost cap ($3) per run, ≤2 active runs | Cost cap is an estimate from list prices and may overshoot by one call |
| Stale or forged approval | Approve-by-version; any edit resets approval; runs pin `plan_version` | No real authentication: the demo has a single simulated reviewer |
| Duplicate side effects | `Idempotency-Key` per plan; runs are read-only research anyway | — |
| Path traversal / oversized input | Strict ID patterns, Pydantic limits on every field, `extra="forbid"` | — |
| Secrets | Read only by the Anthropic SDK from env/`ant` profile; never logged; `.env` ignored; no hosted tracing | — |
| Real-world harm | All vendors and figures are fictional and labelled so in UI, briefs and exports | — |

## Code map

```text
src/evidencedesk/
  config.py                 settings (EVIDENCEDESK_*), hard caps, reference date
  domain/                   catalog (12 criteria), models, value parsers, resolution policy + TCO
  corpus/                   deterministic generator, dataset loader/hash check, BM25 search, injection guard
  agents/                   planner, extractive worker, tools, critic, synthesizer, live (Claude) agents
  orchestration/            budget, coordinator, LangGraph graph, events
  adapters/                 SQLite store, Anthropic gateway (budget check, error mapping, refusal handling)
  services/research.py      use cases: plans, approval, runs, cancel/resume
  api/app.py                FastAPI app factory, routes, error envelope
  evaluation/               baseline, scoring, runner (metrics.json, per_task.jsonl, report.md, briefs)
  report/markdown.py        Markdown export
  cli.py                    seed · api · ui · demo · eval · smoke
ui/                         Streamlit work surface + small HTTP client
scripts/                    ui_smoke.py (Playwright), check_eval_reproducible.py
tests/                      unit · integration · e2e (process) · opt-in live
```

---

## Appendix: original design brief (preserved)

## Proposed stack
Python, FastAPI, LangGraph or current official deep-agent library (verify stable APIs and justify choice), Pydantic, local searchable source corpus, Streamlit. Separate planner, researcher, reviewer and synthesizer.

UI / API: Streamlit; FastAPI. Assigned local API/UI ports: 8106 / 8506. Make configurable. Verify current official docs for the chosen stable versions. This is a design starting point; if an alternative materially improves fit, document the reason before changing.

### System flow
Scope → plan → confirm/accept plan → dispatch <=3 workers → gather cited findings → reconcile/critique → bounded revision rounds (max 2) → synthesize validated report → export.

### Core technical design
Planner and coordinator manage shared state. Workers receive only assigned task and source scope; no global mutation or cross-worker secret/state access. Use bounded executor with timeouts, cancellation, max total tool calls and token/cost caps where known. Store normalized source metadata (title, date, ID, source sections). Critic verifies citations refer to retrieved passages; conflicting claims stay qualified. Save resumable task state where practical. Demonstrate actual delegated execution in live mode, fixture deterministic run is clearly simulated.

### Interface sketch
GET /corpus, POST /plans, POST /plans/{id}/approve, POST /research-runs, GET /research-runs/{id}, GET /research-runs/{id}/events, GET /research-runs/{id}/report; /healthz, /readyz.

Finalize request/response schemas, error format, authentication/simulation boundaries, state IDs and concurrency behavior in implementation. Document actual OpenAPI or MCP interfaces. Expose safe readiness/liveness probes when meaningful. API route names are suggestions, not a contract with external systems.

### Suggested directory structure to adapt
```text
06-deep-research-agent/
  CLAUDE.md
  README.md
  .claude/rules/
  .github/workflows/ci.yml
  docs/
    ARCHITECTURE.md  # actual diagram and decisions (update existing guide)
    BUILD_STATUS.md
    CASE_STUDY.md
    EVALUATION_REPORT.md
    DEPLOYMENT.md
  src/<python_package>/
    config.py
    domain/          # policies, types, core business operations
    orchestration/   # workflow / agent / protocol / run state as relevant
    adapters/        # provider, storage, protocol integration
    services/        # use cases and dependency boundaries
    api/             # app factory, routes, schemas, errors; where needed
    observability/   # events, traces, telemetry; keep small
  frontend/          # Next.js/TypeScript if selected, or Streamlit UI
  scripts/           # seed, smoke, evaluation scripts or documented CLI
  data/fixtures/     # small source fixtures or reproducible generators
  tests/
    unit/
    integration/
    e2e/
  pyproject.toml
  <dependency lockfile>
  .env.example
  .gitignore
  Dockerfile / compose.yaml (only if needed)
```

Avoid empty directories or excess layers; trim this to the real design. Keep Python imports rooted in the project package; use a tested install command. The existing docs/ARCHITECTURE.md file can evolve to represent the actual architecture rather than creating a case-only duplicate.

### Provider / secrets configuration
Prefer an explicit adapter interface with a deterministic fixture implementation and a live implementation. Document exact environment variables (e.g., execution mode, API base URL, model ID, project-scoped provider key as appropriate), not actual values. Fixture execution is default and must not make external network calls for model work. Live integrations require explicit configuration; show clear errors for missing creds. If real credentials or models are unavailable, implement and contract-test the integration and honestly mark live smoke as pending. Follow guardrail rules and record the actual limits in README.

### Decisions to record
State model/schema, data persistence, provider choice/versions, interface contracts, retry and timeout limits, security policy, evaluation and deployment trade-offs. Add actual architecture Mermaid diagram with components, graph/agent/tool decisions and trust boundaries. Ensure diagram agrees with code.
