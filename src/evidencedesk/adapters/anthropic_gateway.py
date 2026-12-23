"""Thin, guarded gateway to the Anthropic Messages API (live mode only).

Responsibilities kept here so agents stay simple:
* budget checks *before* a call and usage/cost accounting *after* it;
* request timeout and the SDK's bounded retries (``max_retries=2``; it retries only transient failures);
* structured output via ``beta.messages.parse(output_format=<Pydantic model>)``;
* server-side refusal fallback (``fallbacks="default"``) on models that support it;
* mapping SDK exceptions to a small set of explicit errors with actionable messages (never echoing secrets).

The client is injectable so contract tests can exercise this code against a fake at the SDK boundary.
"""

from __future__ import annotations

import logging
from typing import Any

import anthropic
from pydantic import BaseModel

from evidencedesk.config import Settings
from evidencedesk.orchestration.budget import RunBudget

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that accept the server-side `fallbacks` parameter (per the Claude API reference used for this build).
FALLBACK_MODELS = frozenset(
    {"claude-opus-5-5", "claude-sonnet-5-5", "claude-opus-5", "claude-fable-5-1", "claude-fable-5-2"}
)


class LLMError(RuntimeError):
    """A live model call failed in a way the caller should surface (not retry)."""


class LLMRefusalError(LLMError):
    """The model (and its fallback chain) declined the request."""


class AnthropicGateway:
    def __init__(self, settings: Settings, client: Any | None = None) -> None:
        self._settings = settings
        self._client = client or anthropic.AsyncAnthropic(timeout=settings.request_timeout_s, max_retries=2)

    async def parse(
        self,
        *,
        budget: RunBudget,
        model: str,
        effort: str,
        system: str,
        messages: list[dict[str, Any]],
        output_format: type[BaseModel],
        tools: list[dict[str, Any]] | None = None,
        purpose: str,
    ) -> Any:
        """One guarded Messages call. Returns the SDK's parsed message (``parsed_output`` is set on ``end_turn``)."""
        budget.check_can_call_model()
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": self._settings.max_output_tokens,
            "system": system,
            "messages": messages,
            "output_format": output_format,
            "output_config": {"effort": effort},
        }
        if tools:
            kwargs["tools"] = tools
        if self._settings.refusal_fallback and model in FALLBACK_MODELS:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        try:
            resp = await self._client.beta.messages.parse(**kwargs)
        except anthropic.AuthenticationError as exc:
            raise LLMError("Anthropic authentication failed — set ANTHROPIC_API_KEY or run `ant auth login`") from exc
        except anthropic.PermissionDeniedError as exc:
            raise LLMError("Anthropic credential lacks permission for this model or feature") from exc
        except anthropic.NotFoundError as exc:
            raise LLMError(f"model {model!r} not found or not available to this account") from exc
        except anthropic.RateLimitError as exc:
            raise LLMError("Anthropic rate limit persisted after retries; try again later") from exc
        except anthropic.BadRequestError as exc:
            raise LLMError(f"Anthropic rejected the request: {exc.message}") from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(f"Anthropic API error {exc.status_code} after retries") from exc
        except anthropic.APIConnectionError as exc:  # includes APITimeoutError
            raise LLMError(f"could not reach the Anthropic API ({type(exc).__name__})") from exc

        usage = getattr(resp, "usage", None)
        in_tok = int(getattr(usage, "input_tokens", 0) or 0) + int(getattr(usage, "cache_read_input_tokens", 0) or 0)
        out_tok = int(getattr(usage, "output_tokens", 0) or 0)
        budget.charge_usage(getattr(resp, "model", model) or model, in_tok, out_tok)
        log.info(
            "llm_call purpose=%s model=%s stop=%s in=%d out=%d request_id=%s",
            purpose,
            getattr(resp, "model", model),
            resp.stop_reason,
            in_tok,
            out_tok,
            getattr(resp, "_request_id", None),
        )

        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            category = getattr(details, "category", None) if details else None
            raise LLMRefusalError(f"model declined the {purpose} request (category: {category or 'unspecified'})")
        if resp.stop_reason == "max_tokens":
            raise LLMError(f"{purpose} response hit max_tokens ({self._settings.max_output_tokens}); not used")
        return resp
