# Product brief — EvidenceDesk — Deep Research Briefing Agent

## Why
A complex research request has many subquestions and conflicting evidence. A shallow chatbot response can skip critical comparisons or invent citations.

## Who
Product researcher or engineering manager.

## Outcome
Produce a source-grounded vendor or market research brief using planning, delegated research, independent evidence review and synthesis, with explicitly limited sources and budgets.

## Required v1 capabilities
- User selects a seeded research question and comparison criteria or enters a scoped question over corpus.
- Planner produces research plan and decomposes into independent subtasks with clear expected outputs; human can approve/edit plan before optional live research.
- Coordinator runs at most 3 concurrent read-only research workers over local evidence corpus; each returns structured findings, source IDs and uncertainty.
- Critic checks missing dimensions, conflicting claims, dates and citation validity; bounded revision of missing evidence.
- Synthesize comparison table, narrative brief, limitations, source list and exportable Markdown; visualize task progress and budgets.

## Non-goals
No unbounded web browsing, unrestricted agent filesystem, unauthorized scraping, real competitor claims based on synthetic data, paid search or purchasing. Optional live research is a later opt-in adapter.

## Experience
Design around the intended work surface, not a generic blank chat screen. Start the user on a useful fictional scenario or sample dataset; show data provenance, progress, outcomes and errors. Provide keyboard-accessible controls and sensible loading/empty/error states. Public-facing demo must make the synthetic/fixture mode visible. Use domain-appropriate layout, a clean visual hierarchy and a clear action/result relationship.

## Main demonstration
Research a fictional vendor selection with three worker streams, conflicting pricing dates, critic requesting better evidence, and an exported annotated decision brief.
