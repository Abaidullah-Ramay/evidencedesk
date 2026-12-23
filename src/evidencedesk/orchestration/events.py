"""Structured run events (the progress feed shown in the UI and stored per run).

Events carry externally meaningful facts — what was searched, what was found, what the critic decided — never hidden
model reasoning.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Protocol

from evidencedesk.domain.models import RunEvent


class EventSink(Protocol):
    def emit(
        self, type_: str, message: str, *, subtask_id: str | None = None, round_: int | None = None, **data: Any
    ) -> None: ...


class ListSink:
    """In-memory sink used by evaluation and tests."""

    def __init__(self) -> None:
        self.events: list[RunEvent] = []

    def emit(
        self, type_: str, message: str, *, subtask_id: str | None = None, round_: int | None = None, **data: Any
    ) -> None:
        self.events.append(
            RunEvent(
                seq=len(self.events) + 1,
                ts=datetime.now(UTC),
                type=type_,
                message=message,
                subtask_id=subtask_id,
                round=round_,
                data=data,
            )
        )

    def of_type(self, type_: str) -> list[RunEvent]:
        return [e for e in self.events if e.type == type_]
