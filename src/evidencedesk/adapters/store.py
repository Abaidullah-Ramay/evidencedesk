"""SQLite persistence for plans, runs, run events and per-worker results.

One connection guarded by a lock: all writers are short statements from the API process, so this is simpler and
safer than a pool. WAL mode lets the UI-facing reads proceed while a run writes events. Identifiers are generated
server-side (UUID4 hex) and only ever bound as parameters — never interpolated into SQL or file paths.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from evidencedesk.domain.models import Brief, BudgetSnapshot, Plan, RunEvent, RunStatus, WorkerResult

_SCHEMA = """
CREATE TABLE IF NOT EXISTS plans (
    id TEXT PRIMARY KEY, version INTEGER NOT NULL, body TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, plan_version INTEGER NOT NULL, mode TEXT NOT NULL,
    status TEXT NOT NULL, idempotency_key TEXT, error TEXT, budget TEXT, brief TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    UNIQUE (plan_id, idempotency_key)
);
CREATE TABLE IF NOT EXISTS events (
    run_id TEXT NOT NULL, seq INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY (run_id, seq)
);
CREATE TABLE IF NOT EXISTS worker_results (
    run_id TEXT NOT NULL, round INTEGER NOT NULL, subtask_id TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY (run_id, round, subtask_id)
);
"""


class RunRecord(BaseModel):
    id: str
    plan_id: str
    plan_version: int
    mode: str
    status: RunStatus
    idempotency_key: str | None = None
    error: str | None = None
    budget: BudgetSnapshot | None = None
    brief: Brief | None = None
    created_at: datetime
    updated_at: datetime


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        # Autocommit connection: WAL must be set outside a transaction; executescript manages its own.
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(_SCHEMA)

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Cursor]:
        with self._lock:
            cur = self._conn.cursor()
            try:
                cur.execute("BEGIN")
                yield cur
                cur.execute("COMMIT")
            except BaseException:
                cur.execute("ROLLBACK")
                raise
            finally:
                cur.close()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def ping(self) -> bool:
        with self._tx() as cur:
            cur.execute("SELECT 1")
            return cur.fetchone() is not None

    # ------------------------------------------------------------------------------------------------- plans
    def save_plan(self, plan: Plan) -> None:
        with self._tx() as cur:
            cur.execute(
                "INSERT INTO plans (id, version, body, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET version=excluded.version, body=excluded.body, "
                "updated_at=excluded.updated_at",
                (plan.id, plan.version, plan.model_dump_json(), _now()),
            )

    def get_plan(self, plan_id: str) -> Plan | None:
        with self._tx() as cur:
            row = cur.execute("SELECT body FROM plans WHERE id = ?", (plan_id,)).fetchone()
        return Plan.model_validate_json(row["body"]) if row else None

    # -------------------------------------------------------------------------------------------------- runs
    def create_run(self, record: RunRecord) -> tuple[RunRecord, bool]:
        """Insert a run; with an idempotency key, return the existing run for (plan, key) instead. -> (run, created)"""
        existing_id: str | None = None
        created = False
        with self._tx() as cur:
            if record.idempotency_key:
                row = cur.execute(
                    "SELECT id FROM runs WHERE plan_id = ? AND idempotency_key = ?",
                    (record.plan_id, record.idempotency_key),
                ).fetchone()
                existing_id = row["id"] if row else None
            if existing_id is None:
                cur.execute(
                    "INSERT INTO runs (id, plan_id, plan_version, mode, status, idempotency_key, created_at, "
                    "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        record.id,
                        record.plan_id,
                        record.plan_version,
                        record.mode,
                        record.status.value,
                        record.idempotency_key,
                        record.created_at.isoformat(),
                        record.updated_at.isoformat(),
                    ),
                )
                existing_id, created = record.id, True
        run = self.get_run(existing_id)
        assert run is not None
        return run, created

    def find_run(self, plan_id: str, idempotency_key: str) -> RunRecord | None:
        with self._tx() as cur:
            row = cur.execute(
                "SELECT * FROM runs WHERE plan_id = ? AND idempotency_key = ?", (plan_id, idempotency_key)
            ).fetchone()
        return self._row_to_run(row) if row else None

    def update_run(
        self,
        run_id: str,
        *,
        status: RunStatus | None = None,
        error: str | None = None,
        budget: BudgetSnapshot | None = None,
        brief: Brief | None = None,
    ) -> None:
        sets, args = ["updated_at = ?"], [_now()]
        if status is not None:
            sets.append("status = ?")
            args.append(status.value)
        if error is not None:
            sets.append("error = ?")
            args.append(error)
        if budget is not None:
            sets.append("budget = ?")
            args.append(budget.model_dump_json())
        if brief is not None:
            sets.append("brief = ?")
            args.append(brief.model_dump_json())
        with self._tx() as cur:
            # Column names come from the fixed list above, never from input.
            cur.execute(f"UPDATE runs SET {', '.join(sets)} WHERE id = ?", (*args, run_id))  # noqa: S608

    def _row_to_run(self, row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            id=row["id"],
            plan_id=row["plan_id"],
            plan_version=row["plan_version"],
            mode=row["mode"],
            status=RunStatus(row["status"]),
            idempotency_key=row["idempotency_key"],
            error=row["error"],
            budget=BudgetSnapshot.model_validate_json(row["budget"]) if row["budget"] else None,
            brief=Brief.model_validate_json(row["brief"]) if row["brief"] else None,
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def get_run(self, run_id: str) -> RunRecord | None:
        with self._tx() as cur:
            row = cur.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return self._row_to_run(row) if row else None

    def list_runs(self, limit: int = 20) -> list[RunRecord]:
        with self._tx() as cur:
            rows = cur.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [self._row_to_run(r) for r in rows]

    def mark_interrupted(self) -> list[str]:
        """On startup, runs left ``running``/``queued`` by a dead process become ``interrupted`` (resumable)."""
        with self._tx() as cur:
            rows = cur.execute("SELECT id FROM runs WHERE status IN ('running', 'queued')").fetchall()
            ids = [r["id"] for r in rows]
            for rid in ids:
                cur.execute("UPDATE runs SET status = 'interrupted', updated_at = ? WHERE id = ?", (_now(), rid))
        return ids

    # ------------------------------------------------------------------------------------------------ events
    def add_event(self, run_id: str, event: dict[str, Any]) -> RunEvent:
        with self._tx() as cur:
            row = cur.execute("SELECT COALESCE(MAX(seq), 0) AS s FROM events WHERE run_id = ?", (run_id,)).fetchone()
            ev = RunEvent(seq=row["s"] + 1, **event)
            cur.execute(
                "INSERT INTO events (run_id, seq, body) VALUES (?, ?, ?)", (run_id, ev.seq, ev.model_dump_json())
            )
        return ev

    def events(self, run_id: str, after: int = 0, limit: int = 500) -> list[RunEvent]:
        with self._tx() as cur:
            rows = cur.execute(
                "SELECT body FROM events WHERE run_id = ? AND seq > ? ORDER BY seq LIMIT ?", (run_id, after, limit)
            ).fetchall()
        return [RunEvent.model_validate_json(r["body"]) for r in rows]

    # ---------------------------------------------------------------------------------------- worker results
    def save_worker_result(self, run_id: str, result: WorkerResult) -> None:
        with self._tx() as cur:
            cur.execute(
                "INSERT OR REPLACE INTO worker_results (run_id, round, subtask_id, body) VALUES (?, ?, ?, ?)",
                (run_id, result.round, result.subtask_id, result.model_dump_json()),
            )

    def get_worker_result(self, run_id: str, round_: int, subtask_id: str) -> WorkerResult | None:
        with self._tx() as cur:
            row = cur.execute(
                "SELECT body FROM worker_results WHERE run_id = ? AND round = ? AND subtask_id = ?",
                (run_id, round_, subtask_id),
            ).fetchone()
        return WorkerResult.model_validate_json(row["body"]) if row else None
