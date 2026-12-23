# Case study — EvidenceDesk: a deep-research agent that has to show its sources

*Portfolio project. All vendors, documents and figures are fictional. Results come from deterministic fixture runs.
The Claude-backed mode is implemented and contract-tested but has not been run against the live API yet.*

## Problem

Comparing vendors on security, limits, support and cost means answering dozens of small questions across documents
that disagree. A price sheet from last year conflicts with this year's. A release note quietly supersedes a spec. A
forum post contradicts the SLA. A single-pass chatbot answer usually returns one plausible value per question, with
citations that may not hold up. The person making the decision needs every number traced to a dated source, the
disagreements shown rather than smoothed over, and the gaps marked as gaps.

## What I built

A planner → workers → critic → synthesizer pipeline with explicit limits, over a local corpus of 36 fictional
documents:

1. **Plan, then a human gate.** The question is split into independent subtasks, one per dimension in fixture mode,
   model-proposed and code-normalised in live mode. The reviewer can rename, re-scope, disable or move criteria
   between subtasks and adjust search allowances. Approval is tied to a plan version, so any edit invalidates it.
2. **At most three workers at once.** A coordinator runs subtasks under a semaphore. Each worker gets one tool:
   a search scoped to its vendors and source types, with its own allowance, inside a run-wide budget.
3. **A critic that is code, not a model.** Every claim must cite a passage that worker actually retrieved, quote it
   verbatim, and the quote must state the value. A policy then resolves each cell: in force on the reference date;
   official > analyst > community; newest wins; disagreements listed, never averaged; future-dated changes reported
   as announced.
4. **Bounded revision.** Weak, missing or stale cells get at most two more rounds. These rounds search official
   sources only, with escalating strategies, and stop early when a round adds nothing.
5. **A brief with structure.** The output has a comparison matrix, conflicting and dated evidence, TCO computed
   only from official inputs, and facts, assumptions, gaps and recommendations kept separate. It also includes a
   critic log, a source list, and a Markdown export.

![Research progress: four subtasks, three concurrent, critic-requested revision rounds](screenshots/progress.png)

## Key decisions

* **Put the trust in code.** The decisions about whether evidence is acceptable (citation validity, dates,
  authority, conflict handling) are deterministic and tested. Models are used where judgement helps: decomposition,
  search, reading and prose. Their output always passes the same validators. A narrative that cites a source
  outside the validated evidence is discarded and replaced by the template; the brief records this.
* **Make limits observable, not just configured.** Peak concurrency, tool calls, rounds, tokens and estimated cost
  are tracked per run and shown in the UI and the brief. The ≤3-worker bound is asserted, and a test checks it.
* **A fixture mode that runs real orchestration.** The deterministic workers use the same tools, critic and
  synthesizer as the live ones. So the keyless demo, the CI tests and the evaluation all exercise the real system,
  and the docs say what fixture numbers do not measure.
* **Approval as data, not as a paused process.** A versioned plan resource survives restarts and makes stale
  approvals a 409, which a graph interrupt would not do by itself.

## Evidence

* **Evaluation (fixture mode, generator labels).** On the dev split (8 tasks, 96 cells) the pipeline reached 100%
  accuracy against 58.3% for a single-pass baseline that uses the same extractor. It acknowledged 22 of 27 planted
  conflicts; the baseline acknowledged none. On the holdout split, run once after the design was frozen (4 tasks,
  66 cells): 100% against 66.7%, and 19 of 20 conflicts against 0. Worker and budget limits held on every run. See
  [EVALUATION_REPORT.md](EVALUATION_REPORT.md) for denominators and caveats.
* **Tests.** 90 deterministic tests pass, 1 live test is skipped by design (opt-in). They cover: invented,
  misattributed, paraphrased and unretrieved citations rejected; critic termination; concurrency ≤3 under 6
  subtasks; worker timeouts and provider failures isolated; budget exhaustion giving a `partial` run; stale-plan 409s;
  idempotent run creation; restart → `interrupted` → resume reusing finished workers; live-adapter request shape,
  error mapping, refusals and the turn limit (with a fake client).
* **Runs.** HTTP smoke against the local API and against the Docker Compose stack; a Playwright browser smoke of the
  full UI flow (plan → approve → progress → brief) at desktop width; screenshots at desktop and narrow width.

## What did not work (yet)

* **Low-authority dissent goes unmentioned when official evidence is already current.** This accounts for 5 of 6 dev
  errors and 1 of 2 holdout errors. The budget-saving rule "stop once official and current" is the cause.
* **One announced price rise is missed** (Docklantern, $33 → $35 from 2026-08-01). The holdout H04 TCO is therefore
  understated with no caveat. This is the most decision-relevant miss, and it is documented rather than fixed
  against the holdout.
* **I tuned the stale-evidence window on dev** (270 days, 180 for pricing) after T01 missed two superseded values.
  This is recorded as a dev-split decision.
* **Live mode is unmeasured.** Real model reading quality, latency and cost are unknown until a run is approved.

## What I would do next

1. Run the live evaluation on dev under the cost caps and publish it next to the fixture numbers. Prompts would be
   tuned on dev only.
2. Add a once-per-run "release-notes sweep" and a dissent probe. Measure both on dev, then re-check holdout once.
3. Use a semantic check for live claims. The current check confirms the quote contains the value, not that it is
   the right value for the criterion.
4. Add authentication around plan approval before any shared deployment.
