"""Offline end-to-end pipeline and failure-path tests (TASK 013)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.app.agents.adapter import ModelAdapterError, ModelCallResult, MockModelAdapter
from backend.app.config import Settings
from backend.app.orchestration.budget import (
    ApplicationBudgetGate,
    BudgetExhaustedError,
)
from backend.app.orchestration.pipeline import execute_research_run
from backend.app.orchestration.worker import recover_unfinished_runs
from backend.app.records.db import run_migrations
from backend.app.records.repository import ResearchRepository
from backend.app.schemas.runs import ResearchRun
from backend.app.sources.registry import get_default_register

_REPO_ROOT = Path(__file__).resolve().parent.parent
_FIXTURES_DIR = _REPO_ROOT / "fixtures"
_MIGRATIONS_DIR = _REPO_ROOT / "backend" / "migrations"


def _setup_repo_and_run(tmp_path: Path, *, run_id: str, company_id: str = "FICT_IND_01", as_of: datetime | None = None) -> tuple[ResearchRepository, str, datetime]:
    db_path = tmp_path / "e2e.db"
    run_migrations(db_path, _MIGRATIONS_DIR)
    repo = ResearchRepository(db_path)
    session_id = "sess_e2e_01"
    repo.create_session(
        session_id=session_id,
        auth_token_hash="hash_e2e_01",
        mode="fixture",
        expires_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
    )
    resolved_as_of = as_of or datetime(2026, 12, 4, 15, 30, tzinfo=timezone.utc)
    repo.create_run(
        ResearchRun(
            run_id=run_id,
            session_id=session_id,
            company_ids=[company_id],
            as_of=resolved_as_of.date(),
            data_mode="fixture",
            model_mode="mock",
            status="queued",
            stage="queued",
            model_id="mock-deterministic-v1",
            prompt_version="v1",
            policy_hash="a" * 64,
            snapshot_hash="0" * 64,
            feature_hash="0" * 64,
            portfolio_input_hash="0" * 64,
            created_at=datetime.now(timezone.utc),
            idempotency_key=f"idem_{run_id}",
        )
    )
    return repo, session_id, resolved_as_of


def test_T_NFR09_01_e2e_mock_pipeline_complete(tmp_path: Path) -> None:
    """Full fictional-fixture pipeline executes 7 calls, risk, and atomic commit."""
    repo, session_id, as_of = _setup_repo_and_run(tmp_path, run_id="run_e2e_ok")
    settings = Settings(_env_file=None, data_mode="fixture", model_mode="mock")
    result = execute_research_run(
        repo=repo,
        run_id="run_e2e_ok",
        session_id=session_id,
        company_id="FICT_IND_01",
        as_of=as_of,
        data_mode="fixture",
        model_mode="mock",
        settings=settings,
        fixtures_dir=_FIXTURES_DIR,
    )
    assert result["status"] == "completed"
    assert result["usage"]["model_mode"] == "mock"
    assert result["usage"]["calls_dispatched"] == 7

    bundle = repo.get_run_bundle("run_e2e_ok", session_id=session_id)
    assert bundle["run"].status == "completed"
    assert len(bundle["arguments"]) == 3
    assert len(bundle["manifest"]["challenges"]) == 3
    assert bundle["thesis"] is not None
    assert len(bundle["forecasts"]) == 1
    assert "20 trading sessions" in bundle["forecasts"][0].event
    assert bundle["forecasts"][0].n >= 12
    assert bundle["portfolio"] is not None
    assert bundle["portfolio"].nav_paise <= 10_000_000


def test_T_DC01_06_unauthorized_source_fails_pipeline(tmp_path: Path) -> None:
    """Default-deny SourceRightsRegister blocks ingestion when fixture rights are denied."""
    repo, session_id, as_of = _setup_repo_and_run(tmp_path, run_id="run_unauth_src")
    settings = Settings(_env_file=None, data_mode="fixture", model_mode="mock")
    default_reg = get_default_register()
    fict = default_reg.get("fictional_fixture")
    assert fict is not None
    denied_fict = fict.model_copy(update={"permissions": fict.permissions.model_copy(update={"retrieval": "denied"})})
    denied_reg = type(default_reg)([denied_fict if e.source_id == "fictional_fixture" else e for e in default_reg.list_sources()])
    result = execute_research_run(
        repo=repo,
        run_id="run_unauth_src",
        session_id=session_id,
        company_id="FICT_IND_01",
        as_of=as_of,
        data_mode="fixture",
        model_mode="mock",
        settings=settings,
        fixtures_dir=_FIXTURES_DIR,
        register=denied_reg,
    )
    assert result["status"] == "failed"
    bundle = repo.get_run_bundle("run_unauth_src", session_id=session_id)
    assert bundle["portfolio"] is None


def test_T_FR05_11_insufficient_history_abstains_forecast_and_withholds_risk(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """Short price history (< 241 closes) yields abstained forecast and zero equity allocation."""
    import backend.app.orchestration.pipeline as pl
    from backend.app.sources.import_csv import load_fixture_bundle

    full_bundle = load_fixture_bundle(_FIXTURES_DIR)
    short_bars = [b for b in full_bundle.prices.bars if b.instrument_id == "FICT_IND_01"][:60]
    short_prices = full_bundle.prices.model_copy(update={"bars": short_bars})
    short_bundle = full_bundle.model_copy(update={"prices": short_prices})
    monkeypatch.setattr(pl, "load_fixture_bundle", lambda *args, **kwargs: short_bundle)

    repo, session_id, as_of = _setup_repo_and_run(tmp_path, run_id="run_short_hist")
    settings = Settings(_env_file=None, data_mode="fixture", model_mode="mock")
    result = execute_research_run(
        repo=repo,
        run_id="run_short_hist",
        session_id=session_id,
        company_id="FICT_IND_01",
        as_of=as_of,
        data_mode="fixture",
        model_mode="mock",
        settings=settings,
        fixtures_dir=_FIXTURES_DIR,
    )
    assert result["status"] == "completed"
    bundle = repo.get_run_bundle("run_short_hist", session_id=session_id)
    assert bundle["forecasts"][0].status == "abstained"
    assert bundle["forecasts"][0].p is None
    assert bundle["portfolio"].positions == []


def test_T_NFR09_05_invalid_model_output_and_retry_exhaustion_yields_partial(tmp_path: Path) -> None:
    """Invalid model output exhausting the 1-retry cap marks run partial and withholds allocation."""

    class BadAdapter(MockModelAdapter):
        def __init__(self) -> None:
            super().__init__()
            self.call_log: list[tuple[str | None, str | None]] = []

        def generate_structured(
            self,
            prompt: str,
            schema_cls: type[Any],
            *,
            system_instruction: str | None = None,
            context: dict[str, Any] | None = None,
        ) -> ModelCallResult[Any]:
            role_input = (context or {}).get("role_input")
            role = getattr(role_input, "role", None)
            phase = (
                "initial"
                if schema_cls.__name__ == "AgentArgument"
                else "challenge"
                if schema_cls.__name__ == "Challenge"
                else "adjudication"
            )
            self.call_log.append((role, phase))
            if role == "market" and phase == "initial":
                raise ModelAdapterError(
                    category="validation_failure",
                    message="Malformed JSON from model",
                    retryable=True,
                )
            return super().generate_structured(
                prompt,
                schema_cls,
                system_instruction=system_instruction,
                context=context,
            )

    bad_adapter = BadAdapter()
    repo, session_id, as_of = _setup_repo_and_run(tmp_path, run_id="run_bad_model")
    settings = Settings(_env_file=None, data_mode="fixture", model_mode="mock")
    result = execute_research_run(
        repo=repo,
        run_id="run_bad_model",
        session_id=session_id,
        company_id="FICT_IND_01",
        as_of=as_of,
        data_mode="fixture",
        model_mode="mock",
        settings=settings,
        fixtures_dir=_FIXTURES_DIR,
        adapter_override=bad_adapter,
    )
    assert result["status"] == "partial"
    assert result["outcome"] == "partial"
    assert len(bad_adapter.call_log) == 4
    assert bad_adapter.call_log == [
        ("fundamental", "initial"),
        ("market", "initial"),
        ("market", "initial"),
        ("quantitative", "initial"),
    ]
    assert result["manifest"]["committee_calls"] == 4
    assert result["manifest"]["committee_retries_used"] == 1
    assert result["usage"]["calls_dispatched"] == 4
    assert result["usage"]["retries_used"] == 1
    committee_errors = result["manifest"]["committee_errors"]
    assert len(committee_errors) == 2
    assert all(err["category"] == "validation_failure" for err in committee_errors)

    bundle = repo.get_run_bundle("run_bad_model", session_id=session_id)
    assert bundle["run"].error is not None
    assert bundle["run"].error.code == "validation_failure"
    assert bundle["portfolio"] is not None
    assert bundle["portfolio"].positions == []
    assert bundle["portfolio"].risk_state == "vetoed"


def test_T_E01_04_db_failure_before_commit_marks_failed_with_no_partial_commit(tmp_path: Path) -> None:
    """Failure before atomic commit leaves thesis/portfolio uncommitted and marks run failed."""
    repo, session_id, as_of = _setup_repo_and_run(tmp_path, run_id="run_db_fail")
    settings = Settings(_env_file=None, data_mode="fixture", model_mode="mock")
    result = execute_research_run(
        repo=repo,
        run_id="run_db_fail",
        session_id=session_id,
        company_id="FICT_IND_01",
        as_of=as_of,
        data_mode="fixture",
        model_mode="mock",
        settings=settings,
        fixtures_dir=_FIXTURES_DIR,
        fail_before_commit=True,
    )
    assert result["status"] == "failed"
    bundle = repo.get_run_bundle("run_db_fail", session_id=session_id)
    assert bundle["thesis"] is None
    assert bundle["portfolio"] is None


def test_T_NFR06_08_budget_gate_enforces_conservative_ceilings() -> None:
    """ApplicationBudgetGate enforces 12 RPM, 200k TPM, and 400 RPD ceilings."""
    gate = ApplicationBudgetGate(max_rpm=12, max_input_tpm=200_000, max_rpd=400)
    gate.check_and_reserve_run(planned_calls=8, estimated_input_tokens=20_000)
    try:
        gate.check_and_reserve_run(planned_calls=8, estimated_input_tokens=20_000)
        assert False, "Expected BudgetExhaustedError for RPM > 12"
    except BudgetExhaustedError as exc:
        assert exc.code == "rpm_ceiling_exhausted"


def test_T_NFR09_06_startup_recovery_marks_unfinished_runs_partial(tmp_path: Path) -> None:
    """recover_unfinished_runs marks leftover queued/running runs as partial on startup."""
    repo, session_id, _ = _setup_repo_and_run(tmp_path, run_id="run_crashed")
    recovered = recover_unfinished_runs(tmp_path / "e2e.db")
    assert recovered == 1
    bundle = repo.get_run_bundle("run_crashed", session_id=session_id)
    assert bundle["run"].status == "partial"
