"""FastAPI /api/v1 endpoints implementing ARCHITECTURE.md §11 contracts (TASK 013)."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import secrets
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from pydantic import Field, model_validator

from backend.app.config import Settings
from backend.app.education.brief import render_investor_brief
from backend.app.compliance.shocks import inspect_shock
from backend.app.orchestration.real_pipeline import (
    SUPPORTED_REAL_COMPANIES,
    get_supported_real_companies,
)
from backend.app.orchestration.shocks import compare_bundles
from backend.app.orchestration.budget import ApplicationBudgetGate, BudgetExhaustedError
from backend.app.orchestration.worker import MAX_PENDING_RUNS, QueuedJob, QueueFullError
from backend.app.policy import InstitutionalPolicy
from backend.app.records.db import connect
from backend.app.records.hashing import canonical_hash
from backend.app.records.repository import (
    IdempotencyConflictError,
    MissingSourceLineageError,
    RecordNotFoundError,
    ResearchRepository,
    SessionIsolationError,
)
from backend.app.schemas.common import Identifier, NonEmptyStr, StrictModel, validate_identifier
from backend.app.schemas.risk import DataMode, ModelMode
from backend.app.schemas.runs import ResearchRun
from backend.app.sources.import_csv import FixtureBundle, load_fixture_bundle
from backend.app.sources.registry import (
    SourceRightsError,
    SourceRightsRegister,
    get_default_register,
)
from backend.app.sources.sec_edgar import ingest_edgar_snapshot, SecEdgarError

SESSION_COOKIE_NAME = "pw_session"
DEFAULT_LOCAL_PASSCODE = "promptwaves-demo"
ExecutionMode = Literal["live", "replay", "offline", "legacy_mock"]
AuthKind = Literal["guest", "passcode"]


class CreateSessionRequest(StrictModel):
    """POST /api/v1/sessions request contract (passcode-free guest or legacy passcode)."""

    passcode: str | None = Field(default=None, max_length=128)
    guest: bool | None = None
    mode: DataMode = "fixture"

    @model_validator(mode="after")
    def _validate_auth_choice(self) -> "CreateSessionRequest":
        if self.passcode is not None and not self.passcode.strip():
            raise ValueError("INVALID_SESSION_AUTH: Passcode must not be empty.")
        if self.guest is True and self.passcode is not None:
            raise ValueError(
                "INVALID_SESSION_AUTH: Conflicting authentication parameters: provide either 'guest=true' or 'passcode', not both."
            )
        if self.guest is not True and self.passcode is None:
            raise ValueError(
                "INVALID_SESSION_AUTH: Missing authentication parameters: provide either 'guest=true' or 'passcode'."
            )
        return self


class CreateSessionResponse(StrictModel):
    """POST /api/v1/sessions response contract."""

    session_id: Identifier
    auth_kind: AuthKind
    mode: DataMode
    expires_at: str


class CreateRunRequest(StrictModel):
    """POST /api/v1/runs request contract (V1 preserved + V2 execution modes)."""

    company_ids: list[Identifier] = Field(min_length=1, max_length=1)
    as_of: datetime | None = None
    data_mode: DataMode = "fixture"
    model_mode: ModelMode | None = None
    deterministic_only: bool = False
    requested_execution_mode: ExecutionMode | None = None
    allow_provider_fallback: bool | None = None
    replay_run_id: Identifier | None = None

    @model_validator(mode="after")
    def _validate_execution_mode_conflicts(self) -> "CreateRunRequest":
        req_mode = self.requested_execution_mode
        if self.deterministic_only and (
            self.model_mode == "live" or req_mode in ("live", "replay", "legacy_mock")
        ):
            raise ValueError(
                "CONFLICTING_EXECUTION_MODE: deterministic_only=true conflicts with model_mode='live' or requested_execution_mode."
            )
        if req_mode == "live" and (
            self.model_mode == "mock" or self.deterministic_only or self.replay_run_id is not None
        ):
            raise ValueError(
                "CONFLICTING_EXECUTION_MODE: requested_execution_mode='live' conflicts with mock, deterministic_only, or replay_run_id."
            )
        if req_mode == "offline" and (
            self.model_mode == "live" or self.allow_provider_fallback is True or self.replay_run_id is not None
        ):
            raise ValueError(
                "CONFLICTING_EXECUTION_MODE: requested_execution_mode='offline' conflicts with live, fallback, or replay_run_id."
            )
        if req_mode == "legacy_mock" and (
            self.model_mode == "live"
            or self.deterministic_only
            or self.allow_provider_fallback is True
            or self.replay_run_id is not None
        ):
            raise ValueError(
                "CONFLICTING_EXECUTION_MODE: requested_execution_mode='legacy_mock' conflicts with live, deterministic_only, fallback, or replay_run_id."
            )
        if req_mode == "replay" and self.replay_run_id is None:
            raise ValueError(
                "CONFLICTING_EXECUTION_MODE: requested_execution_mode='replay' requires replay_run_id."
            )
        if req_mode != "replay" and self.replay_run_id is not None:
            raise ValueError(
                "CONFLICTING_EXECUTION_MODE: replay_run_id is only allowed when requested_execution_mode='replay'."
            )
        explicit_derived = req_mode or (
            "offline"
            if self.deterministic_only
            else ("legacy_mock" if self.model_mode == "mock" else ("live" if self.model_mode == "live" else None))
        )
        if self.allow_provider_fallback is True and explicit_derived is not None and explicit_derived != "live":
            raise ValueError(
                "CONFLICTING_EXECUTION_MODE: allow_provider_fallback=true is only valid with live execution mode."
            )
        return self


class CreateRunResponse(StrictModel):
    """POST /api/v1/runs 202 Accepted response contract."""

    run_id: Identifier
    status: str
    status_url: str


class CreateShockRequest(StrictModel):
    text: NonEmptyStr = Field(min_length=1, max_length=12000)
    source_hint: str | None = Field(default=None, max_length=512)
    mode: Literal["controlled", "current"] = "controlled"

class CreateShockResponse(StrictModel):
    shock_id: Identifier
    run_id: Identifier
    status_url: str


class SessionRateLimiter:
    """In-memory per-session create-run rate limiter (5 requests/minute)."""

    def __init__(self, *, max_per_minute: int = 5) -> None:
        self.max_per_minute = max_per_minute
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def check_and_record(self, session_id: str) -> bool:
        now = time.monotonic()
        with self._lock:
            dq = self._hits.setdefault(session_id, deque())
            while dq and dq[0] <= now - 60.0:
                dq.popleft()
            if len(dq) >= self.max_per_minute:
                return False
            dq.append(now)
            return True


def _hash_token(token: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), token.encode("utf-8"), hashlib.sha256).hexdigest()


def _api_error(
    status_code: int,
    *,
    code: str,
    message: str,
    stage: str = "queued",
    retryable: bool = False,
) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={
            "code": code,
            "message": message,
            "stage": stage,
            "retryable": retryable,
            "request_id": f"req_{uuid.uuid4().hex[:10]}",
        },
    )


def _parse_origin(raw_origin: str) -> tuple[str, str, int] | None:
    """Parse an Origin string strictly into (scheme, host, port) or None if invalid/opaque."""
    candidate = raw_origin.strip()
    if not candidate or candidate.lower() == "null":
        return None
    try:
        parsed = urlparse(candidate)
    except ValueError:
        return None
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if parsed.path not in ("", "/") or parsed.params or parsed.query or parsed.fragment:
        return None
    hostname = (parsed.hostname or "").lower()
    if not hostname or not parsed.netloc:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    resolved_port = port if port is not None else (443 if scheme == "https" else 80)
    return (scheme, hostname, resolved_port)


def _normalize_ip(raw_ip: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse an IP literal strictly, unwrapping IPv4-mapped IPv6 addresses."""
    candidate = raw_ip.strip()
    if not candidate:
        return None
    if candidate.startswith("[") and candidate.endswith("]"):
        candidate = candidate[1:-1]
    try:
        parsed = ipaddress.ip_address(candidate)
    except ValueError:
        return None
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None:
        return parsed.ipv4_mapped
    return parsed


def _trusted_proxy_networks(settings: Settings | None) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """Parse configured trusted proxy IPs/CIDRs; reject wildcards fail-closed."""
    if settings is None:
        return []
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for raw in getattr(settings, "trusted_proxies", ()):
        if not isinstance(raw, str):
            continue
        item = raw.strip()
        if not item or item == "*":
            continue
        try:
            net = ipaddress.ip_network(item, strict=False)
        except ValueError:
            continue
        networks.append(net)
    return networks


def _is_trusted_proxy_peer(peer_host: str | None, settings: Settings | None) -> bool:
    """Return True iff the direct socket peer matches a configured trusted proxy CIDR."""
    if not peer_host:
        return False
    addr = _normalize_ip(peer_host)
    if addr is None:
        return False
    return any(addr in net for net in _trusted_proxy_networks(settings))


def _resolve_client_ip(request: Request, settings: Settings | None) -> str:
    """Resolve client IP from X-Forwarded-For only when peer is a trusted proxy."""
    peer_host = request.client.host if request.client else ""
    peer_addr = _normalize_ip(peer_host)
    peer_key = str(peer_addr) if peer_addr is not None else (peer_host or "unknown")
    if not _is_trusted_proxy_peer(peer_host, settings):
        return peer_key

    xff = request.headers.get("x-forwarded-for")
    if not xff:
        return peer_key
    networks = _trusted_proxy_networks(settings)
    parts = [p.strip() for p in xff.split(",") if p.strip()]
    for hop in reversed(parts):
        hop_addr = _normalize_ip(hop)
        if hop_addr is None:
            return peer_key
        if any(hop_addr in net for net in networks):
            continue
        return str(hop_addr)
    return peer_key


def _effective_request_scheme(request: Request, settings: Settings | None) -> str:
    """Resolve effective request scheme, trusting X-Forwarded-Proto only from trusted proxies."""
    scheme = (request.url.scheme or "").lower()
    peer_host = request.client.host if request.client else ""
    if _is_trusted_proxy_peer(peer_host, settings):
        xf_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        if xf_proto in ("http", "https"):
            return xf_proto
    return scheme


def _check_same_origin(request: Request) -> None:
    """Strict CSRF origin check on mutating requests when Origin header is present."""
    raw_origin = request.headers.get("origin")
    if raw_origin is None:
        return

    origin_parts = _parse_origin(raw_origin)
    if origin_parts is None:
        raise _api_error(403, code="csrf_origin_mismatch", message="Cross-origin mutation rejected.")

    # Check explicit non-wildcard trusted_origins from server config if provided.
    settings: Settings | None = getattr(getattr(request.app, "state", None), "settings", None)
    if settings is not None:
        for trusted in getattr(settings, "trusted_origins", ()):
            if not isinstance(trusted, str) or trusted.strip() == "*":
                continue
            trusted_parts = _parse_origin(trusted)
            if trusted_parts is not None and origin_parts == trusted_parts:
                return

    req_scheme = _effective_request_scheme(request, settings)
    if req_scheme not in ("http", "https"):
        raise _api_error(403, code="csrf_origin_mismatch", message="Cross-origin mutation rejected.")

    peer_host = request.client.host if request.client else ""
    host_header = ""
    if _is_trusted_proxy_peer(peer_host, settings):
        host_header = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
    if not host_header:
        host_header = request.headers.get("host", "").strip()
    if not host_header:
        raise _api_error(403, code="csrf_origin_mismatch", message="Cross-origin mutation rejected.")
    try:
        host_parsed = urlparse(f"{req_scheme}://{host_header}")
        req_host = (host_parsed.hostname or "").lower()
        req_port = host_parsed.port if host_parsed.port is not None else (443 if req_scheme == "https" else 80)
    except ValueError as exc:
        raise _api_error(403, code="csrf_origin_mismatch", message="Cross-origin mutation rejected.") from exc

    if not req_host or host_parsed.username is not None or host_parsed.password is not None:
        raise _api_error(403, code="csrf_origin_mismatch", message="Cross-origin mutation rejected.")

    if origin_parts != (req_scheme, req_host, req_port):
        raise _api_error(403, code="csrf_origin_mismatch", message="Cross-origin mutation rejected.")


def _is_secure_cookie(request: Request, settings: Settings) -> bool:
    """Determine Secure cookie flag from explicit config, production mode, or HTTPS/non-local scheme."""
    if settings.secure_cookies is not None:
        return settings.secure_cookies
    if settings.environment == "production":
        return True
    if _effective_request_scheme(request, settings) == "https":
        return True
    host = (request.url.hostname or "").lower()
    return host not in {"localhost", "127.0.0.1", "::1", "testserver"}


def _policy_summary() -> dict[str, Any]:
    """Return canonical server-locked InstitutionalPolicy thresholds for API responses."""
    policy = InstitutionalPolicy()
    return {
        "max_position_pct": float(policy.max_position_weight),
        "max_sector_pct": float(policy.max_sector_weight),
        "min_cash_pct": float(policy.min_cash_weight),
        "target_position_pct": float(policy.target_position_weight),
        "eligibility_min_p": float(policy.min_eligibility_probability),
        "fee_bps": policy.fee_bps,
        "stress_max_loss_pct": float(policy.stress_budget_max_loss),
        "drawdown_latch_pct": float(policy.drawdown_latch_threshold),
        "policy_hash": policy.policy_hash,
    }


def _get_state(request: Request) -> Any:
    return request.app.state


def _require_session(request: Request) -> dict[str, Any]:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        raise _api_error(401, code="unauthenticated", message="Valid session cookie required.")
    state = _get_state(request)
    repo: ResearchRepository = state.repo
    secret: str = state.session_secret
    token_hash = _hash_token(token, secret)
    session = repo.get_session_by_token_hash(token_hash) if hasattr(repo, "get_session_by_token_hash") else None
    if session is None:
        # Fallback lookup via direct query helper on state
        session = state.lookup_session_by_token_hash(token_hash)
    if session is None:
        raise _api_error(401, code="invalid_session", message="Session not found or expired.")
    expires_at = datetime.fromisoformat(session["expires_at"])
    if expires_at <= datetime.now(timezone.utc):
        raise _api_error(401, code="session_expired", message="Session expired.")
    return session


router = APIRouter(prefix="/api/v1", tags=["research"])


@router.get("/health")
def health() -> dict[str, str]:
    """200 liveness only, no external calls or secrets."""
    return {"status": "ok"}


@router.get("/readiness")
def readiness(request: Request, response: Response) -> dict[str, Any]:
    """Readiness of DB, configured model/mode, budget gate, and blockers."""
    state = _get_state(request)
    settings: Settings = state.settings
    budget: ApplicationBudgetGate = state.budget_gate
    blockers: list[str] = []

    db_ok = False
    try:
        state.repo.list_runs(session_id="__readiness_probe__")
        db_ok = True
    except Exception:
        blockers.append("database_unavailable")

    if settings.model_mode == "live":
        if not settings.gemini_api_key.get_secret_value().strip():
            blockers.append("missing_gemini_api_key")
        if not settings.gemini_model.strip():
            blockers.append("missing_gemini_model")

    register: SourceRightsRegister = getattr(state, "register", None) or get_default_register()
    real_mode_rights_ok = (
        register.is_operation_permitted("nse_mcp_bhavcopy", "retrieval")
        and register.is_operation_permitted("nse_mcp_bhavcopy", "derived_output")
        and register.is_operation_permitted("nse_mcp_bhavcopy", "display")
        and register.is_operation_permitted("nse_mcp_bhavcopy", "export")
        and register.is_operation_permitted("sec_edgar", "retrieval")
        and register.is_operation_permitted("sec_edgar", "storage")
        and register.is_operation_permitted("sec_edgar", "derived_output")
        and register.is_operation_permitted("sec_edgar", "display")
        and register.is_operation_permitted("sec_edgar", "export")
    )
    # Full real pipeline still needs licensed equity prices and validated AI
    # transfer. Filings readiness is independent of that blocked path.
    real_mode_available = bool(
        not getattr(state, "strict_public_policy", True)
        and settings.allow_real_mode and real_mode_rights_ok
    )
    if settings.data_mode == "real" and not settings.allow_real_mode:
        blockers.append("real_mode_disabled_by_deployment_policy")
    elif settings.data_mode == "real" and not real_mode_rights_ok:
        blockers.append("real_mode_rights_unavailable")

    filings_ready = (
        register.is_operation_permitted("sec_edgar", "retrieval")
        and register.is_operation_permitted("sec_edgar", "storage")
        and register.is_operation_permitted("sec_edgar", "excerpts")
        and register.is_operation_permitted("sec_edgar", "derived_output")
        and register.is_operation_permitted("sec_edgar", "display")
        and register.is_operation_permitted("sec_edgar", "export")
    )
    if filings_ready:
        try:
            for symbol in ("ICICIBANK", "HDFCBANK"):
                ingest_edgar_snapshot(symbol, register=register)
        except (SecEdgarError, OSError, ValueError, KeyError):
            filings_ready = False
    capabilities = {
        "filings": bool(filings_ready),
        "claims": False,
        "ai": False,
        "forecasts": False,
        "backtests": False,
    }

    ready = db_ok and not blockers
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    snap = budget.snapshot()
    return {
        "ready": ready,
        "db_ok": db_ok,
        "data_mode": settings.data_mode,
        "real_mode_available": real_mode_available,
        "capabilities": capabilities,
        "supported_real_companies": sorted(SUPPORTED_REAL_COMPANIES),
        "model_mode": settings.model_mode,
        "requested_execution_mode": "live" if settings.model_mode == "live" else "legacy_mock",
        "guest_sessions_enabled": bool(settings.allow_guest_sessions),
        "configured_model": settings.gemini_model or None,
        "queue_pending": state.worker.pending_count(),
        "active_run_id": state.worker.active_run_id(),
        "budget": {
            "rpm_used": snap.rpm_used,
            "rpm_limit": snap.rpm_limit,
            "input_tpm_used": snap.input_tpm_used,
            "input_tpm_limit": snap.input_tpm_limit,
            "rpd_used": snap.rpd_used,
            "rpd_limit": snap.rpd_limit,
        },
        "blockers": blockers,
    }


@router.post("/sessions", status_code=status.HTTP_201_CREATED, response_model=CreateSessionResponse)
def create_session(payload: CreateSessionRequest, request: Request, response: Response) -> CreateSessionResponse:
    """Issue same-origin HttpOnly/SameSite=Strict session cookie for guest or passcode auth."""
    _check_same_origin(request)
    state = _get_state(request)
    settings: Settings = state.settings

    client_ip = _resolve_client_ip(request, settings)
    ip_limiter: SessionRateLimiter | None = getattr(state, "session_ip_limiter", None)
    if ip_limiter is not None and not ip_limiter.check_and_record(client_ip):
        raise _api_error(
            429,
            code="rate_limit_exceeded",
            message="Too many session creation requests. Please retry later.",
            retryable=True,
        )

    auth_kind: AuthKind = "guest" if payload.guest is True else "passcode"
    if auth_kind == "guest":
        if not settings.allow_guest_sessions:
            raise _api_error(
                403,
                code="guest_sessions_disabled",
                message="Passcode-free guest sessions are disabled in this deployment.",
            )
    else:
        assert payload.passcode is not None
        configured_passcode = settings.demo_passcode.get_secret_value().strip()
        if not configured_passcode and settings.environment == "production":
            raise _api_error(401, code="invalid_passcode", message="Legacy passcode authentication is not configured.")
        expected_passcode = configured_passcode or DEFAULT_LOCAL_PASSCODE
        if not hmac.compare_digest(payload.passcode.encode("utf-8"), expected_passcode.encode("utf-8")):
            raise _api_error(401, code="invalid_passcode", message="Invalid demo passcode.")

    if payload.mode == "real":
        if not settings.allow_real_mode or getattr(state, "strict_public_policy", True):
            raise _api_error(
                403,
                code="real_mode_disabled_in_deployment",
                message="Real-market mode is disabled in this public deployment due to market-data redistribution restrictions. Use fictional demonstration mode.",
            )
        if auth_kind == "guest" and not settings.allow_guest_real_mode:
            raise _api_error(
                403,
                code="guest_real_mode_denied",
                message="Guest sessions are limited to demonstration fixture mode.",
            )

    ttl_seconds = (
        settings.guest_session_ttl_seconds if auth_kind == "guest" else settings.session_ttl_seconds
    )
    session_id = f"sess_{uuid.uuid4().hex[:12]}"
    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_token(raw_token, state.session_secret)

    session_lock = getattr(state, "session_lock", state.submission_lock)
    with session_lock:
        now_utc = datetime.now(timezone.utc)
        active_count = state.repo.count_active_sessions(now=now_utc)
        if active_count >= settings.max_active_sessions:
            state.repo.purge_expired_sessions(now=now_utc)
            active_count = state.repo.count_active_sessions(now=now_utc)
        if active_count >= settings.max_active_sessions:
            raise _api_error(
                429,
                code="global_session_limit_reached",
                message="Maximum active sessions reached. Please retry later.",
                retryable=True,
            )

        expires_at = now_utc + timedelta(seconds=ttl_seconds)
        state.repo.create_session(
            session_id=session_id,
            auth_token_hash=token_hash,
            mode=payload.mode,
            auth_kind=auth_kind,
            expires_at=expires_at,
            created_at=now_utc,
        )

    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        path="/",
        httponly=True,
        samesite="strict",
        secure=_is_secure_cookie(request, settings),
        max_age=ttl_seconds,
    )
    return CreateSessionResponse(
        session_id=session_id,
        auth_kind=auth_kind,
        mode=payload.mode,
        expires_at=expires_at.isoformat(),
    )


@router.get("/companies")
def list_companies(request: Request, session: dict[str, Any] = Depends(_require_session)) -> dict[str, Any]:
    """Return session-permitted company universe, sector, coverage, and freshness."""
    state = _get_state(request)
    if session.get("mode") == "real":
        if not state.settings.allow_real_mode:
            raise _api_error(
                403,
                code="real_mode_disabled_in_deployment",
                message="Real-market mode is disabled in this public deployment due to market-data redistribution restrictions.",
            )
        return {
            "session_id": session["session_id"],
            "data_mode": "real",
            "companies": get_supported_real_companies(),
        }
    fixtures_dir: Path = state.fixtures_dir
    bundle = load_fixture_bundle(fixtures_dir)
    latest_date = max(b.session_date for b in bundle.prices.bars).isoformat()
    companies = []
    for c in bundle.companies.companies:
        cid = c.company_id
        price_count = sum(1 for b in bundle.prices.bars if b.instrument_id == cid)
        companies.append(
            {
                "company_id": cid,
                "ticker": c.symbol,
                "name": c.name,
                "sector": c.sector,
                "exchange": c.exchange,
                "data_mode": "fixture",
                "is_synthetic": c.is_synthetic,
                "fixture_label": c.fixture_label,
                "aligned_sessions": price_count,
                "latest_session": latest_date,
            }
        )
    return {"session_id": session["session_id"], "data_mode": "fixture", "companies": companies}


@router.post("/runs", status_code=status.HTTP_202_ACCEPTED, response_model=CreateRunResponse)
def create_run(
    payload: CreateRunRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    session: dict[str, Any] = Depends(_require_session),
) -> CreateRunResponse:
    with _get_state(request).submission_lock:
        return _create_run(payload, request, idempotency_key, session)


def _create_run(payload, request, idempotency_key, session) -> CreateRunResponse:
    """Create and enqueue a bounded research run with Idempotency-Key and session isolation."""
    _check_same_origin(request)
    if not idempotency_key or not idempotency_key.strip():
        raise _api_error(400, code="missing_idempotency_key", message="Idempotency-Key header is required.")
    try:
        validate_identifier(idempotency_key)
    except ValueError as exc:
        raise _api_error(
            422,
            code="invalid_idempotency_key",
            message="Idempotency-Key header must be a valid identifier (1-128 chars: A-Z, a-z, 0-9, ., _, :, -).",
        ) from exc

    state = _get_state(request)
    settings: Settings = state.settings
    repo: ResearchRepository = state.repo
    session_id = session["session_id"]

    if payload.data_mode == "real" and (not settings.allow_real_mode or getattr(state, "strict_public_policy", True)):
        raise _api_error(
            403,
            code="real_mode_disabled_in_deployment",
            message="Real-market mode is disabled in this public deployment due to market-data redistribution restrictions. Use fictional demonstration mode.",
        )
    if payload.data_mode != session.get("mode"):
        raise _api_error(
            403,
            code="session_mode_mismatch",
            message=f"Runs with data_mode='{payload.data_mode}' require an active '{payload.data_mode}' session.",
        )

    # Resolve legacy defaults cleanly before checking cross-mode fallback conflicts.
    if payload.requested_execution_mode is not None:
        requested_mode: ExecutionMode = payload.requested_execution_mode
        if requested_mode == "offline":
            effective_model_mode: ModelMode = "mock"
            effective_deterministic_only = True
        elif requested_mode == "legacy_mock":
            effective_model_mode = "mock"
            effective_deterministic_only = False
        elif requested_mode == "live":
            effective_model_mode = "live"
            effective_deterministic_only = False
        else:  # replay
            effective_model_mode = payload.model_mode or settings.model_mode
            effective_deterministic_only = False
    elif payload.deterministic_only:
        requested_mode = "offline"
        effective_model_mode = "mock"
        effective_deterministic_only = True
    else:
        effective_model_mode = payload.model_mode or settings.model_mode
        requested_mode = "live" if effective_model_mode == "live" else "legacy_mock"
        effective_deterministic_only = False

    if payload.allow_provider_fallback is True and requested_mode != "live":
        raise _api_error(
            422,
            code="CONFLICTING_EXECUTION_MODE",
            message="allow_provider_fallback=true is only permitted when execution mode resolves to 'live'.",
        )
    if requested_mode == "replay":
        raise _api_error(
            503,
            code="replay_not_enabled",
            message="Replay execution mode is not yet enabled in this milestone.",
        )

    if effective_model_mode == "live" and not effective_deterministic_only:
        if not settings.gemini_api_key.get_secret_value().strip() or not settings.gemini_model.strip():
            raise _api_error(503, code="live_model_unconfigured", message="Live Gemini model credentials or model ID missing.")

    company_id = payload.company_ids[0]
    explicit_as_of = payload.as_of is not None
    if payload.data_mode == "real":
        if company_id not in SUPPORTED_REAL_COMPANIES:
            raise _api_error(
                404,
                code="unsupported_real_company",
                message=f"Company '{company_id}' is not enabled in the rights-cleared real-market pilot (ICICIBANK only).",
            )
        as_of_dt = payload.as_of or datetime.now(timezone.utc)
    else:
        bundle = load_fixture_bundle(state.fixtures_dir)
        if not any(c.company_id == company_id for c in bundle.companies.companies):
            raise _api_error(404, code="unknown_company", message=f"Company '{company_id}' not found in permitted universe.")
        default_as_of = max(b.available_at for b in bundle.prices.bars if b.instrument_id == company_id)
        as_of_dt = payload.as_of or default_as_of
    if as_of_dt.tzinfo is None:
        as_of_dt = as_of_dt.replace(tzinfo=timezone.utc)

    # P7 & P8: Hash normalized client request (payload.as_of, not wall-clock now(), plus deterministic_only)
    normalized_client_as_of = (
        payload.as_of.astimezone(timezone.utc).isoformat()
        if payload.as_of is not None and payload.as_of.tzinfo is not None
        else payload.as_of.replace(tzinfo=timezone.utc).isoformat()
        if payload.as_of is not None
        else None
    )
    request_body_hash = canonical_hash(
        {
            "company_ids": payload.company_ids,
            "as_of": normalized_client_as_of,
            "data_mode": payload.data_mode,
            "model_mode": effective_model_mode,
            "deterministic_only": effective_deterministic_only,
            "requested_mode": requested_mode,
            "allow_provider_fallback": payload.allow_provider_fallback,
            "replay_run_id": payload.replay_run_id,
        }
    )
    with connect(state.db_path) as conn:
        row = conn.execute(
            "SELECT run_id, status, manifest_json FROM runs WHERE session_id = ? AND idempotency_key = ?",
            (session_id, idempotency_key.strip()),
        ).fetchone()
    if row is not None:
        existing_manifest = json.loads(row["manifest_json"]) if row["manifest_json"] else {}
        if existing_manifest.get("request_body_hash") != request_body_hash:
            raise _api_error(409, code="idempotency_conflict", message="Idempotency-Key reused with different request body.")
        return CreateRunResponse(
            run_id=row["run_id"],
            status=row["status"],
            status_url=f"/api/v1/runs/{row['run_id']}",
        )

    if not state.rate_limiter.check_and_record(session_id):
        raise _api_error(429, code="rate_limit_exceeded", message="Too many run creation requests for this session.", retryable=True)

    active_runs = [r for r in repo.list_runs(session_id=session_id) if r.status in ("queued", "running")]
    if active_runs:
        raise _api_error(429, code="session_active_run_limit", message="Only one active run per session is permitted.", retryable=True)

    if effective_model_mode == "live" and not effective_deterministic_only:
        try:
            state.budget_gate.check_and_reserve_run(planned_calls=8, estimated_input_tokens=20_000)
        except BudgetExhaustedError as exc:
            raise _api_error(429, code=exc.code, message=exc.message, retryable=True) from exc

    run_id = f"run_{uuid.uuid4().hex[:12]}"
    run_model = ResearchRun(
        run_id=run_id,
        session_id=session_id,
        company_ids=[company_id],
        as_of=as_of_dt.date(),
        data_mode=payload.data_mode,
        model_mode=effective_model_mode,
        status="queued",
        stage="queued",
        model_id=settings.gemini_model if effective_model_mode == "live" else "mock-deterministic-v1",
        prompt_version="v1",
        policy_hash=InstitutionalPolicy().policy_hash,
        snapshot_hash="0" * 64,
        feature_hash="0" * 64,
        portfolio_input_hash="0" * 64,
        created_at=datetime.now(timezone.utc),
        idempotency_key=idempotency_key.strip(),
    )
    try:
        repo.create_run(
            run_model,
            manifest={
                "request_body_hash": request_body_hash,
                "pipeline_stage": "queued",
                "data_mode": payload.data_mode,
                "requested_mode": requested_mode,
                "allow_provider_fallback": payload.allow_provider_fallback,
                "is_synthetic": payload.data_mode != "real",
                "fixture_label": "FICTIONAL_FIXTURE" if payload.data_mode != "real" else None,
                "explicit_as_of": explicit_as_of,
                "deterministic_only": effective_deterministic_only,
            },
        )
        state.worker.enqueue(
            QueuedJob(
                run_id=run_id,
                session_id=session_id,
                company_id=company_id,
                as_of=as_of_dt,
                data_mode=payload.data_mode,
                model_mode=effective_model_mode,
                adapter_override=getattr(state, "adapter_override", None),
                real_providers=getattr(state, "real_providers", None),
                deterministic_only=effective_deterministic_only,
            )
        )
    except IdempotencyConflictError as exc:
        raise _api_error(409, code="idempotency_conflict", message=str(exc)) from exc
    except QueueFullError as exc:
        repo.update_run_stage(
            run_id=run_id,
            session_id=session_id,
            stage="failed",
            status="failed",
            stage_status="failed",
            sanitized_message=str(exc),
        )
        raise _api_error(429, code="queue_full", message=str(exc), retryable=True) from exc

    return CreateRunResponse(
        run_id=run_id,
        status="queued",
        status_url=f"/api/v1/runs/{run_id}",
    )


def _get_scoped_bundle(request: Request, run_id: str, session_id: str) -> dict[str, Any]:
    state = _get_state(request)
    state.repo.purge_expired_or_revoked_evidence(getattr(state, "register", None) or get_default_register())
    try:
        return state.repo.get_run_bundle(run_id, session_id=session_id)
    except (RecordNotFoundError, SessionIsolationError) as exc:
        raise _api_error(404, code="run_not_found", message="Research run not found.") from exc


def _run_mode_summary(run: ResearchRun, manifest: dict[str, Any]) -> tuple[ExecutionMode, ExecutionMode | None]:
    """Derive requested_mode and actual_mode (null before completion or on failure)."""
    requested_mode: ExecutionMode = manifest.get("requested_mode") or (
        "offline"
        if manifest.get("deterministic_only")
        else ("live" if run.model_mode == "live" else "legacy_mock")
    )
    actual_mode: ExecutionMode | None = (
        None if run.status in ("queued", "running", "failed") else requested_mode
    )
    return requested_mode, actual_mode


def _enforce_read_policy(
    request: Request,
    bundle: dict[str, Any],
    *,
    operation: Literal["display", "export"],
    check_derived: bool = True,
) -> SourceRightsRegister:
    """Enforce durable source lineage and current-policy read rights via repository boundary."""
    state = _get_state(request)
    register: SourceRightsRegister = getattr(state, "register", None) or get_default_register()
    run = bundle["run"]
    try:
        state.repo.enforce_run_rights(
            run.run_id,
            session_id=run.session_id,
            operations=(operation,),
            register=register,
            check_derived=check_derived,
        )
    except MissingSourceLineageError as exc:
        raise _api_error(403, code="source_lineage_missing", message="Source lineage unavailable.", stage="compliance") from exc
    except (RecordNotFoundError, SessionIsolationError) as exc:
        raise _api_error(404, code="run_not_found", message="Research run not found.") from exc
    except SourceRightsError as exc:
        raise _api_error(
            403,
            code=f"source_{exc.operation}_denied",
            message=f"Access denied by current source rights policy for '{exc.source_id}' ({exc.operation}={exc.state}).",
            stage="compliance",
        ) from exc
    return register


@router.post("/runs/{run_id}/shocks", status_code=202, response_model=CreateShockResponse)
def create_shock(
    run_id: str, payload: CreateShockRequest, request: Request,
    idempotency_key: Identifier | None = Header(default=None, alias="Idempotency-Key"),
    session: dict[str, Any] = Depends(_require_session),
) -> CreateShockResponse:
    """Submit untrusted text for a counterfactual child; no user trust override."""
    _check_same_origin(request)
    if not idempotency_key:
        raise _api_error(400, code="missing_idempotency_key", message="Idempotency-Key header is required.")
    if payload.mode != "controlled":
        raise _api_error(400, code="unsupported_shock_mode", message="P0 supports controlled replay only.")
    state = _get_state(request)
    sid = session["session_id"]
    with state.submission_lock:
        parent = _get_scoped_bundle(request, run_id, sid)
        body_hash = canonical_hash({"parent_id": run_id, **payload.model_dump()}, exclude_keys=frozenset())
        with connect(state.db_path) as conn:
            existing = conn.execute("SELECT run_id, manifest_json FROM runs WHERE session_id = ? AND idempotency_key = ?",
                                    (sid, idempotency_key)).fetchone()
        if existing:
            manifest = json.loads(existing["manifest_json"] or "{}")
            if manifest.get("request_body_hash") != body_hash or "shock_id" not in manifest:
                raise _api_error(409, code="idempotency_conflict", message="Idempotency-Key reused with different request body.")
            return CreateShockResponse(shock_id=manifest["shock_id"], run_id=existing["run_id"], status_url=f"/api/v1/runs/{existing['run_id']}")
        pr = parent["run"]
        frozen = state.repo.get_replay_inputs(run_id, session_id=sid)
        if pr.status != "completed" or not frozen or not parent["portfolio"] or not parent["forecasts"]:
            raise _api_error(409, code="parent_not_replayable", message="Parent requires a completed decision and frozen replay inputs.")
        if frozen["policy_hash"] != InstitutionalPolicy().policy_hash or pr.prompt_version != "v1":
            raise _api_error(409, code="replay_version_mismatch", message="Parent policy or prompt version cannot be replayed by this runtime.")
        if pr.model_mode == "live" and (pr.model_id != state.settings.gemini_model or not state.settings.gemini_api_key.get_secret_value().strip()):
            raise _api_error(503, code="replay_model_unavailable", message="Parent live model configuration is unavailable.")
        if not state.rate_limiter.check_and_record(sid):
            raise _api_error(429, code="rate_limit_exceeded", message="Too many run creation requests.", retryable=True)
        if any(r.status in ("queued", "running") for r in state.repo.list_runs(sid)):
            raise _api_error(429, code="session_active_run_limit", message="Only one active run per session is permitted.", retryable=True)
        if state.worker.pending_count() >= MAX_PENDING_RUNS:
            raise _api_error(429, code="queue_full", message="Research queue is full.", retryable=True)
        if pr.model_mode == "live" and pr.data_mode != "real":
            try:
                state.budget_gate.check_and_reserve_run(planned_calls=8, estimated_input_tokens=20_000)
            except BudgetExhaustedError as exc:
                raise _api_error(429, code=exc.code, message=exc.message, retryable=True) from exc
        child_id, shock_id = f"run_{uuid.uuid4().hex[:12]}", f"shock_{uuid.uuid4().hex[:12]}"
        if pr.data_mode == "real":
            submission = {
                "shock_id": shock_id,
                "content_hash": canonical_hash({"text": payload.text, "source_hint": payload.source_hint}),
                "item_hash": canonical_hash({"text": payload.text, "source_hint": payload.source_hint}),
                "classification": "pending_verification",
                "reasons": ["pending_real_source_verification"],
            }
            child_as_of = datetime.fromisoformat(f"{frozen['as_of']}T00:00:00+00:00") if len(str(frozen["as_of"])) == 10 else datetime.fromisoformat(str(frozen["as_of"]))
            child_manifest = {
                "request_body_hash": body_hash, "shock_id": shock_id,
                "shock_submission": submission, "pipeline_stage": "queued",
                "counterfactual": True, "reference_as_of": frozen["as_of"],
                "data_mode": "real", "model_mode": pr.model_mode,
                "is_synthetic": False, "fixture_label": None,
            }
        else:
            submission = inspect_shock(payload.text, payload.source_hint, FixtureBundle.model_validate(frozen["bundle"]), pr.company_ids[0])
            # A repeated exact hash remains excluded even across successive child replays.
            previous = (parent.get("manifest") or {}).get("shock_submission")
            if previous and previous.get("content_hash") == submission["content_hash"]:
                submission["duplicate_of"] = (parent.get("manifest") or {}).get("shock_id")
                submission["reasons"].append("duplicate_not_independent_corroboration")
            child_as_of = datetime.fromisoformat(frozen["as_of"])
            child_manifest = {
                "request_body_hash": body_hash, "shock_id": shock_id,
                "shock_submission": submission, "pipeline_stage": "queued",
                "counterfactual": True, "reference_as_of": frozen["as_of"],
                "data_mode": pr.data_mode, "model_mode": pr.model_mode,
                "is_synthetic": True, "fixture_label": "FICTIONAL_FIXTURE",
            }
        child = pr.model_copy(update={
            "run_id": child_id, "parent_id": run_id, "status": "queued", "stage": "queued",
            "created_at": datetime.now(timezone.utc), "completed_at": None, "error": None,
            "idempotency_key": idempotency_key,
            "snapshot_hash": "0" * 64, "feature_hash": "0" * 64, "portfolio_input_hash": "0" * 64,
        })
        state.repo.create_run(child, manifest=child_manifest)
        try:
            state.worker.enqueue(QueuedJob(
                run_id=child_id, session_id=sid, company_id=pr.company_ids[0],
                as_of=child_as_of, data_mode=pr.data_mode, model_mode=pr.model_mode,
                adapter_override=getattr(state, "adapter_override", None),
                real_providers=getattr(state, "real_providers", None),
                shock_raw_text=payload.text if pr.data_mode == "real" else None,
                shock_source_hint=payload.source_hint if pr.data_mode == "real" else None,
            ))
        except QueueFullError as exc:
            state.repo.update_run_stage(run_id=child_id, session_id=sid, stage="failed", status="failed",
                                        stage_status="failed", sanitized_message="Research queue is full.")
            raise _api_error(429, code="queue_full", message="Research queue is full.", retryable=True) from exc
        return CreateShockResponse(shock_id=shock_id, run_id=child_id, status_url=f"/api/v1/runs/{child_id}")


@router.get("/runs/{run_id}/comparison")
def get_comparison(run_id: str, request: Request, session: dict[str, Any] = Depends(_require_session)) -> dict[str, Any]:
    """The path identifies the child, avoiding ambiguous selection among siblings."""
    child = _get_scoped_bundle(request, run_id, session["session_id"])
    if not child["run"].parent_id:
        raise _api_error(409, code="comparison_requires_child", message="Comparison requires a child run ID.")
    parent = _get_scoped_bundle(request, child["run"].parent_id, session["session_id"])
    _enforce_read_policy(request, parent, operation="display")
    _enforce_read_policy(request, child, operation="display")
    return compare_bundles(parent, child)


@router.get("/runs/{run_id}")
def get_run(run_id: str, request: Request, session: dict[str, Any] = Depends(_require_session)) -> dict[str, Any]:
    """Return run status, stage events, manifest, arguments, thesis, forecasts, and portfolio."""
    bundle = _get_scoped_bundle(request, run_id, session["session_id"])
    _enforce_read_policy(request, bundle, operation="display")
    run = bundle["run"]
    raw_manifest = bundle.get("manifest") or {}
    manifest = {k: v for k, v in raw_manifest.items() if k not in ("shock_raw_text", "shock_source_hint")}
    stage_progress = {
        "queued": 5,
        "compliance": 20,
        "quant": 35,
        "committee_initial": 55,
        "committee_challenge": 70,
        "judge": 80,
        "risk": 90,
        "completed": 100,
        "failed": 100,
    }.get(run.stage, 0)
    run_requested_mode, run_actual_mode = _run_mode_summary(run, manifest)
    return {
        "run_id": run.run_id,
        "parent_id": run.parent_id,
        "company_ids": list(run.company_ids),
        "policy": _policy_summary(),
        "status": run.status,
        "stage": run.stage,
        "progress": stage_progress,
        "as_of": run.as_of.isoformat(),
        "created_at": run.created_at.isoformat(),
        "completed_at": run.completed_at.isoformat() if run.completed_at else None,
        "mode": {"data_mode": run.data_mode, "model_mode": run.model_mode},
        "requested_mode": run_requested_mode,
        "actual_mode": run_actual_mode,
        "errors": run.error.model_dump(mode="json") if run.error else None,
        "usage": bundle.get("usage"),
        "manifest": manifest,
        "arguments": [a.model_dump(mode="json") for a in bundle["arguments"]],
        "thesis": bundle["thesis"].model_dump(mode="json") if bundle["thesis"] else None,
        "forecasts": [f.model_dump(mode="json") for f in bundle["forecasts"]],
        "portfolio": bundle["portfolio"].model_dump(mode="json") if bundle["portfolio"] else None,
        "brief": render_investor_brief(bundle),
        "stage_events": [e.model_dump(mode="json") for e in bundle["stage_events"]],
    }


@router.get("/runs/{run_id}/evidence")
def list_run_evidence(
    run_id: str,
    request: Request,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=25, ge=1, le=100),
    session: dict[str, Any] = Depends(_require_session),
) -> dict[str, Any]:
    """Return paginated admitted/excluded claims and evidence decisions for a run."""
    bundle = _get_scoped_bundle(request, run_id, session["session_id"])
    _enforce_read_policy(request, bundle, operation="display")
    manifest = bundle.get("manifest") or {}
    decisions = manifest.get("evidence_decisions", [])
    claims = bundle.get("run_claims", [])
    page_claims = [dict(c) for c in claims[offset : offset + limit]]
    claim_ids = [c["claim_id"] for c in page_claims if c.get("claim_id")]
    if claim_ids:
        placeholders = ",".join("?" for _ in claim_ids)
        with connect(_get_state(request).db_path) as conn:
            claim_rows = conn.execute(
                f"""
                SELECT claim_id, entity_id, proposition, value, unit, period
                FROM claims
                WHERE claim_id IN ({placeholders})
                """,
                tuple(claim_ids),
            ).fetchall()
        claim_meta = {row["claim_id"]: dict(row) for row in claim_rows}
        for c in page_claims:
            meta = claim_meta.get(c.get("claim_id"))
            if meta:
                c["entity_id"] = meta["entity_id"]
                c["proposition"] = meta["proposition"]
                c["value"] = meta["value"]
                c["unit"] = meta["unit"]
                c["period"] = meta["period"]
    return {
        "run_id": run_id,
        "total_decisions": len(decisions),
        "offset": offset,
        "limit": limit,
        "decisions": decisions[offset : offset + limit],
        "run_claims": page_claims,
    }


@router.get("/runs/{run_id}/evidence/{evidence_id}")
def get_evidence_detail(
    run_id: str,
    evidence_id: str,
    request: Request,
    session: dict[str, Any] = Depends(_require_session),
) -> dict[str, Any]:
    """Return rights-filtered evidence passage/row for a run."""
    bundle = _get_scoped_bundle(request, run_id, session["session_id"])
    register = _enforce_read_policy(request, bundle, operation="display", check_derived=False)
    state = _get_state(request)
    manifest = bundle.get("manifest") or {}
    decisions = manifest.get("evidence_decisions", [])
    decision = next((d for d in decisions if d.get("evidence_id") == evidence_id), None)
    with connect(state.db_path) as conn:
        ev_row = conn.execute(
            """
            SELECT evidence_id, source_id, canonical_locator, passage_locator,
                   permitted_excerpt, origin_cluster, published_at, status, reason
            FROM evidence WHERE evidence_id = ?
            """,
            (evidence_id,),
        ).fetchone()
    if decision is None or ev_row is None:
        raise _api_error(404, code="evidence_not_found", message="Evidence item not found for this run.")
    ev = dict(ev_row)
    try:
        register.require_operation_permitted(ev["source_id"], "display")
    except SourceRightsError as exc:
        raise _api_error(
            403,
            code="source_display_denied",
            message=f"Display denied by current source rights policy for '{ev['source_id']}' ({exc.state}).",
            stage="compliance",
        ) from exc
    excerpts_allowed = register.is_operation_permitted(ev["source_id"], "excerpts")
    return {
        "run_id": run_id,
        "evidence_id": ev["evidence_id"],
        "source_id": ev["source_id"],
        "canonical_locator": ev["canonical_locator"],
        "passage_locator": ev["passage_locator"],
        "permitted_excerpt": ev["permitted_excerpt"] if excerpts_allowed else None,
        "excerpts_redacted": not excerpts_allowed,
        "origin_cluster": ev["origin_cluster"],
        "published_at": ev["published_at"],
        "support_status": ev["status"],
        "reason": ev["reason"],
    }


@router.get("/runs/{run_id}/export")
def export_run_bundle(
    run_id: str,
    request: Request,
    session: dict[str, Any] = Depends(_require_session),
) -> dict[str, Any]:
    """Return rights-filtered JSON audit export without raw model prompts or secrets."""
    bundle = _get_scoped_bundle(request, run_id, session["session_id"])
    _enforce_read_policy(request, bundle, operation="export")
    run = bundle["run"]
    raw_manifest = bundle.get("manifest") or {}
    manifest = {k: v for k, v in raw_manifest.items() if k not in ("shock_raw_text", "shock_source_hint")}
    export_requested_mode, export_actual_mode = _run_mode_summary(run, manifest)
    return {
        "schema_version": "1.0",
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "run_id": run.run_id,
        "company_ids": list(run.company_ids),
        "policy": _policy_summary(),
        "status": run.status,
        "data_mode": run.data_mode,
        "model_mode": run.model_mode,
        "requested_mode": export_requested_mode,
        "actual_mode": export_actual_mode,
        "manifest": manifest,
        "usage": bundle.get("usage"),
        "thesis": bundle["thesis"].model_dump(mode="json") if bundle["thesis"] else None,
        "forecasts": [f.model_dump(mode="json") for f in bundle["forecasts"]],
        "portfolio": bundle["portfolio"].model_dump(mode="json") if bundle["portfolio"] else None,
        "brief": render_investor_brief(bundle),
        "arguments": [a.model_dump(mode="json") for a in bundle["arguments"]],
        "evidence_decisions": manifest.get("evidence_decisions", []),
        "raw_prices_redacted": True if run.data_mode == "real" else manifest.get("raw_prices_redacted", False),
        "attributions": manifest.get("attributions", []),
    }
