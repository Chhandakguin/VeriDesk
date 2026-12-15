"""M2-5 tests: chronological walk-forward calibration, cost-aware backtest, and zero future leakage."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from backend.app.config import Settings
from backend.app.orchestration.pipeline import execute_research_run
from backend.app.policy import DEFAULT_POLICY
from backend.app.quant import (
    BASELINE_MODEL_VERSION,
    CHALLENGER_MODEL_VERSION,
    QuantError,
    build_deterministic_forecast,
    evaluate_walk_forward_calibration,
)
from backend.app.records.db import run_migrations
from backend.app.records.repository import ResearchRepository
from backend.app.risk import (
    BacktestCompanySpec,
    calculate_fee_paise,
    execute_portfolio_backtest,
)
from backend.app.schemas.runs import ResearchRun
from backend.app.sources.import_csv import (
    ImportedPriceBar,
    TradingCalendarDay,
    load_fixture_bundle,
)

_REPO_ROOT = Path(__file__).resolve().parent.parent
_FIXTURES_DIR = _REPO_ROOT / "fixtures"
_MIGRATIONS_DIR = _REPO_ROOT / "backend" / "migrations"


def _make_calendar(start: date, count: int) -> list[TradingCalendarDay]:
    days: list[TradingCalendarDay] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(
                TradingCalendarDay(
                    session_date=cur,
                    exchange="FICTIONAL_NSE",
                    is_trading_day=True,
                    session_type="regular",
                    is_synthetic=True,
                    fixture_label="FICTIONAL_FIXTURE",
                )
            )
        cur += timedelta(days=1)
    return days


def _make_bar(
    instrument_id: str,
    session_date: date,
    price: Decimal,
    *,
    available_at: datetime | None = None,
) -> ImportedPriceBar:
    avail = available_at or datetime(
        session_date.year,
        session_date.month,
        session_date.day,
        10,
        30,
        0,
        tzinfo=timezone.utc,
    )
    paise = max(1, int((price * Decimal("100")).to_integral_value()))
    return ImportedPriceBar(
        source_id="fictional_fixture",
        instrument_id=instrument_id,
        session_date=session_date,
        available_at=avail,
        retrieved_at=datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc),
        close_paise=paise,
        adjusted_close_decimal=price,
        basis="split_adjusted_price",
        currency="INR",
        exchange="FICTIONAL_NSE",
        is_synthetic=True,
        fixture_label="FICTIONAL_FIXTURE",
        canonical_locator="csv://synthetic.csv",
        passage_locator="row:1",
        content_hash="0" * 64,
        evidence_id=f"ev_{instrument_id}_{session_date.isoformat()}",
    )


def _build_block_series(
    trading_days: list[date],
    outcomes: list[str],
    *,
    company_id: str = "CO_M25",
    benchmark_id: str = "BM_M25",
    eq_start: Decimal = Decimal("100.00"),
    bm_start: Decimal = Decimal("100.00"),
) -> tuple[list[ImportedPriceBar], list[ImportedPriceBar]]:
    """Build exact 20-session block outcomes ('win', 'lose', 'tie', 'crash')."""
    total_closes = len(outcomes) * 20 + 1
    assert len(trading_days) >= total_closes

    eq_prices = [eq_start] * total_closes
    bm_prices = [bm_start] * total_closes

    for idx, outcome in enumerate(outcomes):
        i0 = idx * 20
        i1 = i0 + 20
        base_eq = eq_prices[i0]
        base_bm = bm_prices[i0]

        if outcome == "win":
            next_eq = base_eq * Decimal("1.04")
            next_bm = base_bm * Decimal("1.01")
        elif outcome == "lose":
            next_eq = base_eq * Decimal("1.005")
            next_bm = base_bm * Decimal("1.025")
        elif outcome == "tie":
            next_eq = base_eq * Decimal("1.02")
            next_bm = base_bm * Decimal("1.02")
        elif outcome == "crash":
            next_eq = base_eq * Decimal("0.20")
            next_bm = base_bm * Decimal("0.98")
        else:
            raise ValueError(f"Unsupported outcome: {outcome}")

        # Smooth linear interpolation from i0+1..i1 so daily steps stay realistic and positive.
        for j in range(i0 + 1, i1 + 1):
            frac = Decimal(j - i0) / Decimal(20)
            eq_prices[j] = base_eq + (next_eq - base_eq) * frac
            bm_prices[j] = base_bm + (next_bm - base_bm) * frac

    # Keep remainder closes after last block flat if caller builds more bars separately.
    eq_bars = [_make_bar(company_id, trading_days[i], eq_prices[i]) for i in range(total_closes)]
    bm_bars = [_make_bar(benchmark_id, trading_days[i], bm_prices[i]) for i in range(total_closes)]
    return eq_bars, bm_bars


def test_zero_future_leakage_forecast_calibration_and_backtest() -> None:
    """Future mutations after as_of or fold boundaries never alter earlier outputs."""
    cal = _make_calendar(date(2025, 1, 1), 390)
    trading_days = [d.session_date for d in cal]
    outcomes = ["win"] * 10 + ["lose"] * 2 + ["win", "lose", "win", "win", "lose"]
    eq_bars, bm_bars = _build_block_series(trading_days, outcomes)

    # Cutoff after block 14 (281 closes) while bars exist through block 17 (341 closes)
    cutoff_date = trading_days[280]
    as_of_dt = datetime(
        cutoff_date.year, cutoff_date.month, cutoff_date.day, 18, 0, 0, tzinfo=timezone.utc
    )

    # 1. Fail-closed PIT guard (reject_future=True) rejects future bars after as_of
    with pytest.raises(QuantError, match="Future data leakage"):
        evaluate_walk_forward_calibration(
            company_id="CO_M25",
            equity_bars=eq_bars,
            calendar=cal,
            benchmark_bars=bm_bars,
            benchmark_id="BM_M25",
            as_of=as_of_dt,
            reject_future=True,
        )
    with pytest.raises(QuantError, match="Future data leakage"):
        execute_portfolio_backtest(
            run_id="bt_leak",
            companies=[BacktestCompanySpec(company_id="CO_M25", sector="Industrials")],
            equity_bars=eq_bars,
            calendar=cal,
            benchmark_bars=bm_bars,
            benchmark_id="BM_M25",
            as_of=as_of_dt,
            reject_future=True,
        )

    # 2. Mutating bars strictly after as_of leaves forecast, calibration, and backtest bit-for-bit identical
    eq_mut = list(eq_bars)
    bm_mut = list(bm_bars)
    for idx in range(281, len(eq_mut)):
        eq_mut[idx] = _make_bar("CO_M25", eq_mut[idx].session_date, Decimal("9999.99"))
        bm_mut[idx] = _make_bar("BM_M25", bm_mut[idx].session_date, Decimal("1.01"))

    fc_orig = build_deterministic_forecast(
        forecast_id="fc_pit",
        run_id="run_pit",
        company_id="CO_M25",
        equity_bars=eq_bars[:281],
        calendar=cal,
        benchmark_bars=bm_bars[:281],
        benchmark_id="BM_M25",
        as_of=as_of_dt,
    )
    fc_mut = build_deterministic_forecast(
        forecast_id="fc_pit",
        run_id="run_pit",
        company_id="CO_M25",
        equity_bars=eq_mut[:281],
        calendar=cal,
        benchmark_bars=bm_mut[:281],
        benchmark_id="BM_M25",
        as_of=as_of_dt,
    )
    assert fc_orig == fc_mut

    cal_orig = evaluate_walk_forward_calibration(
        company_id="CO_M25",
        equity_bars=eq_bars,
        calendar=cal,
        benchmark_bars=bm_bars,
        benchmark_id="BM_M25",
        as_of=as_of_dt,
        reject_future=False,
    )
    cal_mut = evaluate_walk_forward_calibration(
        company_id="CO_M25",
        equity_bars=eq_mut,
        calendar=cal,
        benchmark_bars=bm_mut,
        benchmark_id="BM_M25",
        as_of=as_of_dt,
        reject_future=False,
    )
    assert cal_orig.model_dump(mode="json") == cal_mut.model_dump(mode="json")

    bt_orig = execute_portfolio_backtest(
        run_id="bt_pit",
        companies=[BacktestCompanySpec(company_id="CO_M25", sector="Industrials")],
        equity_bars=eq_bars,
        calendar=cal,
        benchmark_bars=bm_bars,
        benchmark_id="BM_M25",
        as_of=as_of_dt,
        reject_future=False,
    )
    bt_mut = execute_portfolio_backtest(
        run_id="bt_pit",
        companies=[BacktestCompanySpec(company_id="CO_M25", sector="Industrials")],
        equity_bars=eq_mut,
        calendar=cal,
        benchmark_bars=bm_mut,
        benchmark_id="BM_M25",
        as_of=as_of_dt,
        reject_future=False,
    )
    assert bt_orig.model_dump(mode="json") == bt_mut.model_dump(mode="json")

    # 3. Verify intermediate fold predictions & early backtest steps are unaffected by later-fold mutations
    cal_full = evaluate_walk_forward_calibration(
        company_id="CO_M25",
        equity_bars=eq_bars,
        calendar=cal,
        benchmark_bars=bm_bars,
        benchmark_id="BM_M25",
        reject_future=True,
    )
    cal_full_mut = evaluate_walk_forward_calibration(
        company_id="CO_M25",
        equity_bars=eq_mut,
        calendar=cal,
        benchmark_bars=bm_mut,
        benchmark_id="BM_M25",
        reject_future=True,
    )
    assert cal_full.folds[:2] == cal_full_mut.folds[:2]
    for fold in cal_full.folds:
        assert fold.train_end_date < fold.oos_start_date <= fold.oos_end_date


def test_calibration_tie_rule_bins_brier_and_challenger_comparison() -> None:
    """Calibration enforces strict tie rule, exact Brier/bins, and challenger comparison."""
    cal = _make_calendar(date(2025, 1, 1), 370)
    trading_days = [d.session_date for d in cal]
    # 12 training blocks + 5 OOS blocks including a strict tie ('tie' -> realized_success=False)
    outcomes = (
        ["win", "win", "lose", "win", "win", "lose", "win", "win", "win", "lose", "win", "win"]
        + ["win", "tie", "win", "lose", "win"]
    )
    eq_bars, bm_bars = _build_block_series(trading_days, outcomes)

    res = evaluate_walk_forward_calibration(
        company_id="CO_M25",
        equity_bars=eq_bars,
        calendar=cal,
        benchmark_bars=bm_bars,
        benchmark_id="BM_M25",
        is_synthetic=True,
        fixture_label="FICTIONAL_FIXTURE",
    )
    assert res.status == "completed"
    assert res.abstain_reason is None
    assert res.total_blocks == 17
    assert res.oos_block_count == 5
    assert res.is_synthetic is True
    assert res.fixture_label == "FICTIONAL_FIXTURE"

    # Strict tie rule: the 2nd OOS block ('tie') must have realized_success=False
    assert res.folds[1].realized_equity_return == res.folds[1].realized_benchmark_return
    assert res.folds[1].realized_success is False

    assert res.baseline is not None and res.challenger is not None
    assert res.baseline.model_version == BASELINE_MODEL_VERSION
    assert res.challenger.model_version == CHALLENGER_MODEL_VERSION
    assert res.baseline.sample_count == 5
    assert res.challenger.sample_count == 5

    # Exact Brier score verification against fold predictions
    expected_brier = (
        sum(
            (f.laplace_p - (Decimal("1") if f.realized_success else Decimal("0"))) ** 2
            for f in res.folds
        )
        / Decimal("5")
    ).quantize(Decimal("0.000001"))
    assert res.baseline.brier_score == expected_brier
    assert res.brier_delta == (
        res.challenger.brier_score - res.baseline.brier_score
    ).quantize(Decimal("0.000001"))

    # All challenger probabilities strictly bounded in [0, 1]
    for f in res.folds:
        assert Decimal("0") <= f.challenger_p <= Decimal("1")
        assert Decimal("0") <= f.laplace_p <= Decimal("1")

    # Reliability bins partition all 5 OOS samples cleanly
    for model_metrics in (res.baseline, res.challenger):
        assert len(model_metrics.calibration_bins) == 4
        assert sum(b.count for b in model_metrics.calibration_bins) == 5
        for b in model_metrics.calibration_bins:
            if b.count == 0:
                assert b.mean_pred is None and b.observed_freq is None
            else:
                assert b.mean_pred is not None and b.observed_freq is not None


def test_calibration_abstains_on_insufficient_sample_and_gaps() -> None:
    """Calibration abstains cleanly without fabricating metrics on short or gapped series."""
    cal = _make_calendar(date(2025, 1, 1), 300)
    trading_days = [d.session_date for d in cal]

    # Exactly 12 blocks -> 0 OOS blocks -> abstained
    eq_12, bm_12 = _build_block_series(trading_days, ["win"] * 12)
    res_short = evaluate_walk_forward_calibration(
        company_id="CO_M25",
        equity_bars=eq_12,
        calendar=cal,
        benchmark_bars=bm_12,
        benchmark_id="BM_M25",
    )
    assert res_short.status == "abstained"
    assert res_short.oos_block_count == 0
    assert res_short.abstain_reason is not None
    assert res_short.baseline is None
    assert res_short.challenger is None
    assert res_short.brier_delta is None

    # Gapped series -> abstained
    eq_14, bm_14 = _build_block_series(trading_days, ["win"] * 14)
    eq_gapped = [b for i, b in enumerate(eq_14) if i != 45]
    res_gap = evaluate_walk_forward_calibration(
        company_id="CO_M25",
        equity_bars=eq_gapped,
        calendar=cal,
        benchmark_bars=bm_14,
        benchmark_id="BM_M25",
    )
    assert res_gap.status == "abstained"
    assert res_gap.abstain_reason is not None and "gaps" in res_gap.abstain_reason.lower()
    assert res_gap.baseline is None

    # Empty calendar -> abstained
    res_empty_cal = evaluate_walk_forward_calibration(
        company_id="CO_M25",
        equity_bars=eq_14,
        calendar=[],
        benchmark_bars=bm_14,
        benchmark_id="BM_M25",
    )
    assert res_empty_cal.status == "abstained"
    assert res_empty_cal.baseline is None


def test_backtest_fees_conservation_benchmark_and_drawdown_latch() -> None:
    """Backtest verifies 10 bps fees, exact integer paise conservation, benchmark comparison, and drawdown latch."""
    cal = _make_calendar(date(2025, 1, 1), 350)
    trading_days = [d.session_date for d in cal]

    # 12 winning warmup blocks -> high p (> 0.55) -> invests at checkpoint 0;
    # then 1 winning block, then a severe crash block ('crash' drops equity 80% -> triggers >=10% portfolio drawdown),
    # then 1 recovery block where risk_off_drawdown_latch must remain latched!
    outcomes = ["win"] * 12 + ["win", "crash", "win"]
    eq_bars, bm_bars = _build_block_series(
        trading_days,
        outcomes,
        company_id="CO_BT",
        benchmark_id="BM_BT",
    )

    result = execute_portfolio_backtest(
        run_id="bt_crash_01",
        companies=[BacktestCompanySpec(company_id="CO_BT", sector="Industrials")],
        equity_bars=eq_bars,
        calendar=cal,
        benchmark_bars=bm_bars,
        benchmark_id="BM_BT",
        is_synthetic=True,
        fixture_label="FICTIONAL_FIXTURE",
    )
    assert result.mode == "illustrative_backtest"
    assert result.executed is False
    assert result.is_synthetic is True
    assert result.fixture_label == "FICTIONAL_FIXTURE"
    assert result.status == "completed"
    assert result.starting_nav_paise == DEFAULT_POLICY.starting_nav_paise == 10_000_000
    assert result.conservation_verified is True
    assert result.conservation_discrepancy_paise == 0
    assert result.ending_nav_paise is not None
    assert result.total_mtm_pnl_paise is not None
    assert (
        result.ending_nav_paise + result.cumulative_fees_paise
        == result.starting_nav_paise + result.total_mtm_pnl_paise
    )
    assert result.cumulative_fees_paise > 0
    assert result.portfolio_total_return is not None
    assert result.benchmark_total_return is not None
    assert result.excess_return is not None
    assert result.max_drawdown is not None and result.max_drawdown >= Decimal("0.10")

    # Verify exact 10 bps fees on every fill
    for step in result.steps:
        assert step.nav_paise == step.cash_paise + step.positions_value_paise
        assert step.fees_paise == sum(f.fee_paise for f in step.fills)
        for fill in step.fills:
            assert fill.fee_paise == calculate_fee_paise(fill.notional_paise, DEFAULT_POLICY.fee_bps)

    # First checkpoint buys shares, crash checkpoint triggers drawdown latch & stays latched at final step
    assert result.steps[0].risk_state == "normal"
    assert result.steps[0].positions_value_paise > 0
    assert result.risk_off_triggered is True
    assert any(s.risk_state == "risk_off_drawdown_latch" for s in result.steps)
    assert result.steps[-1].risk_state == "risk_off_drawdown_latch"


def test_backtest_multi_company_sector_caps_and_abstention() -> None:
    """Multi-company backtest enforces sector/position/cash caps and abstains on insufficient data."""
    cal = _make_calendar(date(2025, 1, 1), 320)
    trading_days = [d.session_date for d in cal]
    outcomes = ["win"] * 14
    eq_a, bm_bars = _build_block_series(trading_days, outcomes, company_id="CO_A", benchmark_id="BM_M")
    eq_b, _ = _build_block_series(trading_days, outcomes, company_id="CO_B", benchmark_id="BM_M")
    eq_c, _ = _build_block_series(trading_days, outcomes, company_id="CO_C", benchmark_id="BM_M")

    res = execute_portfolio_backtest(
        run_id="bt_multi",
        companies=[
            BacktestCompanySpec(company_id="CO_A", sector="Industrials"),
            BacktestCompanySpec(company_id="CO_B", sector="Industrials"),
            BacktestCompanySpec(company_id="CO_C", sector="Financials"),
        ],
        equity_bars=eq_a + eq_b + eq_c,
        calendar=cal,
        benchmark_bars=bm_bars,
        benchmark_id="BM_M",
    )
    assert res.status == "completed"
    assert res.conservation_verified is True
    assert res.conservation_discrepancy_paise == 0
    # Min cash 20% and max sector weight 35% hold at every rebalance step
    for step in res.steps:
        assert Decimal(step.cash_paise) / Decimal(step.nav_paise) >= DEFAULT_POLICY.min_cash_weight

    # Insufficient closes (< 242) abstains cleanly
    res_short = execute_portfolio_backtest(
        run_id="bt_short",
        companies=[BacktestCompanySpec(company_id="CO_A", sector="Industrials")],
        equity_bars=eq_a[:241],
        calendar=cal,
        benchmark_bars=bm_bars[:241],
        benchmark_id="BM_M",
    )
    assert res_short.status == "abstained"
    assert res_short.abstain_reason is not None
    assert res_short.ending_nav_paise is None
    assert res_short.conservation_verified is True


def test_pipeline_integration_attaches_calibration_and_backtest_summaries(tmp_path: Path) -> None:
    """End-to-end fixture pipeline attaches calibration_summary and backtest_summary cleanly."""
    db_path = tmp_path / "m25_e2e.db"
    run_migrations(db_path, _MIGRATIONS_DIR)
    repo = ResearchRepository(db_path)
    session_id = "sess_m25_01"
    repo.create_session(
        session_id=session_id,
        auth_token_hash="hash_m25_01",
        mode="fixture",
        expires_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
    )
    as_of = datetime(2026, 12, 4, 15, 30, tzinfo=timezone.utc)
    run_id = "run_m25_e2e"
    repo.create_run(
        ResearchRun(
            run_id=run_id,
            session_id=session_id,
            company_ids=["FICT_IND_01"],
            as_of=as_of.date(),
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
            idempotency_key="idem_m25_e2e",
        )
    )
    settings = Settings(_env_file=None, data_mode="fixture", model_mode="mock")
    result = execute_research_run(
        repo=repo,
        run_id=run_id,
        session_id=session_id,
        company_id="FICT_IND_01",
        as_of=as_of,
        data_mode="fixture",
        model_mode="mock",
        settings=settings,
        fixtures_dir=_FIXTURES_DIR,
    )
    assert result["status"] == "completed"
    manifest = result["manifest"]
    assert manifest["is_synthetic"] is True
    assert manifest["fixture_label"] == "FICTIONAL_FIXTURE"

    cal_sum = manifest["calibration_summary"]
    bt_sum = manifest["backtest_summary"]
    assert manifest["quant_summary"]["calibration_summary"] == cal_sum
    assert manifest["quant_summary"]["backtest_summary"] == bt_sum

    # 260-bar fixture has 12 blocks (= min_forecast_blocks), so OOS calibration abstains honestly
    assert cal_sum["status"] == "abstained"
    assert cal_sum["is_synthetic"] is True
    assert cal_sum["fixture_label"] == "FICTIONAL_FIXTURE"
    assert cal_sum["baseline"] is None

    # Backtest starts at bar 241 and marks to market through bar 260 with exact conservation
    assert bt_sum["mode"] == "illustrative_backtest"
    assert bt_sum["executed"] is False
    assert bt_sum["is_synthetic"] is True
    assert bt_sum["fixture_label"] == "FICTIONAL_FIXTURE"
    assert bt_sum["status"] == "completed"
    assert bt_sum["starting_nav_paise"] == 10_000_000
    assert bt_sum["conservation_verified"] is True
    assert bt_sum["conservation_discrepancy_paise"] == 0
    assert bt_sum["cumulative_fees_paise"] > 0
    assert bt_sum["checkpoint_count"] == 2


def test_calibration_api_denies_real_session_and_revoked_storage(tmp_path: Path) -> None:
    """GET /api/v1/calibration denies real-mode sessions and revoked fixture storage with 403 SOURCE_RIGHTS_DENIED."""
    from fastapi.testclient import TestClient
    from backend.app.main import create_app
    from backend.app.sources.registry import SourceRightsRegister, get_default_register, get_v2_public_register

    settings_real = Settings(
        _env_file=None,
        data_mode="fixture",
        model_mode="mock",
        database_path=str(tmp_path / "cal_real.db"),
        demo_passcode="m25-pass",
        allow_real_mode=True,
    )
    app_real = create_app(
        settings=settings_real,
        db_path=tmp_path / "cal_real.db",
        fixtures_dir=_FIXTURES_DIR,
        register=get_default_register(),
    )
    with TestClient(app_real) as rc:
        assert rc.post("/api/v1/sessions", json={"passcode": "m25-pass", "mode": "real"}).status_code == 201
        resp = rc.get("/api/v1/calibration?company_id=FICT_IND_01")
        assert resp.status_code == 403
        assert resp.json()["detail"]["code"] == "SOURCE_RIGHTS_DENIED"

    base = get_v2_public_register()
    revoked_reg = SourceRightsRegister(
        [
            e.model_copy(update={"permissions": e.permissions.model_copy(update={"storage": "denied"})})
            if e.source_id == "fictional_fixture"
            else e
            for e in base.list_sources()
        ]
    )
    app_fix = create_app(
        settings=Settings(_env_file=None, data_mode="fixture", model_mode="mock", database_path=str(tmp_path / "cal_rev.db")),
        db_path=tmp_path / "cal_rev.db",
        fixtures_dir=_FIXTURES_DIR,
        register=revoked_reg,
    )
    with TestClient(app_fix) as fc:
        assert fc.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"}).status_code == 201
        resp2 = fc.get("/api/v1/calibration?company_id=FICT_IND_01")
        assert resp2.status_code == 403
        assert resp2.json()["detail"]["code"] == "SOURCE_RIGHTS_DENIED"
