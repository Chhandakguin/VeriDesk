"""Targeted release stabilization tests for TASK 023 / 025 (F8, F9, deployment gate, Render config)."""

from __future__ import annotations

import threading
import time
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.orchestration import worker as worker_mod
from backend.app.orchestration.worker import BoundedRunWorker, QueuedJob
from backend.app.records.db import run_migrations
from backend.app.records.repository import ResearchRepository
from backend.app.schemas.runs import ResearchRun

REPO_ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = REPO_ROOT / "backend" / "migrations"
FIXTURES_DIR = REPO_ROOT / "fixtures"


def _make_settings(db_path: Path, *, allow_real_mode: bool = True, data_mode: str = "fixture") -> Settings:
    return Settings(
        data_mode=data_mode,
        allow_real_mode=allow_real_mode,
        model_mode="mock",
        database_path=str(db_path),
        demo_passcode="test-passcode",
        session_secret="test-session-secret-0123456789abcdef",
        secure_cookies=False,
        trusted_origins=[],
    )


def _create_queued_run(repo: ResearchRepository, *, run_id: str, session_id: str) -> None:
    repo.create_run(
        ResearchRun(
            run_id=run_id,
            session_id=session_id,
            company_ids=["FICT_FIN_01"],
            as_of=date(2026, 3, 27),
            data_mode="fixture",
            model_mode="mock",
            status="queued",
            stage="queued",
            model_id="mock-deterministic-v1",
            prompt_version="v1",
            policy_hash="0" * 64,
            snapshot_hash="0" * 64,
            feature_hash="0" * 64,
            portfolio_input_hash="0" * 64,
            created_at=datetime.now(timezone.utc),
            idempotency_key=f"idem_{run_id}",
        )
    )


def test_f8_worker_survives_uncaught_exception_and_processes_next_job(tmp_path: Path, monkeypatch) -> None:
    """F8: An unexpected exception (even if error persistence also fails) must not kill the worker thread."""
    db_path = tmp_path / "f8_worker.db"
    run_migrations(db_path, MIGRATIONS_DIR)
    repo = ResearchRepository(db_path)
    repo.create_session(
        session_id="sess_f8",
        auth_token_hash="hash_f8",
        mode="fixture",
        expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
    )
    _create_queued_run(repo, run_id="run_fail_1", session_id="sess_f8")
    _create_queued_run(repo, run_id="run_fail_2", session_id="sess_f8")
    _create_queued_run(repo, run_id="run_ok_3", session_id="sess_f8")

    second_done = threading.Event()
    executed: list[str] = []

    def fake_execute(**kwargs):
        rid = kwargs["run_id"]
        executed.append(rid)
        if rid == "run_fail_1":
            raise RuntimeError("simulated unexpected pipeline crash")
        if rid == "run_fail_2":
            # Force fallback persistence to fail too by using an unknown session on the job
            raise RuntimeError("simulated double crash")
        second_done.set()

    monkeypatch.setattr(worker_mod, "execute_research_run", fake_execute)

    settings = _make_settings(db_path)
    worker = BoundedRunWorker(db_path=db_path, settings=settings, fixtures_dir=FIXTURES_DIR)
    worker.start()
    try:
        worker.enqueue(
            QueuedJob(
                run_id="run_fail_1",
                session_id="sess_f8",
                company_id="FICT_FIN_01",
                as_of=datetime(2026, 3, 27, tzinfo=timezone.utc),
                data_mode="fixture",
                model_mode="mock",
            )
        )
        worker.enqueue(
            QueuedJob(
                run_id="run_fail_2",
                session_id="sess_missing_for_double_fault",
                company_id="FICT_FIN_01",
                as_of=datetime(2026, 3, 27, tzinfo=timezone.utc),
                data_mode="fixture",
                model_mode="mock",
            )
        )
        worker.enqueue(
            QueuedJob(
                run_id="run_ok_3",
                session_id="sess_f8",
                company_id="FICT_FIN_01",
                as_of=datetime(2026, 3, 27, tzinfo=timezone.utc),
                data_mode="fixture",
                model_mode="mock",
            )
        )
        assert second_done.wait(timeout=5.0), "Worker thread died after unhandled exception"
        # Wait briefly for queue.task_done() and active_run_id reset
        deadline = time.time() + 2.0
        while worker.active_run_id() is not None and time.time() < deadline:
            time.sleep(0.02)

        assert executed == ["run_fail_1", "run_fail_2", "run_ok_3"]
        assert worker._thread is not None and worker._thread.is_alive()
        failed_run = repo.get_run("run_fail_1", session_id="sess_f8")
        assert failed_run.status == "failed"
        assert failed_run.stage == "failed"
    finally:
        worker.shutdown()


def test_f9_get_run_bundle_reads_in_single_connection_transaction(tmp_path: Path, monkeypatch) -> None:
    """F9: get_run_bundle must open exactly one SQLite connection and read inside a single transaction."""
    db_path = tmp_path / "f9_bundle.db"
    run_migrations(db_path, MIGRATIONS_DIR)
    repo = ResearchRepository(db_path)
    repo.create_session(
        session_id="sess_f9",
        auth_token_hash="hash_f9",
        mode="fixture",
        expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
    )
    _create_queued_run(repo, run_id="run_f9", session_id="sess_f9")

    connect_count = 0
    orig_connect = repo._connect

    def counting_connect():
        nonlocal connect_count
        connect_count += 1
        return orig_connect()

    monkeypatch.setattr(repo, "_connect", counting_connect)
    bundle = repo.get_run_bundle("run_f9", session_id="sess_f9")
    assert connect_count == 1
    assert bundle["run"].run_id == "run_f9"
    assert bundle["stage_events"] == []
    assert bundle["arguments"] == []
    assert bundle["thesis"] is None
    assert bundle["forecasts"] == []
    assert bundle["portfolio"] is None
    assert bundle["shock"] is None


def test_deployment_gate_blocks_real_mode_when_disabled(tmp_path: Path) -> None:
    """Source-rights deployment gate: ALLOW_REAL_MODE=false disables real mode while preserving fixture mode."""
    db_path = tmp_path / "gate.db"
    app = create_app(
        settings=_make_settings(db_path, allow_real_mode=False, data_mode="fixture"),
        fixtures_dir=FIXTURES_DIR,
        migrations_dir=MIGRATIONS_DIR,
    )
    with TestClient(app) as client:
        readiness = client.get("/api/v1/readiness")
        assert readiness.status_code == 200
        body = readiness.json()
        assert body["ready"] is True
        assert body["real_mode_available"] is False

        # Real-mode session must be rejected fail-closed
        real_sess = client.post(
            "/api/v1/sessions",
            json={"passcode": "test-passcode", "mode": "real"},
        )
        assert real_sess.status_code == 403
        assert real_sess.json()["detail"]["code"] == "real_mode_disabled_in_deployment"

        # Fixture-mode session succeeds
        fix_sess = client.post(
            "/api/v1/sessions",
            json={"passcode": "test-passcode", "mode": "fixture"},
        )
        assert fix_sess.status_code == 201

        # Real-mode run attempt also fails closed with deployment policy error
        real_run = client.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem_gate_real_1"},
            json={"company_ids": ["ICICIBANK"], "data_mode": "real", "model_mode": "mock"},
        )
        assert real_run.status_code == 403
        assert real_run.json()["detail"]["code"] == "real_mode_disabled_in_deployment"


def test_render_yaml_and_requirements_lock_deployment_hygiene() -> None:
    """Verify render.yaml safe public-hosting defaults and UTF-8 requirements.lock encoding."""
    render_yaml = (REPO_ROOT / "render.yaml").read_text(encoding="utf-8")
    assert "plan: free" in render_yaml
    assert "--host 0.0.0.0" in render_yaml
    assert "--port $PORT" in render_yaml
    assert "--workers 1" in render_yaml
    assert "healthCheckPath: /api/v1/health" in render_yaml
    assert 'value: "false"' in render_yaml  # ALLOW_REAL_MODE=false
    assert 'value: "true"' in render_yaml   # SECURE_COOKIES=true
    assert "TRUSTED_ORIGINS" in render_yaml
    non_comment_lines = "\n".join(line for line in render_yaml.splitlines() if not line.lstrip().startswith("#"))
    assert '"*"' not in non_comment_lines and "'*'" not in non_comment_lines

    raw_lock = (REPO_ROOT / "requirements.lock").read_bytes()
    assert not raw_lock.startswith(b"\xff\xfe"), "requirements.lock must not be UTF-16LE"
    lock_text = raw_lock.decode("utf-8")
    assert "fastapi==" in lock_text
    assert "uvicorn==" in lock_text
