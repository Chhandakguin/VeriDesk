"""Tests for canonical hashing, session isolation, atomic commits, and immutability."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import sqlite3

import pytest

from backend.app.policy import get_policy
from backend.app.records import (
    IdempotencyConflictError,
    ImmutabilityError,
    RecordNotFoundError,
    ResearchRepository,
    SessionIsolationError,
    canonical_hash,
    hash_features,
    hash_portfolio_inputs,
    hash_positions,
    hash_shock_payload,
    hash_snapshot,
    run_migrations,
)
from backend.app.schemas.agents import AgentArgument, JudgeThesis
from backend.app.schemas.evidence import ClaimRecord, EvidenceFlags, EvidenceRecord
from backend.app.schemas.forecast import Forecast
from backend.app.schemas.risk import (
    PortfolioSnapshot,
    Position,
    StressResult,
    StressScenarioResult,
)
from backend.app.schemas.runs import ResearchRun, ShockEvent


def _make_repo(tmp_path: Path) -> ResearchRepository:
    db_path = tmp_path / "records.db"
    run_migrations(db_path)
    from backend.app.sources.registry import SourceRightsRegister, SourceRightsEntry, SourcePermissions, get_default_register
    return ResearchRepository(db_path, register=SourceRightsRegister([
        *get_default_register().list_sources(),
        SourceRightsEntry(source_id="src_fixture", provider="synthetic_fixture",
                          permissions=SourcePermissions(retrieval="allowed", storage="allowed",
                                                        excerpts="allowed", derived_output="allowed",
                                                        display="allowed", export="allowed"))
    ]))


def _seed_claim(repo: ResearchRepository, claim_id: str = "claim-1") -> None:
    now = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    repo.upsert_source(
        source_id="src_fixture",
        provider="synthetic_fixture",
        terms_version="v1",
        rights={"display": "allowed", "storage": "allowed"},
        health="healthy",
        checked_at=now,
    )
    ev = EvidenceRecord(
        evidence_id=f"ev-{claim_id}",
        source_id="src_fixture",
        company_id="COMP-ALPHA",
        canonical_locator="fixture://alpha/filing-q2",
        passage_locator="section:revenue:line12",
        permitted_excerpt="Revenue grew 12 percent YoY in Q2.",
        origin_cluster="cluster-alpha-1",
        content_hash="a" * 64,
        observed_at=now,
        published_at=now,
        available_at=now,
        retrieved_at=now,
        rights_version="v1",
        status="verified",
        reason="verified fixture",
        flags=EvidenceFlags(
            authentic=True,
            supported=True,
            relevant=True,
            injection_detected=False,
            rights_retrieval="allowed",
            rights_storage="allowed",
            rights_display="allowed",
            rights_export="allowed",
            rights_model_transfer="allowed",
        ),
    )
    repo.save_evidence(ev)
    claim = ClaimRecord(
        claim_id=claim_id,
        entity_id="COMP-ALPHA",
        claim_type="filing_fact",
        proposition="Q2 revenue grew 12 percent YoY",
        value=Decimal("12"),
        unit="percent",
        period="FY26Q2",
        basis="consolidated",
        support_status="verified",
    )
    repo.save_claim(claim, evidence_ids=[ev.evidence_id])


def _make_run(
    run_id: str = "run-1",
    session_id: str = "sess-1",
    parent_id: str | None = None,
    idempotency_key: str = "idem-1",
) -> ResearchRun:
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    policy_hash = get_policy().policy_hash
    return ResearchRun(
        run_id=run_id,
        session_id=session_id,
        parent_id=parent_id,
        company_ids=["COMP-ALPHA"],
        as_of=date(2026, 12, 9),
        data_mode="fixture",
        model_mode="mock",
        status="queued",
        stage="queued",
        model_id="mock-gemini-2.5-flash",
        prompt_version="p0-v1",
        policy_hash=policy_hash,
        snapshot_hash=hash_snapshot(["claim-1"], ["price-1"]),
        feature_hash=hash_features({"k": 8, "n": 12}),
        portfolio_input_hash=hash_portfolio_inputs(["COMP-ALPHA"], policy_hash),
        created_at=now,
        idempotency_key=idempotency_key,
    )


def _make_bundle_objects(
    run_id: str = "run-1",
    portfolio_id: str = "port-1",
    forecast_id: str = "fc-1",
) -> tuple[list[AgentArgument], JudgeThesis, list[Forecast], PortfolioSnapshot]:
    now = datetime(2026, 12, 9, 12, 5, tzinfo=timezone.utc)
    policy_hash = get_policy().policy_hash

    args = [
        AgentArgument(
            argument_id=f"arg-fund-{run_id}",
            role="fundamental",
            phase="initial",
            stance="support",
            supporting_claim_ids=["claim-1"],
            opposing_claim_ids=[],
            calculation_ids=[],
            inference="Revenue growth supports positive operating leverage.",
            uncertainty=["Margin sustainability"],
            invalidation_conditions=["Gross margin contraction > 200bps"],
            status="valid",
        ),
        AgentArgument(
            argument_id=f"arg-mkt-{run_id}",
            role="market",
            phase="initial",
            stance="mixed",
            supporting_claim_ids=["claim-1"],
            opposing_claim_ids=[],
            calculation_ids=[],
            inference="Sector narrative remains balanced ahead of earnings.",
            uncertainty=["Near-term valuation"],
            invalidation_conditions=["Peer guidance cut"],
            status="valid",
        ),
        AgentArgument(
            argument_id=f"arg-quant-{run_id}",
            role="quantitative",
            phase="initial",
            stance="support",
            supporting_claim_ids=["claim-1"],
            opposing_claim_ids=[],
            calculation_ids=["calc-laplace-1"],
            inference="Historical 20-session outperformance probability is 0.6429.",
            uncertainty=["Sample size of 12 non-overlapping blocks"],
            invalidation_conditions=["Regime shift"],
            status="valid",
        ),
    ]

    forecast = Forecast(
        forecast_id=forecast_id,
        run_id=run_id,
        company_id="COMP-ALPHA",
        event="20-session split-adjusted return > benchmark",
        benchmark_id="BENCH-NIFTY",
        basis="split_adjusted_price_vs_benchmark",
        reference_date=date(2026, 12, 9),
        start_date=date(2026, 12, 10),
        target_date=date(2027, 1, 7),
        committed_at=now,
        p=Decimal("0.642857"),
        k=8,
        n=12,
        method_version="laplace-20d-v1",
        sample_range="2025-11-01..2026-12-08",
        rationale_ids=["claim-1"],
        status="committed",
    )

    thesis = JudgeThesis(
        run_id=run_id,
        conflict_resolutions=["Reconciled valuation caution with positive earnings trend."],
        addressed_challenge_ids=[],
        remaining_disagreement=["Margin durability"],
        thesis_inference="Select computed Laplace forecast based on verified revenue growth.",
        accepted_claim_ids=["claim-1"],
        selected_forecast_id=forecast_id,
        status="valid",
    )

    pos = Position(
        portfolio_id=portfolio_id,
        company_id="COMP-ALPHA",
        quantity=15,
        price_paise=100_000,
        price_evidence_id="ev-claim-1",
        sector="Industrials",
        market_value_paise=1_500_000,
    )
    stress = StressResult(
        budget_max_loss_pct=Decimal("0.08"),
        worst_loss_paise=450_000,
        worst_loss_pct=Decimal("0.045"),
        within_budget=True,
        scenarios=[
            StressScenarioResult(
                scenario_name="largest_holding_30",
                shock_pct=Decimal("-0.30"),
                loss_paise=450_000,
                loss_pct_of_nav=Decimal("0.045"),
                post_shock_nav_paise=9_550_000,
                breached=False,
            )
        ],
    )
    portfolio = PortfolioSnapshot(
        portfolio_id=portfolio_id,
        run_id=run_id,
        prior_portfolio_id=None,
        cash_paise=8_500_000,
        nav_paise=10_000_000,
        peak_paise=10_000_000,
        drawdown=Decimal("0"),
        risk_state="normal",
        fees_paise=1_500,
        policy_hash=policy_hash,
        positions_hash=hash_positions([pos]),
        positions=[pos],
        stress=stress,
        breaches=[],
        valuation_at=now,
        data_mode="fixture",
    )
    return args, thesis, [forecast], portfolio


def test_T_NFR08_01_canonical_hashing_deterministic_and_excludes_volatile_timestamps() -> None:
    h1 = hash_snapshot(["claim-b", "claim-a", "claim-a"], ["p-2", "p-1"])
    h2 = hash_snapshot(["claim-a", "claim-b"], ["p-1", "p-2"])
    assert h1 == h2
    assert len(h1) == 64

    payload_a = {
        "value": Decimal("0.5000"),
        "created_at": "2026-12-09T01:00:00+00:00",
        "retrieved_at": "2026-12-09T01:00:05+00:00",
        "items": {"b", "a"},
    }
    payload_b = {
        "items": {"a", "b"},
        "retrieved_at": "2026-12-10T09:00:00+00:00",
        "created_at": "2026-12-10T08:00:00+00:00",
        "value": Decimal("0.5"),
    }
    assert canonical_hash(payload_a) == canonical_hash(payload_b)

    assert hash_shock_payload("  Rate hike 25bps  ", "  RBI release ") == hash_shock_payload(
        "Rate hike 25bps", "RBI release"
    )


def test_T_E01_01_atomic_bundle_commit_and_retrieval(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    repo.create_session(
        session_id="sess-1",
        auth_token_hash="b" * 64,
        mode="fixture",
        expires_at=now + timedelta(hours=2),
    )
    _seed_claim(repo, "claim-1")

    run = _make_run(run_id="run-1", session_id="sess-1")
    repo.create_run(run, manifest={"fixture": True})
    ev = repo.update_run_stage(
        run_id="run-1",
        session_id="sess-1",
        stage="compliance",
        status="running",
        stage_status="completed",
        sanitized_message="Admitted 1 claim",
    )
    assert ev.sequence == 0

    args, thesis, forecasts, portfolio = _make_bundle_objects("run-1", "port-1", "fc-1")
    repo.commit_validated_bundle(
        session_id="sess-1",
        run_id="run-1",
        terminal_status="completed",
        completed_at=now + timedelta(minutes=1),
        arguments=args,
        thesis=thesis,
        forecasts=forecasts,
        portfolio=portfolio,
        run_claims=[{"claim_id": "claim-1", "admission_status": "verified", "reason": "ok"}],
    )

    bundle = repo.get_run_bundle("run-1", session_id="sess-1")
    assert bundle["run"].status == "completed"
    assert len(bundle["stage_events"]) == 1
    assert len(bundle["arguments"]) == 3
    assert bundle["thesis"] is not None
    assert bundle["thesis"].selected_forecast_id == "fc-1"
    assert len(bundle["forecasts"]) == 1
    assert bundle["portfolio"] is not None
    assert bundle["portfolio"].nav_paise == 10_000_000
    assert len(bundle["portfolio"].positions) == 1
    assert bundle["run_claims"] == [
        {"claim_id": "claim-1", "admission_status": "verified", "reason": "ok"}
    ]


def test_T_E01_02_atomic_commit_rolls_back_all_tables_on_failure(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    repo.create_session(
        session_id="sess-1",
        auth_token_hash="b" * 64,
        mode="fixture",
        expires_at=now + timedelta(hours=2),
    )
    _seed_claim(repo, "claim-1")

    run = _make_run(run_id="run-rollback", session_id="sess-1", idempotency_key="idem-rb")
    repo.create_run(run)

    args, thesis, forecasts, portfolio = _make_bundle_objects(
        "run-rollback", "port-rb", "fc-rb"
    )
    # Trigger a mid-transaction FK failure on positions/run_claims or duplicate argument:
    # Here we pass a nonexistent claim_id in run_claims? Actually run_claims runs first,
    # so let's pass a duplicate argument_id (same role+phase) to fail AFTER run_claims & arguments[0] insert!
    duplicate_arg = args[0].model_copy(update={"argument_id": "arg-dup-2"})
    failing_args = [args[0], duplicate_arg]

    with pytest.raises(sqlite3.IntegrityError):
        repo.commit_validated_bundle(
            session_id="sess-1",
            run_id="run-rollback",
            terminal_status="completed",
            completed_at=now,
            arguments=failing_args,
            thesis=thesis,
            forecasts=forecasts,
            portfolio=portfolio,
            run_claims=[
                {"claim_id": "claim-1", "admission_status": "verified", "reason": "ok"}
            ],
        )

    # Verify full rollback: run is still queued and zero child artifacts were saved.
    persisted_run = repo.get_run("run-rollback", session_id="sess-1")
    assert persisted_run.status == "queued"
    assert repo.get_arguments("run-rollback", session_id="sess-1") == []
    assert repo.get_thesis("run-rollback", session_id="sess-1") is None
    assert repo.get_forecasts("run-rollback", session_id="sess-1") == []
    assert repo.get_portfolio("run-rollback", session_id="sess-1") is None


def test_T_E01_03_immutability_guard_blocks_overwriting_finalized_run(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    repo.create_session(
        session_id="sess-1",
        auth_token_hash="b" * 64,
        mode="fixture",
        expires_at=now + timedelta(hours=2),
    )
    run = _make_run(run_id="run-final", session_id="sess-1", idempotency_key="idem-final")
    repo.create_run(run)

    args, thesis, forecasts, portfolio = _make_bundle_objects(
        "run-final", "port-final", "fc-final"
    )
    repo.commit_validated_bundle(
        session_id="sess-1",
        run_id="run-final",
        terminal_status="completed",
        completed_at=now,
        arguments=args,
        thesis=thesis,
        forecasts=forecasts,
        portfolio=portfolio,
    )

    with pytest.raises(ImmutabilityError):
        repo.update_run_stage(
            run_id="run-final",
            session_id="sess-1",
            stage="judge",
            status="running",
            stage_status="started",
            sanitized_message="Attempted mutation",
        )

    with pytest.raises(ImmutabilityError):
        repo.commit_validated_bundle(
            session_id="sess-1",
            run_id="run-final",
            terminal_status="partial",
            completed_at=now,
        )


def test_T_SEC01_01_session_isolation_rejects_cross_session_reads_and_writes(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    for sid in ("sess-a", "sess-b"):
        repo.create_session(
            session_id=sid,
            auth_token_hash="c" * 64,
            mode="fixture",
            expires_at=now + timedelta(hours=2),
        )

    run_a = _make_run(run_id="run-a", session_id="sess-a", idempotency_key="idem-a")
    repo.create_run(run_a)

    assert len(repo.list_runs("sess-a")) == 1
    assert repo.list_runs("sess-b") == []

    with pytest.raises(SessionIsolationError):
        repo.get_run("run-a", session_id="sess-b")

    with pytest.raises(SessionIsolationError):
        repo.update_run_stage(
            run_id="run-a",
            session_id="sess-b",
            stage="quant",
            status="running",
            stage_status="started",
            sanitized_message="Cross-session hijack",
        )

    with pytest.raises(SessionIsolationError):
        repo.create_run(
            _make_run(
                run_id="run-child-cross",
                session_id="sess-b",
                parent_id="run-a",
                idempotency_key="idem-cross",
            )
        )

    with pytest.raises(RecordNotFoundError):
        repo.get_run("nonexistent-run", session_id="sess-a")


def test_T_E02_01_parent_child_lineage_and_idempotency(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    repo.create_session(
        session_id="sess-1",
        auth_token_hash="d" * 64,
        mode="fixture",
        expires_at=now + timedelta(hours=2),
    )

    parent = _make_run(run_id="run-parent", session_id="sess-1", idempotency_key="idem-p")
    created = repo.create_run(parent)
    same = repo.create_run(parent.model_copy(update={"run_id": "run-parent-ignored"}))
    assert same.run_id == created.run_id

    with pytest.raises(IdempotencyConflictError):
        repo.create_run(
            parent.model_copy(
                update={"run_id": "run-conflict", "company_ids": ["COMP-BETA"]}
            )
        )

    p_args, p_thesis, p_forecasts, p_port = _make_bundle_objects(
        "run-parent", "port-parent", "fc-parent"
    )
    repo.commit_validated_bundle(
        session_id="sess-1",
        run_id="run-parent",
        terminal_status="completed",
        completed_at=now,
        arguments=p_args,
        thesis=p_thesis,
        forecasts=p_forecasts,
        portfolio=p_port,
    )

    child = _make_run(
        run_id="run-child",
        session_id="sess-1",
        parent_id="run-parent",
        idempotency_key="idem-c",
    )
    repo.create_run(child)

    c_args, c_thesis, c_forecasts, c_port = _make_bundle_objects(
        "run-child", "port-child", "fc-child"
    )
    shock = ShockEvent(
        shock_id="shock-1",
        session_id="sess-1",
        parent_run_id="run-parent",
        child_run_id="run-child",
        item_hash=hash_shock_payload("Unverified rumor"),
        permitted_payload="Unverified rumor",
        source_hint="social",
        mode="controlled",
        classification="unverified_rejected",
        comparable=True,
    )
    repo.commit_validated_bundle(
        session_id="sess-1",
        run_id="run-child",
        terminal_status="completed",
        completed_at=now + timedelta(minutes=2),
        arguments=c_args,
        thesis=c_thesis,
        forecasts=c_forecasts,
        portfolio=c_port,
        shock=shock,
    )

    children = repo.get_run_children("run-parent", session_id="sess-1")
    assert [c.run_id for c in children] == ["run-child"]

    loaded_shock = repo.get_shock_by_child_run("run-child", session_id="sess-1")
    assert loaded_shock is not None
    assert loaded_shock.parent_run_id == "run-parent"
    assert loaded_shock.comparable is True

    # Parent remains completely unchanged.
    parent_bundle = repo.get_run_bundle("run-parent", session_id="sess-1")
    assert parent_bundle["thesis"] is not None
    assert parent_bundle["thesis"].selected_forecast_id == "fc-parent"
    assert parent_bundle["shock"] is None
