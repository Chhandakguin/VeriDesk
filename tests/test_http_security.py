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
