"""Per-run execution budget shared by the coordinator and all workers of one run.

Concurrency note: workers are asyncio tasks on one event loop, and every check-and-increment below happens without
an ``await`` in between, so the counters cannot race. If workers ever moved to threads this would need a lock.
"""

from __future__ import annotations

from evidencedesk.config import MODEL_PRICES_PER_MTOK
from evidencedesk.domain.models import BudgetSnapshot, TokenUsage


class BudgetExceededError(RuntimeError):
    """Raised when a tool call, token or cost ceiling would be crossed. Never retried."""


class RunBudget:
    def __init__(
        self,
        *,
        max_tool_calls: int,
        max_concurrency: int,
        max_rounds: int,
        max_tokens: int | None = None,
        max_cost_usd: float | None = None,
    ) -> None:
        self.max_tool_calls = max_tool_calls
        self.max_concurrency = max_concurrency
        self.max_rounds = max_rounds
        self.max_tokens = max_tokens
        self.max_cost_usd = max_cost_usd
        self.tool_calls = 0
        self.active_workers = 0
        self.peak_concurrency = 0
        self.rounds_used = 0
        self.usage = TokenUsage()
        self._cost: float | None = 0.0 if max_cost_usd is not None else None
        self.exhausted_reason: str | None = None

    # --------------------------------------------------------------------------------------------- tool calls
    def charge_tool_call(self) -> None:
        if self.tool_calls >= self.max_tool_calls:
            self.exhausted_reason = f"tool-call budget of {self.max_tool_calls} reached"
            raise BudgetExceededError(self.exhausted_reason)
        self.tool_calls += 1

    # --------------------------------------------------------------------------------------------- workers
    def worker_started(self) -> None:
        self.active_workers += 1
        self.peak_concurrency = max(self.peak_concurrency, self.active_workers)
        # Invariant from the brief; the coordinator's semaphore should make this unreachable.
        assert self.active_workers <= self.max_concurrency, "concurrency bound violated"

    def worker_finished(self) -> None:
        self.active_workers -= 1

    # --------------------------------------------------------------------------------------------- model usage
    def check_can_call_model(self) -> None:
        """Refuse to start another model call once a ceiling has been reached."""
        if self.max_tokens is not None and self.usage.input_tokens + self.usage.output_tokens >= self.max_tokens:
            self.exhausted_reason = f"token budget of {self.max_tokens:,} reached"
            raise BudgetExceededError(self.exhausted_reason)
        if self.max_cost_usd is not None and self._cost is not None and self._cost >= self.max_cost_usd:
            self.exhausted_reason = f"estimated cost cap of ${self.max_cost_usd:.2f} reached"
            raise BudgetExceededError(self.exhausted_reason)

    def charge_usage(self, model: str, input_tokens: int, output_tokens: int) -> None:
        """Record usage after a call. Over-shoot by at most one call is accepted; the next call is refused."""
        self.usage = self.usage.add(TokenUsage(input_tokens=input_tokens, output_tokens=output_tokens, calls=1))
        prices = MODEL_PRICES_PER_MTOK.get(model)
        if self._cost is not None:
            if prices is None:
                self._cost = None  # unknown model: cost is unavailable, not zero
            else:
                self._cost += input_tokens / 1e6 * prices[0] + output_tokens / 1e6 * prices[1]

    @property
    def est_cost_usd(self) -> float | None:
        if self.usage.calls == 0:
            return None
        return None if self._cost is None else round(self._cost, 4)

    def snapshot(self) -> BudgetSnapshot:
        return BudgetSnapshot(
            tool_calls_used=self.tool_calls,
            tool_calls_max=self.max_tool_calls,
            peak_concurrency=self.peak_concurrency,
            max_concurrency=self.max_concurrency,
            rounds_used=self.rounds_used,
            max_rounds=self.max_rounds,
            usage=self.usage,
            tokens_max=self.max_tokens,
            est_cost_usd=self.est_cost_usd,
            cost_max_usd=self.max_cost_usd,
        )
