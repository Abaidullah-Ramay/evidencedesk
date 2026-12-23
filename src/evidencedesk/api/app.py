"""HTTP API (FastAPI).

There is no authentication: the service binds to loopback by default and is a single-user local demo. Every mutating
endpoint only changes local SQLite state in ``.runtime/``; nothing reaches an external system except, in opt-in live
mode, the Anthropic API. Do not expose this API publicly without adding auth (see docs/DEPLOYMENT.md).

Error envelope for every non-2xx response: ``{"error": {"code": str, "message": str, "details": any}}``.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import FastAPI, Header, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from evidencedesk import __version__
from evidencedesk.adapters.store import RunRecord, Store
from evidencedesk.config import SCENARIO_REFERENCE_DATE, ExecutionMode, Settings, get_settings, live_credentials_present
from evidencedesk.corpus.dataset import load_dataset, verify_dataset
from evidencedesk.corpus.search import SearchIndex
from evidencedesk.domain.catalog import ATTRIBUTES, DIMENSION_LABELS
from evidencedesk.domain.models import Brief, Plan, ResearchScope, RunEvent, Source
from evidencedesk.report.markdown import render_markdown
from evidencedesk.services.research import ResearchService, ServiceError, SubtaskEdit

log = logging.getLogger(__name__)

HexId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$", description="Server-generated identifier")]
SourceId = Annotated[str, Path(pattern=r"^[A-Z0-9-]{2,24}$")]
IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=80, pattern=r"^[A-Za-z0-9_.:-]+$")]


# ------------------------------------------------------------------------------------------------------ schemas


class CreatePlanRequest(BaseModel):
    """Either a seeded ``task_id`` or a custom ``scope`` (question + vendors + criteria)."""

    model_config = ConfigDict(extra="forbid")

    task_id: str | None = Field(default=None, pattern=r"^[A-Z][0-9]{2}$")
    scope: ResearchScope | None = None

    @model_validator(mode="after")
    def _one_of(self) -> CreatePlanRequest:
        if (self.task_id is None) == (self.scope is None):
            raise ValueError("provide exactly one of task_id or scope")
        return self


class UpdatePlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)
    subtasks: list[SubtaskEdit] = Field(min_length=1, max_length=8)


class ApprovePlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)


class StartRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class RunView(BaseModel):
    """Run status without the (large) brief; fetch the brief from /report."""

    id: str
    plan_id: str
    plan_version: int
    mode: str
    status: str
    error: str | None
    budget: dict[str, Any] | None
    has_report: bool
    created_at: str
    updated_at: str

    @classmethod
    def of(cls, r: RunRecord) -> RunView:
        return cls(
            id=r.id,
            plan_id=r.plan_id,
            plan_version=r.plan_version,
            mode=r.mode,
            status=r.status.value,
            error=r.error,
            budget=r.budget.model_dump(mode="json") if r.budget else None,
            has_report=r.brief is not None,
            created_at=r.created_at.isoformat(),
            updated_at=r.updated_at.isoformat(),
        )


def _error(status: int, code: str, message: str, details: Any = None) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message, "details": details}})


# ---------------------------------------------------------------------------------------------------------- app


def create_app(settings: Settings | None = None, service: ResearchService | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        svc = service
        store: Store | None = None
        if svc is None:
            dataset = load_dataset(settings.data_dir)
            store = Store(settings.db_path)
            interrupted = store.mark_interrupted()
            if interrupted:
                log.warning("marked %d run(s) interrupted from a previous process", len(interrupted))
            svc = ResearchService(settings=settings, dataset=dataset, index=SearchIndex(dataset), store=store)
        app.state.service = svc
        try:
            yield
        finally:
            await svc.shutdown()
            if store is not None:
                store.close()

    app = FastAPI(
        title="EvidenceDesk API",
        version=__version__,
        description="Plan → approve → delegated research (≤3 workers) → critic → brief, over a FICTIONAL corpus.",
        lifespan=lifespan,
    )

    def svc(request: Request) -> ResearchService:
        s: ResearchService = request.app.state.service
        return s

    @app.exception_handler(ServiceError)
    async def _service_error(_: Request, exc: ServiceError) -> JSONResponse:
        return _error(exc.status, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = [{"loc": list(e.get("loc", [])), "msg": e.get("msg")} for e in exc.errors()]
        return _error(422, "invalid_request", "request validation failed", details)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        # Unknown routes and wrong methods get the same envelope as application errors.
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        return _error(exc.status_code, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error")
        return _error(500, "internal_error", "unexpected server error (see server logs)")

    # ---------------------------------------------------------------------------------------------- probes
    @app.get("/healthz", tags=["ops"])
    async def healthz() -> dict[str, str]:
        """Liveness: the process is serving requests."""
        return {"status": "ok"}

    @app.get("/readyz", tags=["ops"], response_model=None)
    async def readyz(request: Request) -> JSONResponse:
        """Readiness: dataset matches the committed manifest, the store answers, and live mode has credentials."""
        s = svc(request)
        ok_data, data_msg = verify_dataset(s.settings.data_dir)
        try:
            ok_store = s.store.ping()
        except Exception as exc:  # readiness must report, not raise
            ok_store, store_msg = False, type(exc).__name__
        else:
            store_msg = "ok"
        checks: dict[str, Any] = {
            "dataset": {"ok": ok_data, "detail": data_msg},
            "store": {"ok": ok_store, "detail": store_msg},
        }
        if s.mode is ExecutionMode.LIVE:
            creds = live_credentials_present()
            checks["live_credentials"] = {
                "ok": creds,
                "detail": "present" if creds else "set ANTHROPIC_API_KEY or run `ant auth login`",
            }
        ready = all(c["ok"] for c in checks.values())
        return JSONResponse(
            status_code=200 if ready else 503, content={"ready": ready, "mode": s.mode.value, "checks": checks}
        )

    @app.get("/config", tags=["ops"])
    async def config(request: Request) -> dict[str, Any]:
        s = svc(request)
        st = s.settings
        out: dict[str, Any] = {
            "mode": st.mode.value,
            "version": __version__,
            "dataset_version": s.dataset.version,
            "dataset_sha256": s.dataset.content_sha256,
            "reference_date": SCENARIO_REFERENCE_DATE.isoformat(),
            "limits": {
                "max_concurrent_workers": st.max_concurrent_workers,
                "max_revision_rounds": st.max_revision_rounds,
                "max_tool_calls_per_run": st.max_tool_calls_per_run,
                "max_searches_per_subtask": st.max_searches_per_subtask,
                "worker_timeout_s": st.worker_timeout_s,
                "run_timeout_s": st.run_timeout_s,
                "max_active_runs": st.max_active_runs,
            },
        }
        if st.mode is ExecutionMode.LIVE:
            out["live"] = {
                "model": st.model,
                "worker_model": st.worker_model,
                "max_tokens_per_run": st.max_tokens_per_run,
                "max_cost_usd_per_run": st.max_cost_usd_per_run,
                "refusal_fallback": st.refusal_fallback,
            }
        return out

    # ---------------------------------------------------------------------------------------------- corpus
    @app.get("/corpus", tags=["corpus"])
    async def corpus(request: Request) -> dict[str, Any]:
        ds = svc(request).dataset
        return {
            "dataset_version": ds.version,
            "notice": "All vendors, documents and figures are fictional.",
            "vendors": [v.model_dump() for v in ds.vendors.values()],
            "sources": [
                {
                    "id": s.id,
                    "title": s.title,
                    "vendor_id": s.vendor_id,
                    "publisher": s.publisher,
                    "doc_type": s.doc_type.value,
                    "authority": s.authority.value,
                    "published": s.published.isoformat(),
                    "passages": len(s.passages),
                }
                for s in ds.sources.values()
            ],
        }

    @app.get("/corpus/sources/{source_id}", tags=["corpus"])
    async def source(request: Request, source_id: SourceId) -> Source:
        src = svc(request).dataset.sources.get(source_id)
        if src is None:
            raise ServiceError(404, "not_found", f"source {source_id!r} not found")
        return src

    @app.get("/criteria", tags=["corpus"])
    async def criteria() -> dict[str, Any]:
        return {
            "dimensions": {d.value: label for d, label in DIMENSION_LABELS.items()},
            "attributes": [
                {"key": a.key, "label": a.label, "dimension": a.dimension.value, "unit": a.unit, "kind": a.kind.value}
                for a in ATTRIBUTES.values()
            ],
        }

    @app.get("/tasks", tags=["corpus"])
    async def tasks(request: Request) -> list[dict[str, Any]]:
        """Seeded research tasks. Evaluation labels are deliberately not served."""
        return [t.model_dump(mode="json", exclude={"expected"}) for t in svc(request).dataset.tasks.values()]

    # ----------------------------------------------------------------------------------------------- plans
    @app.post("/plans", status_code=201, tags=["plans"])
    async def create_plan(request: Request, body: CreatePlanRequest) -> Plan:
        s = svc(request)
        scope = s.scope_for_task(body.task_id) if body.task_id else body.scope
        assert scope is not None
        return await s.create_plan(scope)

    @app.get("/plans/{plan_id}", tags=["plans"])
    async def get_plan(request: Request, plan_id: HexId) -> Plan:
        return svc(request).get_plan(plan_id)

    @app.put("/plans/{plan_id}", tags=["plans"])
    async def update_plan(request: Request, plan_id: HexId, body: UpdatePlanRequest) -> Plan:
        return svc(request).update_plan(plan_id, body.version, body.subtasks)

    @app.post("/plans/{plan_id}/approve", tags=["plans"])
    async def approve_plan(request: Request, plan_id: HexId, body: ApprovePlanRequest) -> Plan:
        return svc(request).approve_plan(plan_id, body.version)

    # ------------------------------------------------------------------------------------------------ runs
    @app.post("/research-runs", status_code=202, tags=["runs"])
    async def start_run(request: Request, body: StartRunRequest, idempotency_key: IdempotencyKey = None) -> RunView:
        run, _ = svc(request).start_run(body.plan_id, idempotency_key)
        return RunView.of(run)

    @app.get("/research-runs", tags=["runs"])
    async def list_runs(request: Request, limit: Annotated[int, Query(ge=1, le=100)] = 20) -> list[RunView]:
        return [RunView.of(r) for r in svc(request).list_runs(limit)]

    @app.get("/research-runs/{run_id}", tags=["runs"])
    async def get_run(request: Request, run_id: HexId) -> RunView:
        return RunView.of(svc(request).get_run(run_id))

    @app.get("/research-runs/{run_id}/events", tags=["runs"])
    async def events(request: Request, run_id: HexId, after: Annotated[int, Query(ge=0)] = 0) -> list[RunEvent]:
        return svc(request).events(run_id, after)

    @app.get("/research-runs/{run_id}/report", tags=["runs"])
    async def report(request: Request, run_id: HexId) -> Brief:
        return svc(request).report(run_id)

    @app.get("/research-runs/{run_id}/report.md", tags=["runs"], response_class=PlainTextResponse)
    async def report_md(request: Request, run_id: HexId) -> PlainTextResponse:
        brief = svc(request).report(run_id)
        return PlainTextResponse(
            render_markdown(brief),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="brief-{run_id[:8]}.md"'},
        )

    @app.post("/research-runs/{run_id}/cancel", tags=["runs"])
    async def cancel(request: Request, run_id: HexId) -> RunView:
        return RunView.of(await svc(request).cancel_run(run_id))

    @app.post("/research-runs/{run_id}/resume", status_code=202, tags=["runs"])
    async def resume(request: Request, run_id: HexId) -> RunView:
        return RunView.of(svc(request).resume_run(run_id))

    return app
