"""Opt-in live test against the real Anthropic API. Costs money; never runs in CI or by default.

Run with:  EVIDENCEDESK_RUN_LIVE_TESTS=1 uv run pytest -m live
Needs credentials (`ant auth login` or ANTHROPIC_API_KEY). One small task, hard caps on tokens and cost.
"""

from __future__ import annotations

import asyncio
import os

import pytest
from tests.helpers import make_plan as _plan

from evidencedesk.adapters.anthropic_gateway import AnthropicGateway
from evidencedesk.agents.live import LiveNarrativeWriter, LiveResearcher
from evidencedesk.config import Settings, live_credentials_present
from evidencedesk.corpus.dataset import Dataset
from evidencedesk.corpus.search import SearchIndex
from evidencedesk.domain.models import RunStatus
from evidencedesk.orchestration.events import ListSink
from evidencedesk.orchestration.graph import AgentSuite, budget_for, execute_plan

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("EVIDENCEDESK_RUN_LIVE_TESTS") != "1",
        reason="live API test is opt-in: set EVIDENCEDESK_RUN_LIVE_TESTS=1 (incurs Anthropic charges)",
    ),
    pytest.mark.skipif(
        not live_credentials_present(), reason="no Anthropic credentials (ant auth login or ANTHROPIC_API_KEY)"
    ),
]


def test_live_run_small_task(dataset: Dataset, index: SearchIndex, settings: Settings) -> None:
    live = settings.model_copy(
        update={"mode": "live", "max_tokens_per_run": 150_000, "max_cost_usd_per_run": 1.0, "max_revision_rounds": 1}
    )
    budget = budget_for(live, "live")
    gw = AnthropicGateway(live)
    names = {v: dataset.vendor_name(v) for v in dataset.vendors}
    suite = AgentSuite(
        researcher=LiveResearcher(gw, live, names, budget),
        narrative_writer=LiveNarrativeWriter(gw, live, budget),
        mode="live",
    )
    outcome = asyncio.run(
        execute_plan(
            run_id="live",
            plan=_plan(dataset, live, "T03"),
            dataset=dataset,
            index=index,
            settings=live,
            suite=suite,
            sink=ListSink(),
            budget=budget,
        )
    )
    snap = outcome.brief.budget
    tokens = f"{snap.usage.input_tokens}+{snap.usage.output_tokens}"
    print(f"live: status={outcome.status} calls={snap.usage.calls} tokens={tokens} cost≈{snap.est_cost_usd}")
    assert outcome.status in (RunStatus.COMPLETED, RunStatus.PARTIAL)
    assert snap.usage.calls > 0 and (snap.est_cost_usd or 0) <= 1.0 + 0.5  # cap may overshoot by one call
    assert snap.peak_concurrency <= 3
