"""Runtime configuration.

All settings come from environment variables prefixed ``EVIDENCEDESK_`` (or a local ``.env``). Hard safety ceilings
(e.g. never more than three concurrent workers, never more than two revision rounds) are enforced here by validators
so that a misconfigured environment cannot widen them.
"""

from __future__ import annotations

import os
from datetime import date
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Absolute ceilings from the product brief. Settings may lower these, never raise them.
HARD_MAX_CONCURRENT_WORKERS = 3
HARD_MAX_REVISION_ROUNDS = 2

# The fictional scenario is evaluated "as of" this date so that stale/future-dated sources are reproducible.
SCENARIO_REFERENCE_DATE = date(2026, 6, 30)


class ExecutionMode(StrEnum):
    """``fixture`` is deterministic and keyless; ``live`` calls the Anthropic API and is opt-in."""

    FIXTURE = "fixture"
    LIVE = "live"


# Estimated list prices (USD per million tokens) used only for the per-run cost guardrail; unknown models disable
# the cost estimate rather than guessing. Source: Anthropic model table as cached by the build tooling (2026-11).
MODEL_PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}


class Settings(BaseSettings):
    """Application settings; see ``.env.example`` for documentation of each variable."""

    model_config = SettingsConfigDict(env_prefix="EVIDENCEDESK_", env_file=".env", extra="ignore")

    mode: ExecutionMode = ExecutionMode.FIXTURE

    api_host: str = "127.0.0.1"
    api_port: int = 8106
    ui_host: str = "127.0.0.1"
    ui_port: int = 8506
    api_base_url: str = "http://127.0.0.1:8106"

    data_dir: Path = PROJECT_ROOT / "data"
    runtime_dir: Path = PROJECT_ROOT / ".runtime"

    # Orchestration limits.
    max_concurrent_workers: int = Field(default=3, ge=1)
    max_revision_rounds: int = Field(default=2, ge=0)
    max_tool_calls_per_run: int = Field(default=90, ge=1, le=500)
    max_searches_per_subtask: int = Field(default=24, ge=1, le=60)
    worker_timeout_s: float = Field(default=90.0, gt=0, le=600)
    run_timeout_s: float = Field(default=600.0, gt=0, le=3600)
    max_active_runs: int = Field(default=2, ge=1, le=8)
    max_subtasks: int = Field(default=6, ge=1, le=8)

    # Simulated per-search latency in fixture mode so progress is observable in the UI; evaluation sets it to 0.
    fixture_latency_ms: int = Field(default=120, ge=0, le=2000)

    # Live (Anthropic) adapter.
    model: str = "claude-opus-5-5"
    worker_model: str = "claude-opus-5-5"
    planner_effort: str = "medium"
    worker_effort: str = "low"
    max_output_tokens: int = Field(default=8000, ge=256, le=32000)
    max_worker_turns: int = Field(default=6, ge=1, le=12)
    max_tokens_per_run: int = Field(default=400_000, ge=1000)
    max_cost_usd_per_run: float = Field(default=3.0, gt=0, le=50)
    request_timeout_s: float = Field(default=120.0, gt=0, le=600)
    refusal_fallback: bool = True

    @field_validator("max_concurrent_workers")
    @classmethod
    def _cap_workers(cls, v: int) -> int:
        return min(v, HARD_MAX_CONCURRENT_WORKERS)

    @field_validator("max_revision_rounds")
    @classmethod
    def _cap_rounds(cls, v: int) -> int:
        return min(v, HARD_MAX_REVISION_ROUNDS)

    @field_validator("planner_effort", "worker_effort")
    @classmethod
    def _effort(cls, v: str) -> str:
        allowed = {"low", "medium", "high", "xhigh", "max"}
        if v not in allowed:
            raise ValueError(f"effort must be one of {sorted(allowed)}")
        return v

    @property
    def manifest_path(self) -> Path:
        return self.data_dir / "manifest.json"

    @property
    def db_path(self) -> Path:
        return self.runtime_dir / "evidencedesk.sqlite3"


def live_credentials_present() -> bool:
    """True if the Anthropic SDK can find a credential without us reading it.

    We only check presence (env var or the ``ant auth login`` profile directory); the secret itself is never read,
    logged or returned.
    """
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    return (Path.home() / ".config" / "anthropic").is_dir()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
