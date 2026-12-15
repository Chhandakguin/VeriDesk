"""FastAPI application entrypoint with lifespan, recovery, and /api/v1 routes (TASK 013)."""

from __future__ import annotations

import secrets
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.staticfiles import StaticFiles
from starlette.responses import JSONResponse

from backend.app.agents.adapter import ModelAdapter
from backend.app.api.routes import SessionRateLimiter, router as api_router
from backend.app.config import Settings, get_settings
from backend.app.orchestration.budget import ApplicationBudgetGate
from backend.app.orchestration.worker import BoundedRunWorker, recover_unfinished_runs
from backend.app.records.db import connect, run_migrations
from backend.app.records.repository import ResearchRepository
from backend.app.sources.registry import SourceRightsRegister, get_v2_public_register

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_DEFAULT_FIXTURES_DIR = _REPO_ROOT / "fixtures"
_DEFAULT_MIGRATIONS_DIR = _REPO_ROOT / "backend" / "migrations"
_DEFAULT_FRONTEND_DIR = _REPO_ROOT / "frontend"


def create_app(
    *,
    settings: Settings | None = None,
    db_path: Path | str | None = None,
    fixtures_dir: Path | None = None,
    migrations_dir: Path | None = None,
    frontend_dir: Path | None = None,
    adapter_override: ModelAdapter | None = None,
    fallback_adapter_override: ModelAdapter | None = None,
    budget_gate: ApplicationBudgetGate | None = None,
    register: SourceRightsRegister | None = None,
) -> FastAPI:
    """Construct and configure the FastAPI application with bounded worker and DB."""
    resolved_settings = settings or get_settings()
    resolved_db = Path(db_path or resolved_settings.database_path)
    resolved_fixtures = fixtures_dir or _DEFAULT_FIXTURES_DIR
    resolved_migrations = migrations_dir or _DEFAULT_MIGRATIONS_DIR
    resolved_frontend = frontend_dir or _DEFAULT_FRONTEND_DIR
    resolved_register = register or get_v2_public_register()
    strict_public_policy = register is None

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        run_migrations(resolved_db, resolved_migrations)
        recover_unfinished_runs(resolved_db)
        repo.purge_expired_sessions()
        active_reg = getattr(application.state, "register", resolved_register)
        repo.purge_expired_or_revoked_evidence(active_reg)
        application.state.worker.start()
        try:
            yield
        finally:
            application.state.worker.shutdown(timeout=5.0)

    application = FastAPI(
        title=resolved_settings.app_name,
        version=resolved_settings.app_version,
        lifespan=lifespan,
    )

    repo = ResearchRepository(resolved_db, register=resolved_register,
                              register_provider=lambda: application.state.register)
    try:
        resolved_secret = resolved_settings.resolve_v2_session_secret()
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc
    secret = resolved_secret or secrets.token_hex(32)

    def _lookup_session_by_token_hash(token_hash: str) -> dict[str, str] | None:
        with connect(resolved_db) as conn:
            row = conn.execute(
                "SELECT session_id, mode, expires_at, created_at, auth_kind FROM sessions WHERE auth_token_hash = ?",
                (token_hash,),
            ).fetchone()
            return dict(row) if row is not None else None

    application.state.settings = resolved_settings
    application.state.submission_lock = threading.Lock()
    application.state.session_lock = threading.Lock()
    application.state.repo = repo
    application.state.db_path = resolved_db
    application.state.fixtures_dir = resolved_fixtures
    application.state.session_secret = secret
    application.state.lookup_session_by_token_hash = _lookup_session_by_token_hash
    application.state.budget_gate = budget_gate or ApplicationBudgetGate()
    application.state.rate_limiter = SessionRateLimiter(max_per_minute=5)
    application.state.claim_rate_limiter = SessionRateLimiter(max_per_minute=30)
    application.state.session_ip_limiter = SessionRateLimiter(
        max_per_minute=resolved_settings.session_rate_limit_per_minute
    )
    application.state.adapter_override = adapter_override
    application.state.fallback_adapter_override = fallback_adapter_override
    application.state.register = resolved_register
    application.state.strict_public_policy = strict_public_policy
    application.state.worker = BoundedRunWorker(
        db_path=resolved_db,
        settings=resolved_settings,
        fixtures_dir=resolved_fixtures,
        register=resolved_register,
        register_provider=lambda: getattr(application.state, "register", resolved_register),
    )

    @application.exception_handler(RequestValidationError)
    async def shock_validation_error(request, exc):
        if request.method == "POST" and request.url.path.endswith("/shocks"):
            # Never echo arbitrary text (including invalid Unicode) in errors.
            return JSONResponse(status_code=422, content={"detail": {
                "code": "invalid_shock_request", "message": "Shock request failed schema validation.",
                "stage": "queued", "retryable": False, "request_id": "shock_validation",
                "fields": [{"loc": e["loc"], "type": e["type"]} for e in exc.errors()],
            }})
        for err in exc.errors():
            msg = str(err.get("msg") or "")
            if "CONFLICTING_EXECUTION_MODE:" in msg:
                clean = msg.split("CONFLICTING_EXECUTION_MODE:", 1)[1].strip()
                return JSONResponse(status_code=422, content={"detail": {
                    "code": "CONFLICTING_EXECUTION_MODE",
                    "message": clean or "Conflicting execution-mode parameters.",
                    "stage": "queued",
                    "retryable": False,
                    "request_id": f"req_{uuid.uuid4().hex[:10]}",
                }})
            if "INVALID_SESSION_AUTH:" in msg:
                clean = msg.split("INVALID_SESSION_AUTH:", 1)[1].strip()
                return JSONResponse(status_code=422, content={"detail": {
                    "code": "VALIDATION_ERROR",
                    "message": clean or "Invalid session authentication parameters.",
                    "stage": "queued",
                    "retryable": False,
                    "request_id": f"req_{uuid.uuid4().hex[:10]}",
                }})
        return await request_validation_exception_handler(request, exc)

    @application.middleware("http")
    async def bound_shock_body(request, call_next):
        if request.method == "POST" and request.url.path.endswith("/shocks"):
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > 80_000:
                    return JSONResponse(status_code=413, content={"detail": {
                        "code": "request_too_large", "message": "Shock body exceeds 80000 bytes.",
                        "stage": "queued", "retryable": False, "request_id": "shock_body_limit",
                    }})
            request._body = bytes(body)
        return await call_next(request)

    application.include_router(api_router)
    if resolved_frontend.is_dir():
        application.mount("/", StaticFiles(directory=str(resolved_frontend), html=True), name="frontend")
    return application


app = create_app()
