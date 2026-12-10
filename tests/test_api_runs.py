"""Offline FastAPI /api/v1 integration and failure-path tests (TASK 013)."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.orchestration.budget import ApplicationBudgetGate

_REPO_ROOT = Path(__file__).resolve().parent.parent
_FIXTURES_DIR = _REPO_ROOT / "fixtures"
_MIGRATIONS_DIR = _REPO_ROOT / "backend" / "migrations"


def _make_client(tmp_path: Path, *, budget_gate: ApplicationBudgetGate | None = None, model_mode: str = "mock") -> TestClient:
    settings = Settings(
        _env_file=None,
        data_mode="fixture",
        model_mode=model_mode,  # type: ignore[arg-type]
        database_path=str(tmp_path / "api.db"),
        demo_passcode="test-passcode",
        session_secret="test-session-secret-0123456789",
    )
    app = create_app(
        settings=settings,
        db_path=tmp_path / "api.db",
        fixtures_dir=_FIXTURES_DIR,
        migrations_dir=_MIGRATIONS_DIR,
        budget_gate=budget_gate,
    )
    return TestClient(app)


def _login(client: TestClient) -> str:
    res = client.post("/api/v1/sessions", json={"passcode": "test-passcode", "mode": "fixture"})
    assert res.status_code == 201
    return res.json()["session_id"]


def _poll_until_terminal(client: TestClient, run_id: str, timeout_s: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        res = client.get(f"/api/v1/runs/{run_id}")
        assert res.status_code == 200
        body = res.json()
        if body["status"] in ("completed", "partial", "failed"):
            return body
        time.sleep(0.05)
    raise AssertionError(f"Run {run_id} did not reach terminal state within {timeout_s}s")


def test_T_NFR07_04_api_full_mock_run_evidence_and_export(tmp_path: Path) -> None:
    """Full API flow: health, readiness, session, companies, run, poll, evidence, export."""
    with _make_client(tmp_path) as client:
        assert client.get("/api/v1/health").status_code == 200
        readiness = client.get("/api/v1/readiness")
        assert readiness.status_code == 200
        assert readiness.json()["ready"] is True

        _login(client)
        companies = client.get("/api/v1/companies")
        assert companies.status_code == 200
        assert len(companies.json()["companies"]) == 3

        create_res = client.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-full-01"},
            json={"company_ids": ["FICT_IND_01"], "data_mode": "fixture", "model_mode": "mock"},
        )
        assert create_res.status_code == 202
        run_id = create_res.json()["run_id"]

        final_run = _poll_until_terminal(client, run_id)
        assert final_run["status"] == "completed"
        assert final_run["company_ids"] == ["FICT_IND_01"]
        assert final_run["policy"]["max_position_pct"] == 0.2
        assert final_run["policy"]["max_sector_pct"] == 0.35
        assert final_run["policy"]["min_cash_pct"] == 0.2
        assert final_run["policy"]["target_position_pct"] == 0.15
        assert final_run["policy"]["eligibility_min_p"] == 0.55
        assert final_run["policy"]["fee_bps"] == 10
        assert final_run["policy"]["stress_max_loss_pct"] == 0.08
        assert final_run["policy"]["drawdown_latch_pct"] == 0.1
        assert len(final_run["policy"]["policy_hash"]) == 64
        assert final_run["mode"]["model_mode"] == "mock"
        assert len(final_run["arguments"]) == 3
        assert len(final_run["manifest"]["challenges"]) == 3
        assert final_run["thesis"] is not None
        assert final_run["forecasts"][0]["n"] >= 12
        assert final_run["portfolio"] is not None

        ev_list = client.get(f"/api/v1/runs/{run_id}/evidence")
        assert ev_list.status_code == 200
        decisions = ev_list.json()["decisions"]
        assert len(decisions) > 0
        run_claims = ev_list.json()["run_claims"]
        if run_claims:
            assert "proposition" in run_claims[0]
            assert "entity_id" in run_claims[0]
        ev_id = decisions[0]["evidence_id"]

        ev_detail = client.get(f"/api/v1/runs/{run_id}/evidence/{ev_id}")
        assert ev_detail.status_code == 200
        assert ev_detail.json()["evidence_id"] == ev_id

        export_res = client.get(f"/api/v1/runs/{run_id}/export")
        assert export_res.status_code == 200
        assert export_res.json()["schema_version"] == "1.0"
        assert export_res.json()["run_id"] == run_id


def test_T_SEC01_04_idempotency_conflict_cross_session_and_invalid_company(tmp_path: Path) -> None:
    """Verify idempotency replay/409, cross-session 404 isolation, and invalid company 404."""
    with _make_client(tmp_path) as client_a:
        _login(client_a)
        r1 = client_a.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-dup"},
            json={"company_ids": ["FICT_IND_01"], "data_mode": "fixture", "model_mode": "mock"},
        )
        assert r1.status_code == 202
        run_id = r1.json()["run_id"]

        # Same key + same body -> same run_id
        r_same = client_a.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-dup"},
            json={"company_ids": ["FICT_IND_01"], "data_mode": "fixture", "model_mode": "mock"},
        )
        assert r_same.status_code == 202
        assert r_same.json()["run_id"] == run_id

        # Same key + different body -> 409
        r_conflict = client_a.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-dup"},
            json={"company_ids": ["FICT_FIN_01"], "data_mode": "fixture", "model_mode": "mock"},
        )
        assert r_conflict.status_code == 409

        # Invalid company -> 404
        r_bad_co = client_a.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-bad-co"},
            json={"company_ids": ["NON_EXISTENT_CO"], "data_mode": "fixture", "model_mode": "mock"},
        )
        assert r_bad_co.status_code == 404

        _poll_until_terminal(client_a, run_id)

        # Second session cannot access Session A's run, evidence, or export
        with TestClient(client_a.app) as client_b:
            _login(client_b)
            assert client_b.get(f"/api/v1/runs/{run_id}").status_code == 404
            assert client_b.get(f"/api/v1/runs/{run_id}/evidence").status_code == 404
            assert client_b.get(f"/api/v1/runs/{run_id}/export").status_code == 404


def test_T_NFR06_09_budget_and_queue_exhaustion_return_429(tmp_path: Path) -> None:
    """Budget ceiling exhaustion returns 429; missing Idempotency-Key returns 400."""
    tight_gate = ApplicationBudgetGate(max_rpm=4, max_input_tpm=200_000, max_rpd=400)
    settings = Settings(
        _env_file=None,
        data_mode="fixture",
        model_mode="live",
        gemini_api_key="dummy-key-offline-test",
        gemini_model="gemini-3.5-flash-lite",
        database_path=str(tmp_path / "budget.db"),
        demo_passcode="test-passcode",
        session_secret="test-secret-0123456789",
    )
    app = create_app(
        settings=settings,
        db_path=tmp_path / "budget.db",
        fixtures_dir=_FIXTURES_DIR,
        migrations_dir=_MIGRATIONS_DIR,
        budget_gate=tight_gate,
    )
    with TestClient(app) as client:
        _login(client)
        no_idem = client.post("/api/v1/runs", json={"company_ids": ["FICT_IND_01"]})
        assert no_idem.status_code == 400

        res = client.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-budget"},
            json={"company_ids": ["FICT_IND_01"], "data_mode": "fixture", "model_mode": "live"},
        )
        assert res.status_code == 429
