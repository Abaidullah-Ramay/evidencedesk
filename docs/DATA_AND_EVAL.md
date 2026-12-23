# Data and evaluation — EvidenceDesk — Deep Research Briefing Agent

## Data source and synthetic scenario
Create 36 fictional product/vendor documents (feature specs, pricing sheets dated over time, analyst notes, support SLAs, release notes and conflicting sources). Mark all names and figures as synthetic. Seed 12 research tasks (8 dev, 4 holdout) with expected dimensions, source/group IDs, conflicting claims and evidence requirements. Example: select a fictional document platform using security, limits, support, and TCO criteria, without implying real vendor advice.

Add a seed script or small auditable generated assets to the repository. Use fixed random seed and fixed scenario reference date/time; preserve schema/format, stable IDs, label provenance and version/hash. Never depend on another project, private data, employer data, or downloaded customer data. Document the generating assumptions and known synthetic bias. Keep dev/holdout isolated; do not tune prompts against holdout. Make setup work with no API keys. If generated data are ignored, regenerate them on clean start.

## Evaluation protocol and proposed targets
Measure coverage of required criteria, citation-supported claim fraction, conflict acknowledgment, task completion and max concurrent workers. Compare a single-pass baseline on same tasks. Target >=0.85 evidence-supported claim fraction and 100% worker/budget limits; report rubric and manual review on small holdout.

Targets above are acceptance goals for measured runs, not achieved results. Report actual results (including underperformance). Use deterministic labels and scorers where possible, separate optional real-model execution from fixture CI; clearly label every mode. Preserve test failures for analysis and support reproducible evaluation via documented command. For each run include timestamp, dataset/version/split, sample count, implementation config, model/provider, latency, usage/cost if known, and error breakdown. Record unknown metrics as unavailable rather than zero. Do not publish or infer business-impact metrics from synthetic data.

## Required evaluation report artifacts (generate during build)
- Machine-readable metrics + per-example result artifacts (redacted; small representative outputs may be committed, large runtime output ignored).
- A readable table with denominators and actual results, comparison to the specified baseline where relevant, at least 2 failure/edge cases with discussion (or state none were observed).
- Evaluation command(s) and seed command(s) verified from project root; configuration and current dataset hash/version.
- A note explaining whether results come from live providers, local actual model inference or fixture execution and what remains unvalidated.
