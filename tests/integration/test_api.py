"""HTTP API integration tests: real FastAPI app, real SQLite store, real fixture-mode agents (no network)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.conftest import make_settings

from evidencedesk.api.app import create_app
from evidencedesk.config import Settings

TERMINAL = {"completed", "partial", "failed", "cancelled", "interrupted"}


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as c:
        yield c


def _approved_plan(c: TestClient, task_id: str = "T01") -> dict[str, Any]:
    plan = c.post("/plans", json={"task_id": task_id}).json()
    approved = c.post(f"/plans/{plan['id']}/approve", json={"version": plan["version"]})
    assert approved.status_code == 200, approved.text
    return approved.json()


def _wait(c: TestClient, run_id: str, timeout: float = 30.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = c.get(f"/research-runs/{run_id}").json()
        if run["status"] in TERMINAL:
            return run
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} did not finish")


def test_health_readiness_and_config(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    ready = client.get("/readyz")
    assert ready.status_code == 200 and ready.json()["ready"] is True
    cfg = client.get("/config").json()
    assert cfg["mode"] == "fixture" and cfg["limits"]["max_concurrent_workers"] <= 3


def test_tasks_do_not_leak_evaluation_labels(client: TestClient) -> None:
    tasks = client.get("/tasks").json()
    assert {t["id"] for t in tasks} >= {"T01", "H01"}
    assert all("expected" not in t for t in tasks)


def test_full_flow_plan_approve_run_report(client: TestClient) -> None:
    plan = client.post("/plans", json={"task_id": "T01"}).json()
    assert plan["status"] == "draft" and plan["planner"] == "rule"

    # Starting before approval is refused.
    early = client.post("/research-runs", json={"plan_id": plan["id"]})
    assert early.status_code == 409 and early.json()["error"]["code"] == "plan_not_approved"

    plan = client.post(f"/plans/{plan['id']}/approve", json={"version": 1}).json()
    started = client.post("/research-runs", json={"plan_id": plan["id"]}, headers={"Idempotency-Key": "demo-1"})
    assert started.status_code == 202
    run = _wait(client, started.json()["id"])
    assert run["status"] == "completed" and run["has_report"]
    assert run["budget"]["peak_concurrency"] <= 3

    brief = client.get(f"/research-runs/{run['id']}/report").json()
    assert len(brief["cells"]) == 48 and brief["recommendations"]
    md = client.get(f"/research-runs/{run['id']}/report.md")
    assert md.status_code == 200 and "fictional" in md.text.lower()

    events = client.get(f"/research-runs/{run['id']}/events").json()
    seqs = [e["seq"] for e in events]
    assert seqs == sorted(seqs) and events[-1]["type"] == "run_completed"
    later = client.get(f"/research-runs/{run['id']}/events", params={"after": seqs[-3]}).json()
    assert [e["seq"] for e in later] == seqs[-2:]


def test_idempotent_run_creation(client: TestClient) -> None:
    plan = _approved_plan(client)
    a = client.post("/research-runs", json={"plan_id": plan["id"]}, headers={"Idempotency-Key": "same"}).json()
    b = client.post("/research-runs", json={"plan_id": plan["id"]}, headers={"Idempotency-Key": "same"}).json()
    assert a["id"] == b["id"]
    _wait(client, a["id"])
    assert len(client.get("/research-runs").json()) == 1


def test_editing_invalidates_approval_and_stale_versions_conflict(client: TestClient) -> None:
    plan = _approved_plan(client)
    first = plan["subtasks"][0]
    edit = {"version": 1, "subtasks": [{"id": first["id"], "title": "Security review (edited)"}]}
    updated = client.put(f"/plans/{plan['id']}", json=edit)
    assert updated.status_code == 200
    body = updated.json()
    assert body["version"] == 2 and body["status"] == "draft" and body["approved_version"] is None

    stale = client.put(f"/plans/{plan['id']}", json=edit)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_plan"
    stale_approve = client.post(f"/plans/{plan['id']}/approve", json={"version": 1})
    assert stale_approve.status_code == 409
    assert client.post("/research-runs", json={"plan_id": plan["id"]}).status_code == 409


def test_plan_edit_cannot_escape_scope(client: TestClient) -> None:
    plan = client.post(
        "/plans",
        json={
            "scope": {
                "question": "Which of these two platforms has better security?",
                "vendor_ids": ["QM", "FT"],
                "attributes": ["sso_tier", "audit_cert"],
            }
        },
    ).json()
    sid = plan["subtasks"][0]["id"]
    bad = client.put(
        f"/plans/{plan['id']}", json={"version": 1, "subtasks": [{"id": sid, "attributes": ["price_business_usd"]}]}
    )
    assert bad.status_code == 422 and bad.json()["error"]["code"] in {"invalid_plan", "invalid_request"}
    extra_field = client.put(
        f"/plans/{plan['id']}", json={"version": 1, "subtasks": [{"id": sid, "scope": {"vendor_ids": ["DL"]}}]}
    )
    assert extra_field.status_code == 422


@pytest.mark.parametrize(
    ("method", "path", "body", "status"),
    [
        ("post", "/plans", {"task_id": "T01", "scope": None, "extra": 1}, 422),
        ("post", "/plans", {}, 422),
        ("post", "/plans", {"task_id": "Z99"}, 404),
        ("get", "/plans/not-a-hex-id", None, 422),
        ("get", "/plans/" + "0" * 32, None, 404),
        ("get", "/research-runs/" + "0" * 32, None, 404),
        ("get", "/corpus/sources/..%2F..%2Fetc", None, 404),
        ("post", "/plans", {"scope": {"question": "short", "vendor_ids": ["QM"], "attributes": ["sso_tier"]}}, 422),
        (
            "post",
            "/plans",
            {"scope": {"question": "A valid question here", "vendor_ids": ["ZZ"], "attributes": ["sso_tier"]}},
            422,
        ),
    ],
)
def test_errors_use_a_consistent_envelope(
    client: TestClient, method: str, path: str, body: dict[str, Any] | None, status: int
) -> None:
    resp = getattr(client, method)(path, json=body) if body is not None else getattr(client, method)(path)
    assert resp.status_code == status, resp.text
    err = resp.json()["error"]
    assert err["code"] and err["message"]


def test_report_before_completion_is_409(data_dir: Path, tmp_path: Path) -> None:
    slow = make_settings(data_dir, tmp_path / "rt", fixture_latency_ms=300)
    with TestClient(create_app(slow)) as c:
        plan = _approved_plan(c)
        run = c.post("/research-runs", json={"plan_id": plan["id"]}).json()
        resp = c.get(f"/research-runs/{run['id']}/report")
        assert resp.status_code == 409 and resp.json()["error"]["code"] == "report_not_ready"
        cancelled = c.post(f"/research-runs/{run['id']}/cancel")
        assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
        again = c.post(f"/research-runs/{run['id']}/cancel")
        assert again.status_code == 409
        assert c.post(f"/research-runs/{run['id']}/resume").status_code == 409  # cancelled is final


def test_active_run_limit(data_dir: Path, tmp_path: Path) -> None:
    slow = make_settings(data_dir, tmp_path / "rt", fixture_latency_ms=300, max_active_runs=1)
    with TestClient(create_app(slow)) as c:
        plan = _approved_plan(c)
        c.post("/research-runs", json={"plan_id": plan["id"]}, headers={"Idempotency-Key": "a"})
        second = c.post("/research-runs", json={"plan_id": plan["id"]}, headers={"Idempotency-Key": "b"})
        assert second.status_code == 429 and second.json()["error"]["code"] == "too_many_runs"


def test_restart_marks_run_interrupted_and_resume_reuses_finished_workers(data_dir: Path, tmp_path: Path) -> None:
    runtime = tmp_path / "rt"
    slow = make_settings(data_dir, runtime, fixture_latency_ms=40)
    with TestClient(create_app(slow)) as c:
        plan = _approved_plan(c)
        run_id = c.post("/research-runs", json={"plan_id": plan["id"]}).json()["id"]
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:  # stop the server after at least one worker finished
            types = [e["type"] for e in c.get(f"/research-runs/{run_id}/events").json()]
            if "worker_completed" in types:
                break
            time.sleep(0.02)
    # Server stopped mid-run.
    fast = make_settings(data_dir, runtime)
    with TestClient(create_app(fast)) as c:
        assert c.get(f"/research-runs/{run_id}").json()["status"] == "interrupted"
        resumed = c.post(f"/research-runs/{run_id}/resume")
        assert resumed.status_code == 202
        final = _wait(c, run_id)
        assert final["status"] in {"completed", "partial"}
        types = [e["type"] for e in c.get(f"/research-runs/{run_id}/events").json()]
        assert "run_interrupted" in types and "run_resumed" in types and "worker_reused" in types
