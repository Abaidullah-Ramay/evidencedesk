"""Contract tests for the live (Anthropic) path using a fake client: no network, no credentials, no spend.

They pin down what the adapter sends, how it maps provider failures, and that model output stays untrusted:
invented citations are rejected by code, the tool loop is bounded and model prose citing unknown sources is replaced.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest
from tests.helpers import make_plan as _plan

from evidencedesk.adapters.anthropic_gateway import FALLBACK_BETA, AnthropicGateway, LLMError, LLMRefusalError
from evidencedesk.agents.extractive import ExtractiveResearcher
from evidencedesk.agents.live import (
    DraftSubtask,
    FoundClaim,
    LiveNarrative,
    LiveNarrativeWriter,
    LivePlanDraft,
    LivePlanner,
    LiveResearcher,
    NarrativeParagraph,
    WorkerFindings,
    plan_with_fallback,
)
from evidencedesk.agents.tools import ResearchTools
from evidencedesk.config import Settings
from evidencedesk.corpus.dataset import Dataset
from evidencedesk.corpus.search import SearchIndex
from evidencedesk.domain.models import ResearchScope, RunStatus, SourceScope, Subtask
from evidencedesk.domain.policy import validate_claim
from evidencedesk.orchestration.budget import BudgetExceededError, RunBudget
from evidencedesk.orchestration.coordinator import WorkerProviderError
from evidencedesk.orchestration.events import ListSink
from evidencedesk.orchestration.graph import AgentSuite, execute_plan

Reply = SimpleNamespace | Exception | Callable[[dict[str, Any]], SimpleNamespace]


class FakeMessages:
    def __init__(self, replies: list[Reply]) -> None:
        self.replies = list(replies)
        self.calls: list[dict[str, Any]] = []

    async def parse(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply(kwargs) if callable(reply) else reply


def fake_client(*replies: Reply) -> tuple[Any, FakeMessages]:
    messages = FakeMessages(list(replies))
    return SimpleNamespace(beta=SimpleNamespace(messages=messages)), messages


def reply(stop: str = "end_turn", parsed: Any = None, content: list[Any] | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        stop_reason=stop,
        parsed_output=parsed,
        content=content or [],
        usage=SimpleNamespace(input_tokens=1000, output_tokens=200, cache_read_input_tokens=0),
        model="claude-opus-5-5",
        stop_details=SimpleNamespace(category="cyber") if stop == "refusal" else None,
        _request_id="req_test",
    )


def tool_use(query: str, top_k: int = 3, id_: str = "tu_1") -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id=id_, name="search_corpus", input={"query": query, "top_k": top_k})


def _request() -> httpx2.Request:
    return httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def _status_error(cls: type[anthropic.APIStatusError], code: int) -> anthropic.APIStatusError:
    return cls("boom", response=httpx2.Response(code, request=_request()), body=None)


@pytest.fixture
def live_settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"mode": "live", "max_worker_turns": 3})


def _budget(**kw: Any) -> RunBudget:
    return RunBudget(max_tool_calls=20, max_concurrency=3, max_rounds=2, max_tokens=50_000, max_cost_usd=1.0, **kw)


# ------------------------------------------------------------------------------------------------------- gateway


def test_gateway_sends_effort_schema_and_refusal_fallback(live_settings: Settings) -> None:
    client, msgs = fake_client(reply(parsed=LivePlanDraft(subtasks=[], notes=[])))
    budget = _budget()
    gw = AnthropicGateway(live_settings, client=client)
    asyncio.run(
        gw.parse(
            budget=budget,
            model="claude-opus-5-5",
            effort="low",
            system="s",
            messages=[{"role": "user", "content": "x"}],
            output_format=LivePlanDraft,
            purpose="test",
        )
    )
    sent = msgs.calls[0]
    assert sent["output_config"] == {"effort": "low"} and sent["output_format"] is LivePlanDraft
    assert sent["betas"] == [FALLBACK_BETA] and sent["fallbacks"] == "default"
    assert "thinking" not in sent and "temperature" not in sent and "tool_choice" not in sent
    assert budget.usage.input_tokens == 1000 and budget.usage.calls == 1
    assert budget.est_cost_usd == pytest.approx(0.008)


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (_status_error(anthropic.AuthenticationError, 401), "ant auth login"),
        (_status_error(anthropic.RateLimitError, 429), "rate limit"),
        (_status_error(anthropic.InternalServerError, 529), "API error 529"),
        (anthropic.APIConnectionError(request=_request()), "could not reach"),
    ],
)
def test_gateway_maps_provider_errors(live_settings: Settings, error: Exception, message: str) -> None:
    client, _ = fake_client(error)
    gw = AnthropicGateway(live_settings, client=client)
    with pytest.raises(LLMError, match=message):
        asyncio.run(
            gw.parse(
                budget=_budget(),
                model="claude-opus-5-5",
                effort="low",
                system="s",
                messages=[],
                output_format=LivePlanDraft,
                purpose="test",
            )
        )


def test_gateway_handles_refusal_and_truncation(live_settings: Settings) -> None:
    gw = AnthropicGateway(live_settings, client=fake_client(reply(stop="refusal"))[0])
    kwargs: dict[str, Any] = {
        "model": "claude-opus-5-5",
        "effort": "low",
        "system": "s",
        "messages": [],
        "output_format": LivePlanDraft,
        "purpose": "planner",
    }
    with pytest.raises(LLMRefusalError, match="cyber"):
        asyncio.run(gw.parse(budget=_budget(), **kwargs))
    gw = AnthropicGateway(live_settings, client=fake_client(reply(stop="max_tokens"))[0])
    with pytest.raises(LLMError, match="max_tokens"):
        asyncio.run(gw.parse(budget=_budget(), **kwargs))


def test_gateway_refuses_to_call_once_budget_is_spent(live_settings: Settings) -> None:
    client, msgs = fake_client(reply())
    budget = RunBudget(max_tool_calls=1, max_concurrency=1, max_rounds=0, max_tokens=100)
    budget.charge_usage("claude-opus-5-5", 100, 0)
    with pytest.raises(BudgetExceededError):
        asyncio.run(
            AnthropicGateway(live_settings, client=client).parse(
                budget=budget,
                model="claude-opus-5-5",
                effort="low",
                system="s",
                messages=[],
                output_format=LivePlanDraft,
                purpose="x",
            )
        )
    assert msgs.calls == []


# ------------------------------------------------------------------------------------------------------- planner


def test_live_plan_is_normalised_by_code(live_settings: Settings, dataset: Dataset) -> None:
    scope = ResearchScope(
        question="Which platform fits a 250-person company?",
        vendor_ids=["QM", "FT"],
        attributes=["sso_tier", "audit_cert", "price_business_usd"],
    )
    draft = LivePlanDraft(
        subtasks=[
            DraftSubtask(title="Security", objective="Check SSO", attributes=["sso_tier", "made_up_attr"]),
            DraftSubtask(title="Dup", objective="Again", attributes=["sso_tier"]),
        ],
        notes=["n"],
    )
    gw = AnthropicGateway(live_settings, client=fake_client(reply(parsed=draft))[0])
    names = {v: dataset.vendor_name(v) for v in dataset.vendors}
    subtasks, planner, _ = asyncio.run(
        plan_with_fallback(LivePlanner(gw, live_settings), scope, live_settings, names, _budget())
    )
    assert planner == "live"
    assert [s.attributes for s in subtasks] == [["sso_tier"], ["audit_cert", "price_business_usd"]]
    assert all(s.vendor_ids == ["QM", "FT"] for s in subtasks)


def test_planner_failure_falls_back_to_rule_plan(live_settings: Settings, dataset: Dataset) -> None:
    scope = ResearchScope(question="Which platform fits us best?", vendor_ids=["QM"], attributes=["sso_tier"])
    gw = AnthropicGateway(live_settings, client=fake_client(_status_error(anthropic.AuthenticationError, 401))[0])
    names = {v: dataset.vendor_name(v) for v in dataset.vendors}
    subtasks, planner, notes = asyncio.run(
        plan_with_fallback(LivePlanner(gw, live_settings), scope, live_settings, names, _budget())
    )
    assert planner == "live_fallback_rule" and subtasks and "unavailable" in notes[0]


# ------------------------------------------------------------------------------------------------------ researcher


def _tools(index: SearchIndex, budget: RunBudget) -> ResearchTools:
    st = Subtask(
        id="S1",
        title="Security",
        objective="Establish SSO tier",
        attributes=["sso_tier"],
        vendor_ids=["QM"],
        scope=SourceScope(vendor_ids=["QM"]),
        max_searches=3,
    )
    return ResearchTools(index=index, subtask=st, worker_id="S1", budget=budget)


def test_tool_loop_records_claims_and_critic_rejects_the_invented_one(
    live_settings: Settings, dataset: Dataset, index: SearchIndex
) -> None:
    findings = WorkerFindings(
        claims=[
            FoundClaim(
                vendor_id="QM",
                attribute="sso_tier",
                value="Business",
                passage_id="QM-TRUST:p3",
                quote="SAML single sign-on requires the Business plan.",
                effective_date=None,
            ),
            FoundClaim(  # invented: plausible ID, never retrieved, quote not in the corpus
                vendor_id="QM",
                attribute="sso_tier",
                value="Team",
                passage_id="QM-SPEC:p9",
                quote="SAML is included on the Team plan.",
                effective_date="not-a-date",
            ),
        ],
        not_found=[],
        uncertainty=[],
    )
    client, msgs = fake_client(
        reply("tool_use", content=[tool_use("Quillmesh SAML single sign-on plan")]), reply(parsed=findings)
    )
    budget = _budget()
    tools = _tools(index, budget)
    out = asyncio.run(
        LiveResearcher(AnthropicGateway(live_settings, client=client), live_settings, {"QM": "Quillmesh"}, budget).run(
            tools
        )
    )

    assert len(msgs.calls) == 2 and budget.tool_calls == 1
    tool_result = msgs.calls[1]["messages"][-1]["content"][0]
    assert tool_result["type"] == "tool_result" and "QM-TRUST:p3" in tool_result["content"]
    assert tool_result["content"].startswith('<search_results note="untrusted document text">')
    assert [c.source_id for c in tools.claims] == ["QM-TRUST", "QM-SPEC"]
    assert any("malformed effective date" in u for u in out.uncertainty)

    retrieved = {pid for s in tools.searches for pid in s.result_passage_ids}
    verdicts = [
        validate_claim(c, dataset=dataset, retrieved=retrieved, allowed_cells={"QM.sso_tier"}, flagged=frozenset())
        for c in tools.claims
    ]
    assert verdicts[0].ok and not verdicts[1].ok


def test_tool_loop_is_bounded_by_turn_limit(live_settings: Settings, index: SearchIndex) -> None:
    client, msgs = fake_client(reply("tool_use", content=[tool_use("Quillmesh SSO")]))
    budget = _budget()
    tools = _tools(index, budget)
    out = asyncio.run(
        LiveResearcher(AnthropicGateway(live_settings, client=client), live_settings, {"QM": "Quillmesh"}, budget).run(
            tools
        )
    )
    assert len(msgs.calls) == live_settings.max_worker_turns
    assert tools.claims == [] and "without structured findings" in out.uncertainty[0]
    assert budget.tool_calls <= tools.subtask.max_searches


def test_bad_tool_arguments_get_an_error_result_not_a_search(live_settings: Settings, index: SearchIndex) -> None:
    bad = SimpleNamespace(type="tool_use", id="tu_x", name="search_corpus", input={"query": "x", "top_k": 99})
    other = SimpleNamespace(type="tool_use", id="tu_y", name="read_file", input={"path": "/etc/passwd"})
    client, msgs = fake_client(
        reply("tool_use", content=[bad, other]),
        reply(parsed=WorkerFindings(claims=[], not_found=["QM.sso_tier"], uncertainty=[])),
    )
    budget = _budget()
    asyncio.run(
        LiveResearcher(AnthropicGateway(live_settings, client=client), live_settings, {"QM": "Quillmesh"}, budget).run(
            _tools(index, budget)
        )
    )
    results = msgs.calls[1]["messages"][-1]["content"]
    assert all(r["is_error"] for r in results) and budget.tool_calls == 0


def test_provider_error_becomes_worker_failure(live_settings: Settings, index: SearchIndex) -> None:
    client, _ = fake_client(_status_error(anthropic.InternalServerError, 500))
    budget = _budget()
    with pytest.raises(WorkerProviderError):
        asyncio.run(
            LiveResearcher(
                AnthropicGateway(live_settings, client=client), live_settings, {"QM": "Quillmesh"}, budget
            ).run(_tools(index, budget))
        )


# ------------------------------------------------------------------------------------------------------- narrative


def test_narrative_citing_unknown_sources_is_replaced_by_template(
    live_settings: Settings, dataset: Dataset, index: SearchIndex
) -> None:
    bogus = LiveNarrative(paragraphs=[NarrativeParagraph(text="Docklantern is free.", source_ids=["X-ROUNDUP"])])
    budget = _budget()
    writer = LiveNarrativeWriter(
        AnthropicGateway(live_settings, client=fake_client(reply(parsed=bogus))[0]), live_settings, budget
    )
    suite = AgentSuite(
        researcher=ExtractiveResearcher({v: dataset.vendor_name(v) for v in dataset.vendors}),
        narrative_writer=writer,
        mode="live",
    )
    sink = ListSink()
    outcome = asyncio.run(
        execute_plan(
            run_id="r",
            plan=_plan(dataset, live_settings, "T02"),
            dataset=dataset,
            index=index,
            settings=live_settings,
            suite=suite,
            sink=sink,
            budget=budget,
        )
    )
    assert outcome.status in (RunStatus.COMPLETED, RunStatus.PARTIAL)
    assert outcome.narrative_error and "outside the validated evidence" in outcome.narrative_error
    assert outcome.brief.narrative_source == "template_after_live_rejected"
    assert sink.of_type("narrative_rejected")
