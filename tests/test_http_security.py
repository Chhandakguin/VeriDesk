"""HTTP boundary security regression tests (passcode Unicode, Idempotency-Key, CSRF Origin, Cookie Secure)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.orchestration.budget import ApplicationBudgetGate

_REPO_ROOT = Path(__file__).resolve().parent.parent
_FIXTURES_DIR = _REPO_ROOT / "fixtures"
_MIGRATIONS_DIR = _REPO_ROOT / "backend" / "migrations"


def _make_app(
    tmp_path: Path,
    *,
    demo_passcode: str = "test-passcode",
    model_mode: str = "mock",
    gemini_api_key: str = "",
    gemini_model: str = "",
    budget_gate: ApplicationBudgetGate | None = None,
    secure_cookies: bool | None = None,
    trusted_origins: list[str] | None = None,
):
    settings = Settings(
        _env_file=None,
        data_mode="fixture",
        model_mode=model_mode,  # type: ignore[arg-type]
        gemini_api_key=gemini_api_key,
        gemini_model=gemini_model,
        database_path=str(tmp_path / "sec.db"),
        demo_passcode=demo_passcode,
        session_secret="test-session-secret-0123456789",
        secure_cookies=secure_cookies,
        trusted_origins=trusted_origins or [],
    )
    return create_app(
        settings=settings,
        db_path=tmp_path / "sec.db",
        fixtures_dir=_FIXTURES_DIR,
        migrations_dir=_MIGRATIONS_DIR,
        budget_gate=budget_gate,
    )


def test_unicode_passcode_does_not_raise_type_error(tmp_path: Path) -> None:
    """Unicode passcodes must compare safely via UTF-8 bytes (401 on mismatch, 201 on match)."""
    with TestClient(_make_app(tmp_path, demo_passcode="test-passcode")) as client:
        res = client.post("/api/v1/sessions", json={"passcode": "pässwörd-🚀", "mode": "fixture"})
        assert res.status_code == 401
        assert res.json()["detail"]["code"] == "invalid_passcode"

    with TestClient(_make_app(tmp_path, demo_passcode="pässwörd-🚀")) as client_u:
        res_ok = client_u.post("/api/v1/sessions", json={"passcode": "pässwörd-🚀", "mode": "fixture"})
        assert res_ok.status_code == 201


def test_invalid_idempotency_key_rejected_before_budget_and_rate_limit(tmp_path: Path) -> None:
    """Malformed Idempotency-Key returns sanitized 422 and consumes zero budget or rate-limit quota."""
    gate = ApplicationBudgetGate(max_rpm=10, max_input_tpm=200_000, max_rpd=100)
    app = _make_app(
        tmp_path,
        model_mode="live",
        gemini_api_key="dummy-key-offline-test",
        gemini_model="gemini-3.5-flash-lite",
        budget_gate=gate,
    )
    with TestClient(app) as client:
        assert client.post("/api/v1/sessions", json={"passcode": "test-passcode", "mode": "fixture"}).status_code == 201

        bad_keys = [
            "bad key with spaces",
            "../etc/passwd",
            "a" * 129,
            "-starts-with-dash",
            "semi;colon",
        ]
        for key in bad_keys:
            res = client.post(
                "/api/v1/runs",
                headers={"Idempotency-Key": key},
                json={"company_ids": ["FICT_IND_01"], "data_mode": "fixture", "model_mode": "live"},
            )
            assert res.status_code == 422
            detail = res.json()["detail"]
            assert detail["code"] == "invalid_idempotency_key"
            assert key not in detail["message"]

        # Verify zero budget consumed and rate limiter still has full capacity
        snap = gate.snapshot()
        assert snap.rpm_used == 0
        assert snap.rpd_used == 0
        assert snap.input_tpm_used == 0

        # Empty/whitespace key still returns 400
        res_empty = client.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "   "},
            json={"company_ids": ["FICT_IND_01"], "data_mode": "fixture", "model_mode": "live"},
        )
        assert res_empty.status_code == 400
        assert gate.snapshot().rpd_used == 0


def test_csrf_origin_validation_strict(tmp_path: Path) -> None:
    """Reject Origin: null, opaque, malformed, scheme/host/port mismatches with 403."""
    with TestClient(_make_app(tmp_path), base_url="http://testserver") as client:
        # Valid same-origin works
        ok = client.post(
            "/api/v1/sessions",
            headers={"Origin": "http://testserver"},
            json={"passcode": "test-passcode", "mode": "fixture"},
        )
        assert ok.status_code == 201

        bad_origins = [
            "null",
            "NULL",
            "",
            "file://",
            "data:text/html,hi",
            "not-a-url",
            "https://testserver",  # scheme mismatch
            "http://testserver:8080",  # port mismatch
            "http://evil.example",  # host mismatch
            "http://testserver/extra-path",  # path not allowed in Origin
            "http://user@testserver",  # userinfo not allowed
            "http://testserver:99999",  # invalid port
        ]
        for origin in bad_origins:
            res = client.post(
                "/api/v1/sessions",
                headers={"Origin": origin},
                json={"passcode": "test-passcode", "mode": "fixture"},
            )
            assert res.status_code == 403, f"Expected 403 for Origin={origin!r}, got {res.status_code}"
            assert res.json()["detail"]["code"] == "csrf_origin_mismatch"


def test_csrf_trusted_origins_ignores_wildcard(tmp_path: Path) -> None:
    """Explicit trusted_origins permits listed origin, while '*' wildcard is ignored."""
    app = _make_app(tmp_path, trusted_origins=["*", "http://localhost:5173"])
    with TestClient(app, base_url="http://testserver") as client:
        allowed = client.post(
            "/api/v1/sessions",
            headers={"Origin": "http://localhost:5173"},
            json={"passcode": "test-passcode", "mode": "fixture"},
        )
        assert allowed.status_code == 201

        rejected = client.post(
            "/api/v1/sessions",
            headers={"Origin": "http://evil.example"},
            json={"passcode": "test-passcode", "mode": "fixture"},
        )
        assert rejected.status_code == 403


def test_session_cookie_secure_flag_https_vs_localhost(tmp_path: Path) -> None:
    """pw_session sets Secure under HTTPS or explicit secure_cookies=True, and omits it on localhost HTTP."""
    with TestClient(_make_app(tmp_path), base_url="http://localhost:8000") as local_client:
        res_local = local_client.post("/api/v1/sessions", json={"passcode": "test-passcode", "mode": "fixture"})
        assert res_local.status_code == 201
        sc_local = res_local.headers.get("set-cookie", "")
        assert "HttpOnly" in sc_local
        assert "SameSite=strict" in sc_local
        assert "Secure" not in sc_local

    with TestClient(_make_app(tmp_path), base_url="https://research.example.com") as https_client:
        res_https = https_client.post("/api/v1/sessions", json={"passcode": "test-passcode", "mode": "fixture"})
        assert res_https.status_code == 201
        sc_https = res_https.headers.get("set-cookie", "")
        assert "HttpOnly" in sc_https
        assert "SameSite=strict" in sc_https
        assert "Secure" in sc_https

    with TestClient(_make_app(tmp_path, secure_cookies=True), base_url="http://localhost:8000") as forced_client:
        res_forced = forced_client.post("/api/v1/sessions", json={"passcode": "test-passcode", "mode": "fixture"})
        assert res_forced.status_code == 201
        assert "Secure" in res_forced.headers.get("set-cookie", "")


def test_v2_endpoints_require_session_and_shock_enforces_parent_read_policy(tmp_path: Path) -> None:
    """V2 endpoints fail closed with 401 when unauthenticated, and create_shock enforces parent read policy."""
    import time
    from backend.app.records.db import connect
    from backend.app.sources.registry import SourceRightsRegister, get_v2_public_register

    with TestClient(_make_app(tmp_path)) as client:
        # Unauthenticated requests to V2 endpoints must return 401
        r_filings = client.get("/api/v1/filings")
        assert r_filings.status_code == 401
        assert r_filings.json()["detail"]["code"] == "unauthenticated"

        r_cal = client.get("/api/v1/calibration")
        assert r_cal.status_code == 401
        assert r_cal.json()["detail"]["code"] == "unauthenticated"

        r_claim = client.post(
            "/api/v1/claims/verify",
            headers={"Idempotency-Key": "idem-unauth-claim"},
            json={"claim_text": "ICICI Bank FY2026 net profit was 542077028000 INR"},
        )
        assert r_claim.status_code == 401
        assert r_claim.json()["detail"]["code"] == "unauthenticated"

        # Authenticate, create parent run, wait for completion, then revoke display on fictional_fixture
        assert client.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"}).status_code == 201
        r_run = client.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-shock-parent-sec"},
            json={"company_ids": ["FICT_IND_01"], "data_mode": "fixture", "model_mode": "mock"},
        )
        assert r_run.status_code == 202
        parent_id = r_run.json()["run_id"]
        for _ in range(80):
            poll = client.get(f"/api/v1/runs/{parent_id}")
            if poll.status_code == 200 and poll.json()["status"] in ("completed", "partial", "failed"):
                assert poll.json()["status"] == "completed"
                break
            time.sleep(0.05)
        else:
            raise AssertionError("Parent run did not complete in time")

        base_reg = get_v2_public_register()
        revoked_display_reg = SourceRightsRegister(
            [
                e.model_copy(update={"permissions": e.permissions.model_copy(update={"display": "denied"})})
                if e.source_id == "fictional_fixture"
                else e
                for e in base_reg.list_sources()
            ]
        )
        client.app.state.register = revoked_display_reg

        r_shock_denied = client.post(
            f"/api/v1/runs/{parent_id}/shocks",
            headers={"Idempotency-Key": "idem-shock-revoked-parent"},
            json={"text": "Counterfactual shock on revoked parent", "source_hint": "blog", "mode": "controlled"},
        )
        assert r_shock_denied.status_code == 403
        assert r_shock_denied.json()["detail"]["code"] == "source_display_denied"
        with connect(client.app.state.db_path) as conn:
            assert conn.execute("SELECT COUNT(*) FROM runs;").fetchone()[0] == 1


def test_render_v2_yaml_and_production_settings_fail_closed(tmp_path: Path) -> None:
    """Verify deploy/render.v2.yaml isolated defaults and fail-closed production Settings validation."""
    import pytest

    v2_yaml = (_REPO_ROOT / "deploy" / "render.v2.yaml").read_text(encoding="utf-8")
    v1_yaml = (_REPO_ROOT / "render.yaml").read_text(encoding="utf-8")
    assert "name: veridesk\n" in v1_yaml.replace("\r\n", "\n")

    for required_fragment in (
        "name: veridesk-pitch-2026",
        "runtime: python",
        "plan: free",
        "pip install --no-cache-dir -r requirements.lock",
        "uvicorn backend.app.main:app --host 0.0.0.0 --port $PORT --workers 1 --proxy-headers",
        "healthCheckPath: /api/v1/readiness",
        "/tmp/veridesk_v2.db",
        "key: ENVIRONMENT",
        "value: production",
        "key: DATA_MODE",
        "value: fixture",
        "key: ALLOW_REAL_MODE",
        "key: ALLOW_GUEST_SESSIONS",
        "key: ALLOW_GUEST_REAL_MODE",
        "key: ENABLE_REAL_AI_TRANSFER",
        "key: ENABLE_URL_FETCH",
        "key: ENABLE_REAL_MARKET_DATA",
        "key: MODEL_MODE",
        "value: mock",
        "key: SECURE_COOKIES",
        "key: DAILY_USD_CAP",
        "key: SESSION_RATE_LIMIT_PER_MINUTE",
        "key: MAX_ACTIVE_SESSIONS",
    ):
        assert required_fragment in v2_yaml

    for secret_key in (
        "V2_SESSION_SECRET",
        "SESSION_SECRET",
        "DEMO_PASSCODE",
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "TRUSTED_ORIGINS",
        "TRUSTED_PROXIES",
    ):
        assert f"key: {secret_key}" in v2_yaml
    assert v2_yaml.count("sync: false") >= 7
    non_comment = "\n".join(line for line in v2_yaml.splitlines() if not line.lstrip().startswith("#"))
    assert '"*"' not in non_comment and "'*'" not in non_comment

    # Production Settings fail closed on weak/missing/reused secrets, insecure cookies, and wildcards
    bad_prod_cases = [
        {"v2_session_secret": ""},
        {"v2_session_secret": "short-secret"},
        {"v2_session_secret": "change_me_random_hex_secret"},
        {"v2_session_secret": "reused-secret-0123456789", "session_secret": "reused-secret-0123456789"},
        {"v2_session_secret": "valid-prod-v2-secret-0123456789", "secure_cookies": False},
        {"v2_session_secret": "valid-prod-v2-secret-0123456789", "trusted_origins": ["*"]},
        {"v2_session_secret": "valid-prod-v2-secret-0123456789", "trusted_proxies": ["*"]},
        {"v2_session_secret": "valid-prod-v2-secret-0123456789", "demo_passcode": "changeme"},
    ]
    for idx, overrides in enumerate(bad_prod_cases):
        s_bad = Settings(
            _env_file=None,
            environment="production",
            database_path=str(tmp_path / f"bad_prod_{idx}.db"),
            **overrides,  # type: ignore[arg-type]
        )
        with pytest.raises(ValueError):
            s_bad.resolve_v2_session_secret()
        with pytest.raises(RuntimeError):
            create_app(settings=s_bad, db_path=tmp_path / f"bad_prod_{idx}.db")

    s_ok = Settings(
        _env_file=None,
        environment="production",
        database_path=str(tmp_path / "good_prod.db"),
        v2_session_secret="dedicated-v2-prod-secret-0123456789abcdef",
        session_secret="legacy-v1-secret-0123456789abcdef",
        secure_cookies=True,
        trusted_origins=["https://veridesk-pitch-2026.onrender.com"],
    )
    assert s_ok.resolve_v2_session_secret() == "dedicated-v2-prod-secret-0123456789abcdef"
    app_ok = create_app(
        settings=s_ok,
        db_path=tmp_path / "good_prod.db",
        fixtures_dir=_FIXTURES_DIR,
        migrations_dir=_MIGRATIONS_DIR,
    )
    assert app_ok.state.session_secret == "dedicated-v2-prod-secret-0123456789abcdef"
