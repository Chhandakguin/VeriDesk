"""M2-2 Focused Tests: guest sessions, auth conflicts, throttling, proxies, secrets, cookies, and mode conflicts."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import time

from fastapi.testclient import TestClient
import httpx
import pytest

from backend.app.agents.adapter import MockModelAdapter
from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.records.db import connect, transaction
from backend.app.sources.registry import get_default_register

_REPO_ROOT = Path(__file__).resolve().parent.parent
_FIXTURES_DIR = _REPO_ROOT / "fixtures"
_MIGRATIONS_DIR = _REPO_ROOT / "backend" / "migrations"


def _make_settings(tmp_path: Path, **overrides: object) -> Settings:
    defaults: dict[str, object] = {
        "_env_file": None,
        "database_path": str(tmp_path / "m22.db"),
        "data_mode": "fixture",
        "model_mode": "mock",
        "demo_passcode": "m22-legacy-pass",
        "v2_session_secret": "v2-dedicated-secret-0123456789abcdef",
        "allow_real_mode": False,
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def _make_app(tmp_path: Path, *, register=None, **settings_overrides: object):
    settings = _make_settings(tmp_path, **settings_overrides)
    return create_app(
        settings=settings,
        db_path=tmp_path / "m22.db",
        fixtures_dir=_FIXTURES_DIR,
        migrations_dir=_MIGRATIONS_DIR,
        adapter_override=MockModelAdapter(),
        register=register,
    )


def test_current_session_reports_server_state_and_clears_stale_cookie(tmp_path: Path) -> None:
    db_path = tmp_path / "m22.db"
    with TestClient(_make_app(tmp_path), base_url="http://localhost:8000") as client:
        fresh = client.get("/api/v1/sessions/current")
        assert fresh.status_code == 200
        assert fresh.json() == {"authenticated": False, "auth_kind": None, "mode": None}
        assert fresh.headers["cache-control"] == "no-store"
        assert client.get("/api/v1/companies").status_code == 401

        created = client.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"})
        assert created.status_code == 201
        active = client.get("/api/v1/sessions/current")
        assert active.status_code == 200
        assert active.json() == {"authenticated": True, "auth_kind": "guest", "mode": "fixture"}
        assert client.get("/api/v1/companies").status_code == 200

        with connect(db_path) as conn:
            conn.execute(
                "UPDATE sessions SET expires_at = ? WHERE session_id = ?",
                ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), created.json()["session_id"]),
            )
            conn.commit()
        expired = client.get("/api/v1/sessions/current")
        assert expired.status_code == 200
        assert expired.json()["authenticated"] is False
        assert "pw_session=" in expired.headers.get("set-cookie", "")
        assert client.get("/api/v1/companies").status_code == 401

        assert client.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"}).status_code == 201
        assert client.get("/api/v1/sessions/current").json()["authenticated"] is True


def test_guest_and_legacy_sessions_and_auth_conflicts(tmp_path: Path) -> None:
    with TestClient(_make_app(tmp_path), base_url="http://localhost:8000") as client:
        rd = client.get("/api/v1/readiness").json()
        assert rd["real_mode_available"] is False
        assert rd["capabilities"] == {
            "filings": True,
            "claims": True,
            "ai": False,
            "forecasts": True,
            "backtests": True,
        }
        assert rd["guest_sessions_enabled"] is True

        # 1. Passcode-free guest session succeeds
        g_res = client.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"})
        assert g_res.status_code == 201
        g_body = g_res.json()
        assert g_body["session_id"].startswith("sess_")
        assert g_body["auth_kind"] == "guest"
        assert g_body["mode"] == "fixture"
        assert client.get("/api/v1/companies").status_code == 200

        # 2. Legacy passcode session still works
        p_res = client.post("/api/v1/sessions", json={"passcode": "m22-legacy-pass", "mode": "fixture"})
        assert p_res.status_code == 201
        assert p_res.json()["auth_kind"] == "passcode"

        # 3. Missing or conflicting authentication parameters fail closed with 422
        bad_payloads = [
            {"mode": "fixture"},
            {"guest": False, "mode": "fixture"},
            {"guest": True, "passcode": "m22-legacy-pass", "mode": "fixture"},
            {"guest": True, "passcode": "", "mode": "fixture"},
            {"passcode": "   ", "mode": "fixture"},
        ]
        for body in bad_payloads:
            bad = client.post("/api/v1/sessions", json=body)
            assert bad.status_code == 422, f"Expected 422 for {body!r}, got {bad.status_code}"
            assert bad.json()["detail"]["code"] == "VALIDATION_ERROR"

        # 4. Guest real mode blocked even when public real mode is off
        g_real = client.post("/api/v1/sessions", json={"guest": True, "mode": "real"})
        assert g_real.status_code == 403
        assert g_real.json()["detail"]["code"] == "real_mode_disabled_in_deployment"

    # 5. Guest real mode still blocked when allow_real_mode=True unless allow_guest_real_mode=True
    real_app = create_app(
        settings=_make_settings(tmp_path / "r", allow_real_mode=True, allow_guest_real_mode=False),
        db_path=tmp_path / "r.db",
        fixtures_dir=_FIXTURES_DIR,
        migrations_dir=_MIGRATIONS_DIR,
        register=get_default_register(),
    )
    with TestClient(real_app) as r_client:
        denied = r_client.post("/api/v1/sessions", json={"guest": True, "mode": "real"})
        assert denied.status_code == 403
        assert denied.json()["detail"]["code"] == "guest_real_mode_denied"

    # 6. Disabling guest sessions rejects guest=true with 403 while legacy passcode still works
    disabled_app = _make_app(tmp_path / "d", allow_guest_sessions=False)
    with TestClient(disabled_app) as d_client:
        assert d_client.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"}).status_code == 403
        assert d_client.post("/api/v1/sessions", json={"passcode": "m22-legacy-pass", "mode": "fixture"}).status_code == 201


def test_spoofed_proxy_headers_and_ip_throttling(tmp_path: Path) -> None:
    app_untrusted = _make_app(
        tmp_path / "untrusted",
        session_rate_limit_per_minute=2,
        trusted_proxies=["10.99.0.0/16"],
    )

    async def _run_untrusted() -> None:
        with TestClient(app_untrusted):
            transport = httpx.ASGITransport(app=app_untrusted, client=("198.51.100.44", 55555))
            async with httpx.AsyncClient(transport=transport, base_url="http://app.example") as ac:
                # Spoofing different X-Forwarded-For values from an untrusted peer must NOT bypass the per-IP limit
                r1 = await ac.post("/api/v1/sessions", headers={"X-Forwarded-For": "1.1.1.1"}, json={"guest": True, "mode": "fixture"})
                r2 = await ac.post("/api/v1/sessions", headers={"X-Forwarded-For": "2.2.2.2"}, json={"guest": True, "mode": "fixture"})
                r3 = await ac.post("/api/v1/sessions", headers={"X-Forwarded-For": "3.3.3.3"}, json={"guest": True, "mode": "fixture"})
                assert r1.status_code == 201
                assert r2.status_code == 201
                assert r3.status_code == 429
                assert r3.json()["detail"]["code"] == "rate_limit_exceeded"
                assert r3.json()["detail"]["retryable"] is True

                # Spoofed X-Forwarded-Proto must NOT satisfy Origin scheme check
                r_proto = await ac.post(
                    "/api/v1/sessions",
                    headers={"Origin": "https://app.example", "X-Forwarded-Proto": "https"},
                    json={"guest": True, "mode": "fixture"},
                )
                assert r_proto.status_code == 403
                assert r_proto.json()["detail"]["code"] == "csrf_origin_mismatch"

                # Untrusted Origin rejected before session creation
                r_origin = await ac.post(
                    "/api/v1/sessions",
                    headers={"Origin": "https://evil.example"},
                    json={"guest": True, "mode": "fixture"},
                )
                assert r_origin.status_code == 403
                assert r_origin.json()["detail"]["code"] == "csrf_origin_mismatch"

    asyncio.run(_run_untrusted())

    # Trusted proxy unwraps right-to-left X-Forwarded-For and respects X-Forwarded-Proto for Secure cookies
    app_trusted = _make_app(
        tmp_path / "trusted",
        session_rate_limit_per_minute=1,
        trusted_proxies=["10.0.0.0/8", "*"],
    )

    async def _run_trusted() -> None:
        with TestClient(app_trusted):
            transport = httpx.ASGITransport(app=app_trusted, client=("10.1.2.3", 443))
            async with httpx.AsyncClient(transport=transport, base_url="http://veridesk.example") as ac:
                c1 = await ac.post(
                    "/api/v1/sessions",
                    headers={
                        "X-Forwarded-For": "203.0.113.10, 10.5.6.7",
                        "X-Forwarded-Proto": "https",
                        "Origin": "https://veridesk.example",
                    },
                    json={"guest": True, "mode": "fixture"},
                )
                assert c1.status_code == 201
                assert "Secure" in c1.headers.get("set-cookie", "")

                # Same client through trusted proxy hits 429; second client gets its own bucket
                c1_again = await ac.post(
                    "/api/v1/sessions",
                    headers={"X-Forwarded-For": "203.0.113.10"},
                    json={"guest": True, "mode": "fixture"},
                )
                assert c1_again.status_code == 429

                c2 = await ac.post(
                    "/api/v1/sessions",
                    headers={"X-Forwarded-For": "203.0.113.11"},
                    json={"guest": True, "mode": "fixture"},
                )
                assert c2.status_code == 201

    asyncio.run(_run_trusted())


def test_global_session_limit_and_expiry_cleanup_and_isolation(tmp_path: Path) -> None:
    app = _make_app(
        tmp_path,
        session_rate_limit_per_minute=50,
        max_active_sessions=2,
        guest_session_ttl_seconds=60,
        session_ttl_seconds=120,
    )
    with TestClient(app, base_url="https://veridesk.example") as client_a:
        s1 = client_a.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"})
        assert s1.status_code == 201
        sc = s1.headers.get("set-cookie", "")
        assert "HttpOnly" in sc
        assert "SameSite=strict" in sc
        assert "Secure" in sc
        assert "Path=/" in sc
        assert "Max-Age=60" in sc

        with TestClient(app, base_url="https://veridesk.example") as client_b:
            s2 = client_b.post("/api/v1/sessions", json={"passcode": "m22-legacy-pass", "mode": "fixture"})
            assert s2.status_code == 201

            # Third active session rejected by global active-session cap
            with TestClient(app, base_url="https://veridesk.example") as client_c:
                s3 = client_c.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"})
                assert s3.status_code == 429
                assert s3.json()["detail"]["code"] == "global_session_limit_reached"
                assert s3.json()["detail"]["retryable"] is True

            # Session A creates a run; Session B cannot view it
            r_a = client_a.post(
                "/api/v1/runs",
                headers={"Idempotency-Key": "idem-m22-iso"},
                json={"company_ids": ["FICT_IND_01"], "data_mode": "fixture"},
            )
            assert r_a.status_code == 202
            run_id = r_a.json()["run_id"]
            assert client_b.get(f"/api/v1/runs/{run_id}").status_code == 404

            # Force Session A expiry in SQLite -> Session A gets 401 session_expired, and cap is freed for Session C
            with connect(app.state.db_path) as conn:
                with transaction(conn):
                    conn.execute(
                        "UPDATE sessions SET expires_at = ? WHERE session_id = ?;",
                        ((datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat(), s1.json()["session_id"]),
                    )
            expired_check = client_a.get("/api/v1/companies")
            assert expired_check.status_code == 401
            assert expired_check.json()["detail"]["code"] == "session_expired"

            with TestClient(app, base_url="https://veridesk.example") as client_c2:
                s3_ok = client_c2.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"})
                assert s3_ok.status_code == 201


def test_separate_v2_session_secret_fail_closed_in_production(tmp_path: Path) -> None:
    # Missing v2_session_secret in production fails closed
    with pytest.raises(RuntimeError, match="V2_SESSION_SECRET"):
        create_app(
            settings=Settings(
                _env_file=None,
                environment="production",
                database_path=str(tmp_path / "p1.db"),
                session_secret="legacy-v1-secret-0123456789abcdef",
                v2_session_secret="",
                secure_cookies=True,
            ),
            db_path=tmp_path / "p1.db",
        )

    # Placeholder v2_session_secret or reuse of V1 session_secret fails closed
    for bad_v2 in ("change_me_random_hex_secret", "short", "legacy-v1-secret-0123456789abcdef"):
        with pytest.raises(RuntimeError):
            create_app(
                settings=Settings(
                    _env_file=None,
                    environment="production",
                    database_path=str(tmp_path / "p2.db"),
                    session_secret="legacy-v1-secret-0123456789abcdef",
                    v2_session_secret=bad_v2,
                    secure_cookies=True,
                ),
                db_path=tmp_path / "p2.db",
            )

    # Disabling secure_cookies or wildcard trusted origin in production fails closed
    with pytest.raises(RuntimeError, match="SECURE_COOKIES"):
        create_app(
            settings=Settings(
                _env_file=None,
                environment="production",
                database_path=str(tmp_path / "p3.db"),
                v2_session_secret="separate-v2-prod-secret-0123456789",
                secure_cookies=False,
            ),
            db_path=tmp_path / "p3.db",
        )
    with pytest.raises(RuntimeError, match="Wildcard"):
        create_app(
            settings=Settings(
                _env_file=None,
                environment="production",
                database_path=str(tmp_path / "p4.db"),
                v2_session_secret="separate-v2-prod-secret-0123456789",
                secure_cookies=True,
                trusted_origins=["*"],
            ),
            db_path=tmp_path / "p4.db",
        )

    # secure_cookies=True without any secret fails closed
    with pytest.raises(RuntimeError, match="session secret"):
        create_app(
            settings=Settings(
                _env_file=None,
                database_path=str(tmp_path / "p5.db"),
                secure_cookies=True,
                session_secret="",
                v2_session_secret="",
            ),
            db_path=tmp_path / "p5.db",
        )

    # Distinct v2_session_secret succeeds and is actively used over legacy session_secret
    prod_app = create_app(
        settings=Settings(
            _env_file=None,
            environment="production",
            database_path=str(tmp_path / "p_ok.db"),
            session_secret="legacy-v1-secret-0123456789abcdef",
            v2_session_secret="separate-v2-prod-secret-0123456789",
            demo_passcode="strong-non-placeholder-passcode",
            secure_cookies=True,
            allow_real_mode=False,
        ),
        db_path=tmp_path / "p_ok.db",
        fixtures_dir=_FIXTURES_DIR,
        migrations_dir=_MIGRATIONS_DIR,
    )
    assert prod_app.state.session_secret == "separate-v2-prod-secret-0123456789"
    with TestClient(prod_app, base_url="https://veridesk.example") as client:
        res = client.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"})
        assert res.status_code == 201
        assert "Secure" in res.headers.get("set-cookie", "")

    # Production with empty demo_passcode rejects DEFAULT_LOCAL_PASSCODE fallback and forces Secure cookies even on localhost
    prod_guest_only = create_app(
        settings=Settings(
            _env_file=None,
            environment="production",
            database_path=str(tmp_path / "p_go.db"),
            v2_session_secret="separate-v2-prod-secret-0123456789",
            demo_passcode="",
            secure_cookies=None,
            allow_real_mode=False,
        ),
        db_path=tmp_path / "p_go.db",
        fixtures_dir=_FIXTURES_DIR,
        migrations_dir=_MIGRATIONS_DIR,
    )
    with TestClient(prod_guest_only, base_url="http://localhost:8000") as pg_client:
        bad_default = pg_client.post("/api/v1/sessions", json={"passcode": "promptwaves-demo", "mode": "fixture"})
        assert bad_default.status_code == 401
        ok_guest = pg_client.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"})
        assert ok_guest.status_code == 201
        assert "Secure" in ok_guest.headers.get("set-cookie", "")


def test_all_seven_execution_mode_conflicts_and_legacy_preservation(tmp_path: Path) -> None:
    app = _make_app(
        tmp_path,
        model_mode="live",
        gemini_api_key="dummy-offline-test-key",
        gemini_model="gemini-3.5-flash-lite",
    )
    with TestClient(app) as client:
        assert client.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"}).status_code == 201

        conflict_payloads = [
            # 1. deterministic_only=True with model_mode=live or requested_execution_mode in (live, replay, legacy_mock)
            {"company_ids": ["FICT_IND_01"], "deterministic_only": True, "model_mode": "live"},
            {"company_ids": ["FICT_IND_01"], "deterministic_only": True, "requested_execution_mode": "live"},
            {"company_ids": ["FICT_IND_01"], "deterministic_only": True, "requested_execution_mode": "replay", "replay_run_id": "run_1"},
            {"company_ids": ["FICT_IND_01"], "deterministic_only": True, "requested_execution_mode": "legacy_mock"},
            # 2. requested_execution_mode="live" with mock, deterministic_only, or replay_run_id
            {"company_ids": ["FICT_IND_01"], "requested_execution_mode": "live", "model_mode": "mock"},
            {"company_ids": ["FICT_IND_01"], "requested_execution_mode": "live", "replay_run_id": "run_1"},
            # 3. requested_execution_mode="offline" with live, allow_provider_fallback, or replay_run_id
            {"company_ids": ["FICT_IND_01"], "requested_execution_mode": "offline", "model_mode": "live"},
            {"company_ids": ["FICT_IND_01"], "requested_execution_mode": "offline", "allow_provider_fallback": True},
            {"company_ids": ["FICT_IND_01"], "requested_execution_mode": "offline", "replay_run_id": "run_1"},
            # 4. requested_execution_mode="legacy_mock" with live, deterministic_only, fallback, or replay_run_id
            {"company_ids": ["FICT_IND_01"], "requested_execution_mode": "legacy_mock", "model_mode": "live"},
            {"company_ids": ["FICT_IND_01"], "requested_execution_mode": "legacy_mock", "allow_provider_fallback": True},
            {"company_ids": ["FICT_IND_01"], "requested_execution_mode": "legacy_mock", "replay_run_id": "run_1"},
            # 5. replay without replay_run_id, OR replay_run_id without replay
            {"company_ids": ["FICT_IND_01"], "requested_execution_mode": "replay"},
            {"company_ids": ["FICT_IND_01"], "replay_run_id": "run_1"},
            # 6. allow_provider_fallback=True on implicit non-live modes
            {"company_ids": ["FICT_IND_01"], "model_mode": "mock", "allow_provider_fallback": True},
            {"company_ids": ["FICT_IND_01"], "deterministic_only": True, "allow_provider_fallback": True},
        ]
        for idx, body in enumerate(conflict_payloads):
            res = client.post(
                "/api/v1/runs",
                headers={"Idempotency-Key": f"idem-conflict-{idx}"},
                json=body,
            )
            assert res.status_code == 422, f"Expected 422 for {body!r}, got {res.status_code}: {res.text}"
            assert res.json()["detail"]["code"] == "CONFLICTING_EXECUTION_MODE"

        # Valid legacy deterministic request (model_mode omitted on live app) is preserved!
        ok_det = client.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-legacy-det-ok"},
            json={"company_ids": ["FICT_IND_01"], "data_mode": "fixture", "deterministic_only": True},
        )
        assert ok_det.status_code == 202
        rid = ok_det.json()["run_id"]
        for _ in range(80):
            poll = client.get(f"/api/v1/runs/{rid}").json()
            if poll["status"] in ("queued", "running"):
                assert poll["requested_mode"] == "offline"
                assert poll["actual_mode"] is None
            if poll["status"] == "completed":
                assert poll["requested_mode"] == "offline"
                assert poll["actual_mode"] == "offline"
                exp = client.get(f"/api/v1/runs/{rid}/export").json()
                assert exp["requested_mode"] == "offline"
                assert exp["actual_mode"] == "offline"
                break
            time.sleep(0.05)
        else:
            raise AssertionError("Legacy deterministic run did not complete")

    # Implicit non-live default (settings.model_mode="mock") rejects allow_provider_fallback=True with 422
    mock_default_app = _make_app(tmp_path / "mock_fb", model_mode="mock")
    with TestClient(mock_default_app) as mc:
        assert mc.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"}).status_code == 201
        fb_conflict = mc.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-implicit-mock-fb"},
            json={"company_ids": ["FICT_IND_01"], "allow_provider_fallback": True},
        )
        assert fb_conflict.status_code == 422
        assert fb_conflict.json()["detail"]["code"] == "CONFLICTING_EXECUTION_MODE"

    # 7. data_mode mismatch against active session's mode (both real->fixture and fixture->real)
    real_enabled_app = _make_app(
        tmp_path / "mode7",
        register=get_default_register(),
        allow_real_mode=True,
    )
    with TestClient(real_enabled_app) as rc:
        assert rc.post("/api/v1/sessions", json={"passcode": "m22-legacy-pass", "mode": "real"}).status_code == 201
        mismatch = rc.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-mismatch-fixture-on-real"},
            json={"company_ids": ["FICT_IND_01"], "data_mode": "fixture", "model_mode": "mock"},
        )
        assert mismatch.status_code == 403
        assert mismatch.json()["detail"]["code"] == "session_mode_mismatch"
