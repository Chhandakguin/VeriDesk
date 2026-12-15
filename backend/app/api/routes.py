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
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import Field, model_validator

from backend.app.agents.adapter import (
    GeminiModelAdapter,
    GroqModelAdapter,
    ModelAdapter,
    ModelAdapterError,
    TokenBudgetTracker,
)
from backend.app.config import Settings
from backend.app.compliance.claim_verifier import (
    is_claim_verifier_ready,
    resolve_claim_backing_sources,
    verify_claim_deterministic,
)
from backend.app.compliance.shocks import inspect_shock
from backend.app.compliance.url_security import UrlSecurityError, validate_outbound_https_url
from backend.app.education.brief import render_investor_brief
from backend.app.orchestration.committee import FALLBACK_ELIGIBLE_CATEGORIES
from backend.app.orchestration.real_pipeline import (
    SUPPORTED_REAL_COMPANIES,
    get_supported_real_companies,
)
from backend.app.orchestration.replay import (
    CLAIM_AI_PROMPT_VERSION,
    CLAIM_AI_SYSTEM_INSTRUCTION,
    ClaimLiveSynthesis,
    ReplayIntegrityError,
    build_claim_replay_manifest_record,
    build_run_replay_manifest_record,
    verify_and_prepare_claim_replay,
    verify_and_prepare_run_replay,
)
from backend.app.orchestration.shocks import compare_bundles
from backend.app.orchestration.budget import ApplicationBudgetGate, BudgetExhaustedError
from backend.app.orchestration.worker import MAX_PENDING_RUNS, QueuedJob, QueueFullError
from backend.app.policy import InstitutionalPolicy
from backend.app.quant.calibration import evaluate_walk_forward_calibration
from backend.app.records.db import connect
from backend.app.records.hashing import canonical_hash
from backend.app.records.repository import (
    IdempotencyConflictError,
    MissingSourceLineageError,
    RecordNotFoundError,
    ResearchRepository,
    SessionIsolationError,
)
from backend.app.risk.backtest import BacktestCompanySpec, execute_portfolio_backtest
from backend.app.schemas.common import Identifier, NonEmptyStr, StrictModel, validate_identifier
from backend.app.schemas.risk import DataMode, ModelMode
from backend.app.schemas.runs import ResearchRun
from backend.app.sources.import_csv import FixtureBundle, load_fixture_bundle
from backend.app.sources.registry import (
    SourceRightsError,
    SourceRightsRegister,
    get_v2_public_register,
)
from backend.app.sources.sec_edgar import (
    ingest_edgar_snapshot,
    SEC_SOURCE_ID,
    SecEdgarError,
)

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


class VerifyClaimRequest(StrictModel):
    """POST /api/v1/claims/verify bounded claim verification contract."""

    claim_text: NonEmptyStr = Field(min_length=3, max_length=2000)
    company_id: Identifier | None = None
    as_of: date | None = None
    source_url: str | None = Field(default=None, max_length=512)
    execution_mode: ExecutionMode | None = None
    allow_provider_fallback: bool | None = None
    replay_verification_id: Identifier | None = None

    @model_validator(mode="after")
    def _validate_claim_modes(self) -> "VerifyClaimRequest":
        if self.execution_mode == "replay" and self.replay_verification_id is None:
            raise ValueError(
                "CONFLICTING_EXECUTION_MODE: execution_mode='replay' requires replay_verification_id."
            )
        if self.execution_mode != "replay" and self.replay_verification_id is not None:
            raise ValueError(
                "CONFLICTING_EXECUTION_MODE: replay_verification_id is only allowed when execution_mode='replay'."
            )
        if self.allow_provider_fallback is True and self.execution_mode != "live":
            raise ValueError(
                "CONFLICTING_EXECUTION_MODE: allow_provider_fallback=true is only valid with execution_mode='live'."
            )
        return self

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

    register: SourceRightsRegister = getattr(state, "register", None) or get_v2_public_register()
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
    claims_ready = bool(db_ok and filings_ready and is_claim_verifier_ready(state.fixtures_dir, register))
    snap = budget.snapshot()
    synthetic_ai_rights_ok = bool(
        register.is_operation_permitted("fictional_fixture", "model_transfer")
        and register.is_destination_transfer_permitted(
            "fictional_fixture",
            settings.gemini_destination,
            real_ai_transfer_enabled=settings.enable_real_ai_transfer,
        )
    )
    ai_credentials_ready = bool(
        settings.gemini_api_key.get_secret_value().strip()
        and settings.gemini_model.strip()
    )
    budget_capacity_ok = bool(
        snap.rpd_used < snap.rpd_limit
        and snap.rpm_used < snap.rpm_limit
        and snap.input_tpm_used < snap.input_tpm_limit
    )
    ai_ready = bool(db_ok and ai_credentials_ready and synthetic_ai_rights_ok and budget_capacity_ok)
    real_ai_transfer_permitted = bool(
        settings.enable_real_ai_transfer
        and register.is_destination_transfer_permitted(
            "sec_edgar",
            settings.gemini_destination,
            real_ai_transfer_enabled=settings.enable_real_ai_transfer,
        )
    )
    fixture_quant_rights_ok = bool(
        register.is_operation_permitted("fictional_fixture", "retrieval")
        and register.is_operation_permitted("fictional_fixture", "derived_output")
        and register.is_operation_permitted("fictional_fixture", "display")
    )
    fixture_quant_runtime_ok = False
    if db_ok and settings.data_mode == "fixture" and fixture_quant_rights_ok:
        try:
            bundle = load_fixture_bundle(state.fixtures_dir, register=register)
            fixture_quant_runtime_ok = bool(bundle.companies.companies and bundle.prices.bars and bundle.calendar)
        except Exception:
            fixture_quant_runtime_ok = False
    forecasts_ready = bool(fixture_quant_rights_ok and fixture_quant_runtime_ok)
    backtests_ready = bool(fixture_quant_rights_ok and fixture_quant_runtime_ok)
    capabilities = {
        "filings": bool(filings_ready),
        "claims": claims_ready,
        "ai": ai_ready,
        "forecasts": forecasts_ready,
        "backtests": backtests_ready,
    }

    ready = db_ok and not blockers
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {
        "ready": ready,
        "db_ok": db_ok,
        "data_mode": settings.data_mode,
        "real_mode_available": real_mode_available,
        "real_data_ai_transfer_enabled": real_ai_transfer_permitted,
        "forecasts_scope": "fictional_fixture_only" if forecasts_ready else "disabled",
        "backtests_scope": "fictional_fixture_only" if backtests_ready else "disabled",
        "fallback_provider_configured": bool(
            settings.groq_api_key.get_secret_value().strip() and settings.groq_model.strip()
        ),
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


@router.get("/sessions/current")
def get_current_session(request: Request, response: Response) -> dict[str, Any]:
    """Report cookie-backed session state without treating a fresh browser as an API error."""
    response.headers["Cache-Control"] = "no-store"
    try:
        session = _require_session(request)
    except HTTPException as exc:
        if exc.status_code != 401:
            raise
        if request.cookies.get(SESSION_COOKIE_NAME):
            response.delete_cookie(SESSION_COOKIE_NAME, path="/", samesite="strict")
        return {"authenticated": False, "auth_kind": None, "mode": None}
    return {
        "authenticated": True,
        "auth_kind": session.get("auth_kind"),
        "mode": session.get("mode"),
    }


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

    register: SourceRightsRegister = getattr(state, "register", None) or get_v2_public_register()

    if requested_mode == "replay":
        replay_run_id = payload.replay_run_id or ""
        if payload.data_mode == "real" and not settings.enable_real_ai_transfer:
            # Fixture/public replays stay permitted; real-mode replay still honors real rights check below.
            pass
        normalized_replay_hash = canonical_hash(
            {
                "company_ids": payload.company_ids,
                "as_of": (
                    payload.as_of.astimezone(timezone.utc).isoformat()
                    if payload.as_of is not None and payload.as_of.tzinfo is not None
                    else payload.as_of.replace(tzinfo=timezone.utc).isoformat()
                    if payload.as_of is not None
                    else None
                ),
                "data_mode": payload.data_mode,
                "model_mode": effective_model_mode,
                "deterministic_only": effective_deterministic_only,
                "requested_mode": "replay",
                "allow_provider_fallback": payload.allow_provider_fallback,
                "replay_run_id": replay_run_id,
            }
        )
        with connect(state.db_path) as conn:
            existing_replay = conn.execute(
                "SELECT run_id, status, manifest_json FROM runs WHERE session_id = ? AND idempotency_key = ?",
                (session_id, idempotency_key.strip()),
            ).fetchone()
        if existing_replay is not None:
            existing_manifest = json.loads(existing_replay["manifest_json"]) if existing_replay["manifest_json"] else {}
            if existing_manifest.get("request_body_hash") != normalized_replay_hash:
                raise _api_error(409, code="idempotency_conflict", message="Idempotency-Key reused with different request body.")
            return CreateRunResponse(
                run_id=existing_replay["run_id"],
                status=existing_replay["status"],
                status_url=f"/api/v1/runs/{existing_replay['run_id']}",
            )

        policy = InstitutionalPolicy()
        try:
            verified_replay = verify_and_prepare_run_replay(
                repo,
                replay_run_id=replay_run_id,
                session_id=session_id,
                settings=settings,
                register=register,
                policy=policy,
            )
        except ReplayIntegrityError as exc:
            raise _api_error(exc.status_code, code=exc.code, message=exc.message, stage="compliance") from exc

        manifest_row = verified_replay["manifest_row"]
        parent_bundle = verified_replay["parent_bundle"]
        parent_run = parent_bundle["run"]
        if parent_run.company_ids != payload.company_ids:
            raise _api_error(
                409,
                code="REPLAY_INTEGRITY_MISMATCH",
                message="Requested company_ids do not match pinned replay run.",
                stage="compliance",
            )
        if not state.rate_limiter.check_and_record(session_id):
            raise _api_error(429, code="rate_limit_exceeded", message="Too many run creation requests for this session.", retryable=True)

        replay_now = datetime.now(timezone.utc)
        new_run_id = f"run_{uuid.uuid4().hex[:12]}"
        cloned_forecasts = [
            f.model_copy(update={"forecast_id": f"fc_{uuid.uuid4().hex[:12]}", "run_id": new_run_id})
            for f in verified_replay["forecasts"]
        ]
        fc_map = {
            orig.forecast_id: cloned.forecast_id
            for orig, cloned in zip(verified_replay["forecasts"], cloned_forecasts)
        }
        arg_map: dict[str, str] = {}
        cloned_args = []
        for a in verified_replay["arguments"]:
            new_arg_id = f"arg-{hashlib.sha256(f'{new_run_id}:{a.role}:{a.argument_id}'.encode()).hexdigest()[:16]}"
            arg_map[a.argument_id] = new_arg_id
            cloned_args.append(a.model_copy(update={"argument_id": new_arg_id}))
        ch_map: dict[str, str] = {}
        cloned_challenges: list[dict[str, Any]] = []
        for c in verified_replay["challenges"]:
            old_ch_id = str(c["challenge_id"])
            ch_role = c.get("challenger_role")
            new_ch_id = f"chg-{hashlib.sha256(f'{new_run_id}:{ch_role}:{old_ch_id}'.encode()).hexdigest()[:16]}"
            ch_map[old_ch_id] = new_ch_id
            c_copy = dict(c)
            c_copy["challenge_id"] = new_ch_id
            if c_copy.get("target_argument_id") in arg_map:
                c_copy["target_argument_id"] = arg_map[c_copy["target_argument_id"]]
            cloned_challenges.append(c_copy)
        cloned_thesis = verified_replay["thesis"]
        if cloned_thesis is not None:
            mapped_fc = (
                fc_map.get(cloned_thesis.selected_forecast_id, cloned_thesis.selected_forecast_id)
                if cloned_thesis.selected_forecast_id is not None
                else None
            )
            cloned_thesis = cloned_thesis.model_copy(
                update={
                    "run_id": new_run_id,
                    "selected_forecast_id": mapped_fc,
                    "addressed_challenge_ids": [
                        ch_map.get(cid, cid) for cid in cloned_thesis.addressed_challenge_ids
                    ],
                }
            )
        cloned_portfolio = verified_replay["portfolio"]
        if cloned_portfolio is not None:
            new_pf_id = f"pf_{uuid.uuid4().hex[:12]}"
            cloned_positions = [
                p.model_copy(update={"portfolio_id": new_pf_id})
                for p in cloned_portfolio.positions
            ]
            cloned_portfolio = cloned_portfolio.model_copy(
                update={
                    "portfolio_id": new_pf_id,
                    "run_id": new_run_id,
                    "positions": cloned_positions,
                }
            )

        current_usage = {
            "model_mode": parent_run.model_mode,
            "provider_id": "replay",
            "model_id": parent_run.model_id,
            "mixed_provider_execution": False,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "calls_dispatched": 0,
            "retries_used": 0,
        }
        parent_manifest = dict(parent_bundle.get("manifest") or {})
        replay_manifest_payload = {
            **parent_manifest,
            "challenges": cloned_challenges,
            "request_body_hash": normalized_replay_hash,
            "pipeline_stage": "completed",
            "outcome": parent_manifest.get("outcome", "complete"),
            "requested_mode": "replay",
            "actual_mode": "replay",
            "replay_run_id": replay_run_id,
            "source_ids": list(manifest_row["source_ids"]),
            "original_provider": manifest_row["provider_id"],
            "original_model": manifest_row["model_id"],
            "original_executed_at": manifest_row["original_executed_at"],
            "original_usage": manifest_row["original_usage"],
            "replayed_at": replay_now.isoformat(),
            "current_usage": current_usage,
            "provenance": {"mixed_provider_execution": False, "calls": []},
        }
        replay_run_model = ResearchRun(
            run_id=new_run_id,
            session_id=session_id,
            company_ids=list(parent_run.company_ids),
            as_of=parent_run.as_of,
            data_mode=parent_run.data_mode,
            model_mode=parent_run.model_mode,
            status="queued",
            stage="queued",
            model_id=parent_run.model_id,
            prompt_version=parent_run.prompt_version,
            policy_hash=parent_run.policy_hash,
            snapshot_hash=parent_run.snapshot_hash,
            feature_hash=parent_run.feature_hash,
            portfolio_input_hash=parent_run.portfolio_input_hash,
            created_at=replay_now,
            idempotency_key=idempotency_key.strip(),
        )
        repo.create_run(replay_run_model, manifest=replay_manifest_payload)
        chained_replay_manifest = build_run_replay_manifest_record(
            run_id=new_run_id,
            session_id=session_id,
            company_id=parent_run.company_ids[0],
            data_mode=parent_run.data_mode,
            execution_mode=str(manifest_row["execution_mode"]),
            source_ids=list(manifest_row["source_ids"]),
            replay_inputs=verified_replay["frozen"],
            snapshot_hash=parent_run.snapshot_hash,
            feature_hash=parent_run.feature_hash,
            portfolio_input_hash=parent_run.portfolio_input_hash,
            prompt_version=parent_run.prompt_version,
            model_id=parent_run.model_id,
            provider_id=manifest_row["provider_id"],
            settings=settings,
            policy=policy,
            executed_at=datetime.fromisoformat(manifest_row["original_executed_at"]),
            usage=manifest_row["original_usage"],
            arguments=cloned_args,
            challenges=cloned_challenges,
            thesis=cloned_thesis,
            forecasts=cloned_forecasts,
            portfolio=cloned_portfolio,
        )
        repo.commit_validated_bundle(
            session_id=session_id,
            run_id=new_run_id,
            terminal_status="completed",
            completed_at=replay_now,
            arguments=cloned_args,
            thesis=cloned_thesis,
            forecasts=cloned_forecasts,
            portfolio=cloned_portfolio,
            run_claims=[
                {
                    "claim_id": rc["claim_id"],
                    "admission_status": rc["admission_status"],
                    "reason": rc.get("reason"),
                }
                for rc in parent_bundle.get("run_claims", [])
                if rc.get("claim_id")
            ],
            constraints=parent_manifest.get("risk_eligibility") or {},
            manifest=replay_manifest_payload,
            usage=current_usage,
            replay_inputs=verified_replay["frozen"],
            replay_manifest=chained_replay_manifest,
        )
        return CreateRunResponse(
            run_id=new_run_id,
            status="completed",
            status_url=f"/api/v1/runs/{new_run_id}",
        )

    if effective_model_mode == "live" and not effective_deterministic_only:
        if getattr(state, "adapter_override", None) is None and (
            not settings.gemini_api_key.get_secret_value().strip() or not settings.gemini_model.strip()
        ):
            raise _api_error(503, code="live_model_unconfigured", message="Live Gemini model credentials or model ID missing.")
        if payload.data_mode == "fixture" and not register.is_destination_transfer_permitted(
            "fictional_fixture",
            settings.gemini_destination,
            real_ai_transfer_enabled=settings.enable_real_ai_transfer,
        ):
            raise _api_error(
                403,
                code="SOURCE_RIGHTS_DENIED",
                message=f"Destination AI transfer to '{settings.gemini_destination}' is denied for 'fictional_fixture'.",
                stage="compliance",
            )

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
                fallback_adapter_override=getattr(state, "fallback_adapter_override", None),
                real_providers=getattr(state, "real_providers", None),
                deterministic_only=effective_deterministic_only,
                allow_provider_fallback=payload.allow_provider_fallback,
                requested_mode=requested_mode,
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
    state.repo.purge_expired_or_revoked_evidence(getattr(state, "register", None) or get_v2_public_register())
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
    register: SourceRightsRegister = getattr(state, "register", None) or get_v2_public_register()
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
        _enforce_read_policy(request, parent, operation="display")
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
    provenance = manifest.get("provenance") or {"mixed_provider_execution": False, "calls": []}
    out: dict[str, Any] = {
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
        "provenance": provenance,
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
    if run_requested_mode == "replay":
        out.update(
            {
                "replay_run_id": manifest.get("replay_run_id"),
                "original_provider": manifest.get("original_provider"),
                "original_model": manifest.get("original_model"),
                "original_executed_at": manifest.get("original_executed_at"),
                "original_usage": manifest.get("original_usage"),
                "replayed_at": manifest.get("replayed_at"),
                "current_usage": manifest.get("current_usage") or bundle.get("usage"),
            }
        )
    return out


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
    export_out: dict[str, Any] = {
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
        "provenance": manifest.get("provenance") or {"mixed_provider_execution": False, "calls": []},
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
    if export_requested_mode == "replay":
        export_out.update(
            {
                "replay_run_id": manifest.get("replay_run_id"),
                "original_provider": manifest.get("original_provider"),
                "original_model": manifest.get("original_model"),
                "original_executed_at": manifest.get("original_executed_at"),
                "original_usage": manifest.get("original_usage"),
                "replayed_at": manifest.get("replayed_at"),
                "current_usage": manifest.get("current_usage") or bundle.get("usage"),
            }
        )
    return export_out


_SUPPORTED_CLAIM_COMPANIES: frozenset[str] = frozenset(
    {"ICICIBANK", "HDFCBANK", "FICT_IND_01", "FICT_FIN_01", "FICT_IND_02"}
)


def _apply_claim_read_policy(
    response_payload: dict[str, Any],
    source_ids: list[str],
    register: SourceRightsRegister,
) -> dict[str, Any]:
    """Enforce current-policy display, derived_output, and excerpts redaction on claim results."""
    has_refs = bool(response_payload.get("evidence_refs")) or response_payload.get("verdict") in (
        "verified",
        "contradicted",
    )
    for sid in sorted(set(source_ids)):
        try:
            register.require_operation_permitted(sid, "display")
            if has_refs:
                register.require_operation_permitted(sid, "derived_output")
        except SourceRightsError as exc:
            raise _api_error(
                403,
                code="SOURCE_RIGHTS_DENIED",
                message=f"Access denied by current source rights policy for '{sid}' ({exc.operation}={exc.state}).",
                stage="compliance",
            ) from exc

    filtered = dict(response_payload)
    excerpts_cache = {
        sid: register.is_operation_permitted(sid, "excerpts") for sid in set(source_ids)
    }

    def _redact_refs(refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in refs:
            copy_item = dict(item)
            sid = str(copy_item.get("source_id") or "")
            allowed = excerpts_cache.get(sid, register.is_operation_permitted(sid, "excerpts"))
            copy_item["excerpts_redacted"] = not allowed
            if not allowed:
                copy_item["permitted_excerpt"] = None
            entry = register.get(sid)
            if entry is not None:
                copy_item["rights_display"] = entry.permissions.display
                copy_item["rights_export"] = entry.permissions.export
            out.append(copy_item)
        return out

    filtered["evidence_refs"] = _redact_refs(list(filtered.get("evidence_refs") or []))
    sub_claims = []
    for sub in filtered.get("sub_claims") or []:
        sub_copy = dict(sub)
        sub_copy["evidence_refs"] = _redact_refs(list(sub_copy.get("evidence_refs") or []))
        sub_claims.append(sub_copy)
    filtered["sub_claims"] = sub_claims
    return filtered


@router.post("/claims/verify")
def verify_claim(
    payload: VerifyClaimRequest,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    session: dict[str, Any] = Depends(_require_session),
) -> Any:
    """Verify a bounded claim in offline, live (synthetic-only), or replay mode."""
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
    register: SourceRightsRegister = getattr(state, "register", None) or get_v2_public_register()
    session_id = session["session_id"]

    if payload.source_url is not None:
        try:
            validate_outbound_https_url(
                payload.source_url,
                enable_url_fetch=settings.enable_url_fetch,
                register=register,
            )
        except UrlSecurityError as exc:
            raise _api_error(exc.status_code, code=exc.code, message=str(exc), stage="compliance") from exc

    requested_mode: ExecutionMode = payload.execution_mode or "offline"
    if payload.company_id is not None and payload.company_id not in _SUPPORTED_CLAIM_COMPANIES:
        raise _api_error(
            404,
            code="unknown_company",
            message=f"Company '{payload.company_id}' is not in the verified snapshot/fixture universe.",
        )

    trimmed_idem = idempotency_key.strip()
    body_hash = canonical_hash(
        {
            "claim_text": payload.claim_text.strip(),
            "company_id": payload.company_id,
            "as_of": payload.as_of.isoformat() if payload.as_of is not None else None,
            "source_url": payload.source_url,
            "execution_mode": requested_mode,
            "allow_provider_fallback": payload.allow_provider_fallback,
            "replay_verification_id": payload.replay_verification_id,
        },
        exclude_keys=frozenset(),
    )

    repo.purge_expired_or_revoked_evidence(register)
    with state.submission_lock:
        existing = repo.get_claim_verification_by_idempotency(
            session_id=session_id,
            idempotency_key=trimmed_idem,
        )
        if existing is not None:
            if existing["request_body_hash"] != body_hash:
                raise _api_error(
                    409,
                    code="idempotency_conflict",
                    message="Idempotency-Key reused with different request body.",
                )
            filtered_existing = _apply_claim_read_policy(existing["response"], existing["source_ids"], register)
            if requested_mode == "live":
                return JSONResponse(status_code=202, content=filtered_existing)
            return filtered_existing

        claim_limiter = getattr(state, "claim_rate_limiter", state.rate_limiter)
        if not claim_limiter.check_and_record(session_id):
            raise _api_error(
                429,
                code="rate_limit_exceeded",
                message="Too many verification requests for this session.",
                retryable=True,
            )

        policy = InstitutionalPolicy()
        data_mode = str(session.get("mode") or "fixture")

        if requested_mode == "replay":
            replay_vid = payload.replay_verification_id or ""
            try:
                prepared = verify_and_prepare_claim_replay(
                    repo,
                    replay_verification_id=replay_vid,
                    session_id=session_id,
                    claim_text=payload.claim_text,
                    company_id=payload.company_id,
                    as_of=payload.as_of.isoformat() if payload.as_of is not None else None,
                    source_url=payload.source_url,
                    settings=settings,
                    register=register,
                    policy=policy,
                )
            except ReplayIntegrityError as exc:
                raise _api_error(exc.status_code, code=exc.code, message=exc.message, stage="compliance") from exc

            manifest_row = prepared["manifest_row"]
            pinned = dict(prepared["pinned_response"])
            source_list = list(manifest_row["source_ids"])
            replayed_now = datetime.now(timezone.utc)
            new_vid = f"clmv_{uuid.uuid4().hex[:12]}"
            zero_usage = {
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "calls_dispatched": 0,
            }
            replay_response = {
                **pinned,
                "verification_id": new_vid,
                "status": "completed",
                "status_url": f"/api/v1/claims/verify/{new_vid}",
                "requested_mode": "replay",
                "actual_mode": "replay",
                "replay_verification_id": replay_vid,
                "original_provider": manifest_row["provider_id"],
                "original_model": manifest_row["model_id"],
                "original_executed_at": manifest_row["original_executed_at"],
                "original_usage": manifest_row["original_usage"],
                "replayed_at": replayed_now.isoformat(),
                "current_usage": zero_usage,
                "usage": zero_usage,
                "provenance": {"mixed_provider_execution": False, "calls": []},
            }
            chained_claim_manifest = build_claim_replay_manifest_record(
                verification_id=new_vid,
                session_id=session_id,
                data_mode=data_mode,
                execution_mode=str(manifest_row["execution_mode"]),
                source_ids=source_list,
                claim_text=payload.claim_text,
                company_id=payload.company_id,
                as_of=payload.as_of.isoformat() if payload.as_of is not None else None,
                source_url=payload.source_url,
                model_id=manifest_row["model_id"],
                provider_id=manifest_row["provider_id"],
                settings=settings,
                policy=policy,
                executed_at=datetime.fromisoformat(manifest_row["original_executed_at"]),
                usage=manifest_row["original_usage"],
                response_payload=replay_response,
                prompt_version=manifest_row["prompt_version"],
            )
            repo.save_claim_verification(
                verification_id=new_vid,
                session_id=session_id,
                idempotency_key=trimmed_idem,
                request_body_hash=body_hash,
                company_id=payload.company_id,
                status="completed",
                requested_mode="replay",
                actual_mode="replay",
                data_mode=data_mode,
                verdict=str(replay_response["verdict"]),
                source_ids=source_list,
                response_payload=replay_response,
                created_at=replayed_now,
            )
            repo.save_replay_manifest(chained_claim_manifest, created_at=replayed_now)
            return _apply_claim_read_policy(replay_response, source_list, register)

        verification_id = f"clmv_{uuid.uuid4().hex[:12]}"
        det_actual: ExecutionMode = "offline"
        base_result, used_sources = verify_claim_deterministic(
            verification_id=verification_id,
            claim_text=payload.claim_text,
            company_id=payload.company_id,
            as_of=payload.as_of,
            fixtures_dir=state.fixtures_dir,
            register=register,
            requested_mode=requested_mode,
            actual_mode=det_actual,
            data_mode=data_mode,
        )
        source_list, is_synthetic_only = resolve_claim_backing_sources(
            payload.claim_text,
            payload.company_id,
            used_sources,
        )

        if requested_mode == "live":
            # Keep real financial data and non-fixture text strictly blocked from live AI transfer.
            if data_mode == "real" or not is_synthetic_only:
                raise _api_error(
                    403,
                    code="SOURCE_RIGHTS_DENIED",
                    message="Live AI claim transfer is disabled for real financial company data and unverified non-fixture sources.",
                    stage="compliance",
                )
            for sid in source_list:
                if sid != "fictional_fixture" or not register.is_destination_transfer_permitted(
                    sid,
                    settings.gemini_destination,
                    real_ai_transfer_enabled=settings.enable_real_ai_transfer,
                ):
                    raise _api_error(
                        403,
                        code="SOURCE_RIGHTS_DENIED",
                        message=f"Destination AI transfer is denied for source '{sid}'.",
                        stage="compliance",
                    )

            primary_adapter: ModelAdapter = (
                getattr(state, "adapter_override", None)
                or GeminiModelAdapter(settings=settings, max_retries=0)
            )
            if getattr(state, "adapter_override", None) is None and (
                not settings.gemini_api_key.get_secret_value().strip() or not settings.gemini_model.strip()
            ):
                raise _api_error(
                    503,
                    code="live_model_unconfigured",
                    message="Live Gemini model credentials or model ID missing.",
                )

            try:
                state.budget_gate.check_and_reserve_run(
                    planned_calls=2 if payload.allow_provider_fallback else 1,
                    estimated_input_tokens=4_000,
                )
            except BudgetExhaustedError as exc:
                raise _api_error(429, code=exc.code, message=exc.message, retryable=True) from exc

            fallback_adapter: ModelAdapter | None = None
            if payload.allow_provider_fallback is True:
                fallback_adapter = (
                    getattr(state, "fallback_adapter_override", None)
                    or GroqModelAdapter(settings=settings)
                )
                if getattr(primary_adapter, "budget", None) is None:
                    primary_adapter.budget = TokenBudgetTracker()
                fallback_adapter.budget = primary_adapter.budget

            claim_prompt = json.dumps(
                {
                    "claim_text": payload.claim_text.strip(),
                    "company_id": payload.company_id,
                    "as_of": payload.as_of.isoformat() if payload.as_of is not None else None,
                    "deterministic_verdict": base_result["verdict"],
                    "reasons": base_result["reasons"],
                    "evidence_refs": base_result["evidence_refs"],
                    "limitations": base_result["limitations"],
                },
                sort_keys=True,
            )

            call_records: list[dict[str, Any]] = []
            synthesis: ClaimLiveSynthesis | None = None
            final_error: tuple[int, str, str] | None = None
            used_provider_id = str(getattr(primary_adapter, "provider_id", "gemini"))
            used_model_id = primary_adapter.model_id

            try:
                call_res = primary_adapter.generate_structured(
                    claim_prompt,
                    ClaimLiveSynthesis,
                    system_instruction=CLAIM_AI_SYSTEM_INSTRUCTION,
                    context={"company_id": payload.company_id},
                )
                synthesis = call_res.parsed
                used_provider_id = getattr(call_res, "provider_id", used_provider_id)
                used_model_id = call_res.model_id
                call_records.append(
                    {
                        "role": "claim_synthesizer",
                        "stage": "claim_verification",
                        "attempt": 1,
                        "provider_id": used_provider_id,
                        "model_requested": getattr(call_res, "model_requested", primary_adapter.model_id),
                        "model_returned": call_res.model_id,
                        "fallback_used": False,
                        "latency_ms": call_res.latency_ms,
                        "input_tokens": call_res.input_tokens,
                        "output_tokens": call_res.output_tokens,
                        "status": "succeeded",
                        "error_category": None,
                    }
                )
            except ModelAdapterError as exc:
                call_records.append(
                    {
                        "role": "claim_synthesizer",
                        "stage": "claim_verification",
                        "attempt": 1,
                        "provider_id": str(getattr(primary_adapter, "provider_id", "gemini")),
                        "model_requested": primary_adapter.model_id,
                        "model_returned": None,
                        "fallback_used": False,
                        "latency_ms": 0.0,
                        "input_tokens": 0,
                        "output_tokens": 0,
                        "status": "failed",
                        "error_category": exc.category,
                    }
                )
                can_fb = (
                    payload.allow_provider_fallback is True
                    and fallback_adapter is not None
                    and exc.category in FALLBACK_ELIGIBLE_CATEGORIES
                )
                if not can_fb:
                    final_error = (503, exc.category, exc.message)
                else:
                    # Recheck destination rights before Groq fallback dispatch.
                    if not source_list or not all(
                        sid == "fictional_fixture"
                        and register.is_destination_transfer_permitted(
                            sid,
                            settings.groq_destination,
                            real_ai_transfer_enabled=settings.enable_real_ai_transfer,
                        )
                        for sid in source_list
                    ):
                        final_error = (
                            403,
                            "SOURCE_RIGHTS_DENIED",
                            f"Fallback destination '{settings.groq_destination}' denied by source rights policy.",
                        )
                    else:
                        try:
                            fb_res = fallback_adapter.generate_structured(
                                claim_prompt,
                                ClaimLiveSynthesis,
                                system_instruction=CLAIM_AI_SYSTEM_INSTRUCTION,
                                context={"company_id": payload.company_id},
                            )
                            synthesis = fb_res.parsed
                            used_provider_id = getattr(fb_res, "provider_id", "groq")
                            used_model_id = fb_res.model_id
                            call_records.append(
                                {
                                    "role": "claim_synthesizer",
                                    "stage": "claim_verification",
                                    "attempt": 2,
                                    "provider_id": used_provider_id,
                                    "model_requested": getattr(fb_res, "model_requested", fallback_adapter.model_id),
                                    "model_returned": fb_res.model_id,
                                    "fallback_used": True,
                                    "latency_ms": fb_res.latency_ms,
                                    "input_tokens": fb_res.input_tokens,
                                    "output_tokens": fb_res.output_tokens,
                                    "status": "succeeded",
                                    "error_category": None,
                                }
                            )
                        except ModelAdapterError as fb_exc:
                            call_records.append(
                                {
                                    "role": "claim_synthesizer",
                                    "stage": "claim_verification",
                                    "attempt": 2,
                                    "provider_id": str(getattr(fallback_adapter, "provider_id", "groq")),
                                    "model_requested": fallback_adapter.model_id,
                                    "model_returned": None,
                                    "fallback_used": True,
                                    "latency_ms": 0.0,
                                    "input_tokens": 0,
                                    "output_tokens": 0,
                                    "status": "failed",
                                    "error_category": fb_exc.category,
                                }
                            )
                            final_error = (503, fb_exc.category, fb_exc.message)

            if final_error is not None or synthesis is None:
                err_status, err_code, err_msg = final_error or (503, "live_ai_failed", "Live claim AI synthesis failed.")
                failed_payload = {
                    "verification_id": verification_id,
                    "status": "failed",
                    "requested_mode": "live",
                    "actual_mode": None,
                    "data_mode": data_mode,
                    "company_id": payload.company_id,
                    "as_of": payload.as_of.isoformat() if payload.as_of is not None else None,
                    "verdict": None,
                    "reasons": [],
                    "sub_claims": [],
                    "evidence_refs": [],
                    "limitations": [err_msg],
                    "error": {"code": err_code, "message": err_msg},
                    "provenance": {
                        "mixed_provider_execution": len({c["provider_id"] for c in call_records}) > 1,
                        "calls": call_records,
                    },
                }
                repo.save_claim_verification(
                    verification_id=verification_id,
                    session_id=session_id,
                    idempotency_key=trimmed_idem,
                    request_body_hash=body_hash,
                    company_id=payload.company_id,
                    status="failed",
                    requested_mode="live",
                    actual_mode=None,
                    data_mode=data_mode,
                    verdict=None,
                    source_ids=source_list,
                    response_payload=failed_payload,
                )
                raise _api_error(err_status, code=err_code, message=err_msg, stage="judge")

            # Preserve deterministic verdict & grounded evidence; augment rationale cleanly.
            total_in = sum(int(c["input_tokens"]) for c in call_records)
            total_out = sum(int(c["output_tokens"]) for c in call_records)
            live_usage = {
                "input_tokens": total_in,
                "output_tokens": total_out,
                "total_tokens": total_in + total_out,
                "calls_dispatched": len(call_records),
            }
            live_result = {
                **base_result,
                "status": "completed",
                "status_url": f"/api/v1/claims/verify/{verification_id}",
                "requested_mode": "live",
                "actual_mode": "live",
                "reasons": list(dict.fromkeys([*base_result["reasons"], synthesis.summary_rationale])),
                "limitations": list(
                    dict.fromkeys(
                        [
                            x
                            for x in base_result["limitations"]
                            if "zero AI provider" not in x
                        ]
                        + synthesis.additional_limitations
                    )
                ),
                "usage": live_usage,
                "provenance": {
                    "mixed_provider_execution": len({c["provider_id"] for c in call_records}) > 1
                    or any(c["fallback_used"] for c in call_records),
                    "calls": call_records,
                },
            }
            live_now = datetime.now(timezone.utc)
            claim_manifest = build_claim_replay_manifest_record(
                verification_id=verification_id,
                session_id=session_id,
                data_mode=data_mode,
                execution_mode="live",
                source_ids=source_list,
                claim_text=payload.claim_text,
                company_id=payload.company_id,
                as_of=payload.as_of.isoformat() if payload.as_of is not None else None,
                source_url=payload.source_url,
                model_id=used_model_id,
                provider_id=used_provider_id,
                settings=settings,
                policy=policy,
                executed_at=live_now,
                usage=live_usage,
                response_payload=live_result,
                prompt_version=CLAIM_AI_PROMPT_VERSION,
            )
            repo.save_claim_verification(
                verification_id=verification_id,
                session_id=session_id,
                idempotency_key=trimmed_idem,
                request_body_hash=body_hash,
                company_id=payload.company_id,
                status="completed",
                requested_mode="live",
                actual_mode="live",
                data_mode=data_mode,
                verdict=str(live_result["verdict"]),
                source_ids=source_list,
                response_payload=live_result,
                created_at=live_now,
            )
            repo.save_replay_manifest(claim_manifest, created_at=live_now)
            filtered_live = _apply_claim_read_policy(live_result, source_list, register)
            return JSONResponse(status_code=202, content=filtered_live)

        actual_mode: ExecutionMode = "legacy_mock" if requested_mode == "legacy_mock" else "offline"
        base_result["requested_mode"] = requested_mode
        base_result["actual_mode"] = actual_mode
        base_result["usage"] = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "calls_dispatched": 0}
        saved_now = datetime.now(timezone.utc)
        claim_manifest = build_claim_replay_manifest_record(
            verification_id=verification_id,
            session_id=session_id,
            data_mode=data_mode,
            execution_mode=actual_mode,
            source_ids=source_list,
            claim_text=payload.claim_text,
            company_id=payload.company_id,
            as_of=payload.as_of.isoformat() if payload.as_of is not None else None,
            source_url=payload.source_url,
            model_id="deterministic-verifier-v1",
            provider_id="deterministic",
            settings=settings,
            policy=policy,
            executed_at=saved_now,
            usage=base_result["usage"],
            response_payload=base_result,
            prompt_version=CLAIM_AI_PROMPT_VERSION,
        )
        repo.save_claim_verification(
            verification_id=verification_id,
            session_id=session_id,
            idempotency_key=trimmed_idem,
            request_body_hash=body_hash,
            company_id=payload.company_id,
            status="completed",
            requested_mode=requested_mode,
            actual_mode=actual_mode,
            data_mode=data_mode,
            verdict=str(base_result["verdict"]),
            source_ids=source_list,
            response_payload=base_result,
            created_at=saved_now,
        )
        repo.save_replay_manifest(claim_manifest, created_at=saved_now)
        return _apply_claim_read_policy(base_result, source_list, register)


@router.get("/claims/verify/{verification_id}")
def get_claim_verification(
    verification_id: Identifier,
    request: Request,
    session: dict[str, Any] = Depends(_require_session),
) -> dict[str, Any]:
    """Poll a session-scoped claim verification result under current source rights."""
    state = _get_state(request)
    register: SourceRightsRegister = getattr(state, "register", None) or get_v2_public_register()
    state.repo.purge_expired_or_revoked_evidence(register)
    try:
        record = state.repo.get_claim_verification(verification_id, session_id=session["session_id"])
    except (RecordNotFoundError, SessionIsolationError) as exc:
        raise _api_error(404, code="verification_not_found", message="Claim verification not found.") from exc
    return _apply_claim_read_policy(record["response"], record["source_ids"], register)


def _compute_ece(bins: list[dict[str, Any]]) -> float | None:
    total = sum(int(b.get("count") or 0) for b in bins)
    if total <= 0:
        return None
    ece = 0.0
    for b in bins:
        cnt = int(b.get("count") or 0)
        if cnt <= 0 or b.get("mean_pred") is None or b.get("observed_freq") is None:
            continue
        ece += (cnt / total) * abs(float(b["mean_pred"]) - float(b["observed_freq"]))
    return round(ece, 6)


def _with_metric_aliases(metrics: dict[str, Any] | None) -> dict[str, Any] | None:
    if metrics is None:
        return None
    raw_bins = list(metrics.get("calibration_bins") or [])
    norm_bins = []
    for b in raw_bins:
        norm_bins.append(
            {
                **b,
                "bin_range": b.get("bin_label"),
                "predicted_mean": b.get("mean_pred"),
                "empirical_rate": b.get("observed_freq"),
            }
        )
    return {
        **metrics,
        "n": metrics.get("sample_count"),
        "ece": _compute_ece(raw_bins),
        "calibration_bins": norm_bins,
        "bins": norm_bins,
    }


@router.get("/filings")
def list_verified_filings(
    request: Request,
    session: dict[str, Any] = Depends(_require_session),
) -> dict[str, Any]:
    """Return rights-checked FY2026 EDGAR 20-F verified/unverified metrics for ICICI Bank & HDFC Bank."""
    del session
    state = _get_state(request)
    register: SourceRightsRegister = getattr(state, "register", None) or get_v2_public_register()

    for op in ("retrieval", "storage", "derived_output", "display"):
        try:
            register.require_operation_permitted(SEC_SOURCE_ID, op)  # type: ignore[arg-type]
        except SourceRightsError as exc:
            raise _api_error(
                403,
                code="SOURCE_RIGHTS_DENIED",
                message=f"Filings {op} is denied by current source rights policy for '{SEC_SOURCE_ID}' ({exc.state}).",
                stage="compliance",
            ) from exc

    excerpts_allowed = register.is_operation_permitted(SEC_SOURCE_ID, "excerpts")
    export_allowed = register.is_operation_permitted(SEC_SOURCE_ID, "export")
    sec_entry = register.get(SEC_SOURCE_ID)
    assert sec_entry is not None
    snapshot_read_reg = SourceRightsRegister(
        [
            (
                sec_entry.model_copy(
                    update={
                        "permissions": sec_entry.permissions.model_copy(
                            update={"excerpts": "allowed", "export": "allowed"}
                        )
                    }
                )
                if e.source_id == SEC_SOURCE_ID
                else e
            )
            for e in register.list_sources()
        ]
    )

    companies_out: list[dict[str, Any]] = []
    for symbol in ("ICICIBANK", "HDFCBANK"):
        try:
            ingested = ingest_edgar_snapshot(symbol, register=snapshot_read_reg)
        except (SecEdgarError, SourceRightsError, OSError, ValueError) as exc:
            raise _api_error(503, code="filings_unavailable", message=f"Verified EDGAR filings snapshot unavailable: {exc}") from exc

        verified_rows: list[dict[str, Any]] = []
        for fact in ingested.facts:
            acc = ingested.accession_number
            verified_rows.append(
                {
                    "metric_id": fact.metric_id,
                    "label": fact.label,
                    "value": str(fact.normalized_value),
                    "unit": fact.unit,
                    "currency": fact.currency,
                    "period": fact.period,
                    "period_start": fact.period_start,
                    "period_end": fact.period_end,
                    "period_type": fact.period_type,
                    "accounting_basis": fact.accounting_basis,
                    "consolidation_scope": fact.consolidation_scope,
                    "passage_locator": (
                        f"Form 20-F ({acc}, accepted {ingested.available_at.isoformat()}) — "
                        f"Table {fact.table_index}, Row {fact.row_index} ({fact.label})"
                    ),
                    "permitted_excerpt": fact.raw_row_excerpt if excerpts_allowed else None,
                    "excerpts_redacted": not excerpts_allowed,
                    "excerpt_sha256": fact.excerpt_sha256,
                    "attribution_text": "Regulatory filings sourced from U.S. SEC EDGAR.",
                }
            )
        unverified_rows = [
            {
                "metric_id": mid,
                "label": str(m_obj.get("label") or mid),
                "status": str(m_obj.get("status") or "unverified"),
                "reason": str(m_obj.get("reason") or "Excluded from verified metrics pending independent derivation."),
                "unit": m_obj.get("unit"),
                "period_end": m_obj.get("period_end"),
            }
            for mid, m_obj in ingested.unverified_metrics.items()
        ]
        companies_out.append(
            {
                "company_id": ingested.issuer.company_id,
                "ticker": ingested.issuer.ads_ticker,
                "domestic_ticker": ingested.issuer.domestic_ticker,
                "name": ingested.issuer.entity_name,
                "cik": ingested.issuer.cik,
                "isin": ingested.issuer.isin,
                "accession_number": ingested.accession_number,
                "acceptance_datetime": ingested.available_at.isoformat(),
                "filing_date": ingested.filing_date,
                "period_end": ingested.report_date,
                "accounting_basis": ingested.issuer.accounting_basis,
                "consolidation_scope": ingested.facts[0].consolidation_scope if ingested.facts else "Consolidated",
                "canonical_locator": ingested.canonical_url,
                "verified_metrics": verified_rows,
                "unverified_metrics": unverified_rows,
            }
        )

    return {
        "source_id": SEC_SOURCE_ID,
        "rights_display": "allowed",
        "rights_export": "allowed" if export_allowed else "denied",
        "excerpts_redacted": not excerpts_allowed,
        "attribution_text": "Regulatory filings sourced from U.S. SEC EDGAR.",
        "companies": companies_out,
    }


@router.get("/calibration")
def get_fixture_calibration_and_backtest(
    request: Request,
    company_id: Identifier | None = Query(default=None),
    session: dict[str, Any] = Depends(_require_session),
) -> dict[str, Any]:
    """Return walk-forward calibration & 100,000 INR cost-aware backtest strictly on synthetic fixtures."""
    state = _get_state(request)
    register: SourceRightsRegister = getattr(state, "register", None) or get_v2_public_register()

    if session.get("mode") == "real":
        raise _api_error(
            403,
            code="SOURCE_RIGHTS_DENIED",
            message="Walk-forward forecasting and portfolio backtesting are disabled for real market data; use synthetic demonstration mode.",
            stage="compliance",
        )
    for op in ("retrieval", "storage", "derived_output", "display"):
        try:
            register.require_operation_permitted("fictional_fixture", op)  # type: ignore[arg-type]
        except SourceRightsError as exc:
            raise _api_error(
                403,
                code="SOURCE_RIGHTS_DENIED",
                message=f"Synthetic calibration/backtest {op} is denied by source rights policy ({exc.state}).",
                stage="compliance",
            ) from exc

    bundle = load_fixture_bundle(state.fixtures_dir, register=register)
    target_cid = company_id or bundle.companies.companies[0].company_id
    company_meta = next((c for c in bundle.companies.companies if c.company_id == target_cid), None)
    if company_meta is None:
        raise _api_error(404, code="unknown_company", message=f"Company '{target_cid}' not found in permitted fixture universe.")

    equity_bars = [b for b in bundle.prices.bars if b.instrument_id == target_cid]
    benchmark_id = bundle.companies.benchmark.benchmark_id
    benchmark_bars = list(bundle.benchmark.bars)
    policy = InstitutionalPolicy()
    cal_res = evaluate_walk_forward_calibration(
        company_id=target_cid,
        equity_bars=equity_bars,
        calendar=bundle.calendar,
        benchmark_bars=benchmark_bars,
        benchmark_id=benchmark_id,
        policy=policy,
        reject_future=True,
        is_synthetic=True,
        fixture_label="FICTIONAL_FIXTURE",
    )
    bt_res = execute_portfolio_backtest(
        run_id=f"bt_{target_cid}",
        companies=[
            BacktestCompanySpec(
                company_id=target_cid,
                sector=company_meta.sector,
                sector_verified=True,
                has_admitted_filing_fact=True,
                has_admitted_narrative_fact=True,
                has_material_contradiction=False,
                judge_abstained=False,
            )
        ],
        equity_bars=equity_bars,
        calendar=bundle.calendar,
        benchmark_bars=benchmark_bars,
        benchmark_id=benchmark_id,
        policy=policy,
        data_mode="fixture",
        reject_future=True,
        is_synthetic=True,
        fixture_label="FICTIONAL_FIXTURE",
    )

    cal_raw = cal_res.model_dump(mode="json")
    baseline_compat = _with_metric_aliases(cal_raw.get("baseline"))
    challenger_compat = _with_metric_aliases(cal_raw.get("challenger"))
    cal_compat = {
        **cal_raw,
        "baseline": baseline_compat,
        "challenger": challenger_compat,
        "laplace_baseline": baseline_compat,
        "shrunk_logit_challenger": challenger_compat,
        "bins": (baseline_compat or {}).get("bins") or [],
    }
    bt_raw = bt_res.model_dump(mode="json")
    bt_compat = {
        **bt_raw,
        "final_nav_paise": bt_raw.get("ending_nav_paise"),
        "total_fees_paise": bt_raw.get("cumulative_fees_paise"),
    }
    return {
        "company_id": target_cid,
        "data_mode": "fixture",
        "is_synthetic": True,
        "fixture_label": "FICTIONAL_FIXTURE",
        "calibration": cal_compat,
        "backtest": bt_compat,
    }
