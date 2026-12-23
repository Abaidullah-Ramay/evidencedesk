"""Small typed client for the EvidenceDesk API used by the Streamlit UI (server-side; no secrets involved)."""

from __future__ import annotations

from typing import Any

import httpx


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class ApiClient:
    def __init__(self, base_url: str, timeout: float = 15.0) -> None:
        self._http = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout)
        self.base_url = base_url

    def _call(self, method: str, path: str, **kw: Any) -> Any:
        try:
            r = self._http.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise ApiError(0, "unreachable", f"cannot reach the API at {self.base_url} ({type(exc).__name__})") from exc
        if r.status_code >= 400:
            try:
                err = r.json()["error"]
                raise ApiError(r.status_code, err.get("code", "error"), err.get("message", r.text))
            except (ValueError, KeyError, TypeError):
                raise ApiError(r.status_code, "error", r.text[:300]) from None
        if r.headers.get("content-type", "").startswith("application/json"):
            return r.json()
        return r.text

    def ready(self) -> dict[str, Any]:
        r = self._http.get("/readyz")
        return dict(r.json())

    def config(self) -> dict[str, Any]:
        return dict(self._call("GET", "/config"))

    def tasks(self) -> list[dict[str, Any]]:
        return list(self._call("GET", "/tasks"))

    def criteria(self) -> dict[str, Any]:
        return dict(self._call("GET", "/criteria"))

    def corpus(self) -> dict[str, Any]:
        return dict(self._call("GET", "/corpus"))

    def source(self, source_id: str) -> dict[str, Any]:
        return dict(self._call("GET", f"/corpus/sources/{source_id}"))

    def create_plan(self, body: dict[str, Any]) -> dict[str, Any]:
        return dict(self._call("POST", "/plans", json=body))

    def plan(self, plan_id: str) -> dict[str, Any]:
        return dict(self._call("GET", f"/plans/{plan_id}"))

    def update_plan(self, plan_id: str, version: int, subtasks: list[dict[str, Any]]) -> dict[str, Any]:
        return dict(self._call("PUT", f"/plans/{plan_id}", json={"version": version, "subtasks": subtasks}))

    def approve(self, plan_id: str, version: int) -> dict[str, Any]:
        return dict(self._call("POST", f"/plans/{plan_id}/approve", json={"version": version}))

    def start_run(self, plan_id: str, idempotency_key: str) -> dict[str, Any]:
        return dict(
            self._call(
                "POST", "/research-runs", json={"plan_id": plan_id}, headers={"Idempotency-Key": idempotency_key}
            )
        )

    def runs(self, limit: int = 10) -> list[dict[str, Any]]:
        return list(self._call("GET", "/research-runs", params={"limit": limit}))

    def run(self, run_id: str) -> dict[str, Any]:
        return dict(self._call("GET", f"/research-runs/{run_id}"))

    def events(self, run_id: str, after: int = 0) -> list[dict[str, Any]]:
        return list(self._call("GET", f"/research-runs/{run_id}/events", params={"after": after}))

    def report(self, run_id: str) -> dict[str, Any]:
        return dict(self._call("GET", f"/research-runs/{run_id}/report"))

    def report_md(self, run_id: str) -> str:
        return str(self._call("GET", f"/research-runs/{run_id}/report.md"))

    def cancel(self, run_id: str) -> dict[str, Any]:
        return dict(self._call("POST", f"/research-runs/{run_id}/cancel"))

    def resume(self, run_id: str) -> dict[str, Any]:
        return dict(self._call("POST", f"/research-runs/{run_id}/resume"))
