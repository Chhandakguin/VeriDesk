"""Chronological walk-forward forecasting calibration & challenger comparison (R05)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal, Sequence

from pydantic import Field, model_validator

from backend.app.policy import InstitutionalPolicy, get_policy
from backend.app.quant.forecast import (
    FORECAST_METHOD_VERSION,
    ForecastBlock,
    _slice_trailing_window,
    evaluate_non_overlapping_blocks,
)
from backend.app.quant.returns import (
    PriceGapError,
    QuantError,
    SPLIT_ADJUSTED_BASIS,
    align_price_series,
    extract_trading_days,
    normalize_utc_as_of,
)
from backend.app.schemas.common import (
    FiniteDecimal,
    Identifier,
    NonEmptyStr,
    StrictModel,
    UtcDatetime,
)
from backend.app.schemas.forecast import ForecastBasis
from backend.app.sources.import_csv import ImportedPriceBar, TradingCalendarDay

BASELINE_MODEL_VERSION = FORECAST_METHOD_VERSION
CHALLENGER_MODEL_VERSION = "shrunk-logit-20d-v1"
CALIBRATION_DISCLOSURE = (
    "Walk-forward out-of-sample calibration comparison over historical non-overlapping blocks; "
    "illustrative research diagnostic, not investment advice."
)

_METRIC_QUANT = Decimal("0.000001")
_LOG_CLAMP_EPS = Decimal("0.000001")
_LOGIT_Z_BOUND = Decimal("20")
_BIN_SPECS: tuple[tuple[str, Decimal, Decimal, bool], ...] = (
    ("0.00-0.25", Decimal("0.00"), Decimal("0.25"), False),
    ("0.25-0.50", Decimal("0.25"), Decimal("0.50"), False),
    ("0.50-0.75", Decimal("0.50"), Decimal("0.75"), False),
    ("0.75-1.00", Decimal("0.75"), Decimal("1.00"), True),
)


class CalibrationBin(StrictModel):
    """Fixed reliability-diagram bin for out-of-sample predicted probabilities."""

    bin_label: NonEmptyStr
    lower: FiniteDecimal
    upper: FiniteDecimal
    count: int = Field(ge=0)
    mean_pred: FiniteDecimal | None = None
    observed_freq: FiniteDecimal | None = None

    @model_validator(mode="after")
    def _validate_bin_consistency(self) -> CalibrationBin:
        if self.count == 0 and (self.mean_pred is not None or self.observed_freq is not None):
            raise ValueError("Empty calibration bin must have mean_pred=None and observed_freq=None")
        if self.count > 0 and (self.mean_pred is None or self.observed_freq is None):
            raise ValueError("Non-empty calibration bin must provide mean_pred and observed_freq")
        return self


class WalkForwardFold(StrictModel):
    """Single strictly out-of-sample walk-forward evaluation fold."""

    fold_index: int = Field(ge=0)
    train_block_count: int = Field(ge=1)
    train_end_date: date
    oos_base_date: date
    oos_start_date: date
    oos_end_date: date
    realized_equity_return: FiniteDecimal
    realized_benchmark_return: FiniteDecimal | None = None
    realized_success: bool
    laplace_p: FiniteDecimal
    challenger_p: FiniteDecimal

    @model_validator(mode="after")
    def _validate_chronology(self) -> WalkForwardFold:
        if not (self.train_end_date <= self.oos_base_date < self.oos_start_date <= self.oos_end_date):
            raise ValueError("Walk-forward fold violates strict chronological non-leakage ordering")
        if not (Decimal("0") <= self.laplace_p <= Decimal("1")):
            raise ValueError("laplace_p must be in [0, 1]")
        if not (Decimal("0") <= self.challenger_p <= Decimal("1")):
            raise ValueError("challenger_p must be in [0, 1]")
        return self


class ModelCalibrationMetrics(StrictModel):
    """Out-of-sample calibration and discrimination metrics for one forecast model."""

    model_version: NonEmptyStr
    sample_count: int = Field(ge=1)
    brier_score: FiniteDecimal
    log_loss: FiniteDecimal
    directional_accuracy: FiniteDecimal
    mean_predicted_probability: FiniteDecimal
    observed_hit_rate: FiniteDecimal
    calibration_bins: list[CalibrationBin] = Field(min_length=4, max_length=4)


class WalkForwardCalibrationResult(StrictModel):
    """Complete walk-forward calibration result comparing Laplace baseline vs shrunk-logit challenger."""

    company_id: Identifier
    benchmark_id: Identifier | None = None
    basis: ForecastBasis
    as_of: UtcDatetime | None = None
    status: Literal["completed", "abstained"]
    abstain_reason: NonEmptyStr | None = None
    total_blocks: int = Field(ge=0)
    min_train_blocks: int = Field(ge=1)
    oos_block_count: int = Field(ge=0)
    sample_range: NonEmptyStr
    baseline: ModelCalibrationMetrics | None = None
    challenger: ModelCalibrationMetrics | None = None
    brier_delta: FiniteDecimal | None = None
    log_loss_delta: FiniteDecimal | None = None
    preferred_model: NonEmptyStr | None = None
    folds: list[WalkForwardFold] = Field(default_factory=list)
    is_synthetic: bool = True
    fixture_label: NonEmptyStr | None = "FICTIONAL_FIXTURE"
    disclosure: NonEmptyStr = CALIBRATION_DISCLOSURE

    @model_validator(mode="after")
    def _validate_status_contract(self) -> WalkForwardCalibrationResult:
        if self.status == "abstained":
            if self.abstain_reason is None:
                raise ValueError("Abstained calibration result requires abstain_reason")
            if any(
                val is not None
                for val in (
                    self.baseline,
                    self.challenger,
                    self.brier_delta,
                    self.log_loss_delta,
                    self.preferred_model,
                )
            ):
                raise ValueError("Abstained calibration result must not fabricate model metrics")
        else:
            if self.abstain_reason is not None:
                raise ValueError("Completed calibration result cannot set abstain_reason")
            if self.oos_block_count < 1:
                raise ValueError("Completed calibration result requires oos_block_count >= 1")
            if any(
                val is None
                for val in (
                    self.baseline,
                    self.challenger,
                    self.brier_delta,
                    self.log_loss_delta,
                    self.preferred_model,
                )
            ):
                raise ValueError("Completed calibration result requires all model metrics")
        return self


def _q(val: Decimal) -> Decimal:
    return val.quantize(_METRIC_QUANT, rounding=ROUND_HALF_UP)


def _clamp_unit(val: Decimal) -> Decimal:
    if val < Decimal("0"):
        return Decimal("0")
    if val > Decimal("1"):
        return Decimal("1")
    return val


def _decimal_sigmoid(z: Decimal) -> Decimal:
    clamped = max(-_LOGIT_Z_BOUND, min(_LOGIT_Z_BOUND, z))
    if clamped >= Decimal("0"):
        return Decimal("1") / (Decimal("1") + (-clamped).exp())
    ez = clamped.exp()
    return ez / (Decimal("1") + ez)


def _trailing_momentum_feature(block: ForecastBlock) -> Decimal:
    raw = (
        block.equity_return - block.benchmark_return
        if block.benchmark_return is not None
        else block.equity_return
    )
    scaled = raw * Decimal("5")
    return max(Decimal("-1"), min(Decimal("1"), scaled))


def _fit_and_predict_shrunk_logit(
    train_blocks: Sequence[ForecastBlock],
    *,
    laplace_alpha: int,
    laplace_beta: int,
) -> Decimal:
    """Fit L2-regularized logistic challenger strictly on training blocks and predict next block."""
    n_train = len(train_blocks)
    k_train = sum(1 for b in train_blocks if b.success)
    p_base = Decimal(k_train + laplace_alpha) / Decimal(n_train + laplace_beta)
    p_base_clamped = max(_LOG_CLAMP_EPS, min(Decimal("1") - _LOG_CLAMP_EPS, p_base))
    b0_prior = (p_base_clamped / (Decimal("1") - p_base_clamped)).ln()

    pairs: list[tuple[Decimal, Decimal]] = [
        (
            _trailing_momentum_feature(train_blocks[j - 1]),
            Decimal("1") if train_blocks[j].success else Decimal("0"),
        )
        for j in range(1, n_train)
    ]
    if not pairs:
        return _clamp_unit(_q(p_base))

    w0 = b0_prior
    w1 = Decimal("0")
    lr = Decimal("0.25")
    lam0 = Decimal("1.0")
    lam1 = Decimal("2.0")
    m_dec = Decimal(len(pairs))

    for _ in range(50):
        grad0 = Decimal("0")
        grad1 = Decimal("0")
        for x_j, y_j in pairs:
            p_j = _decimal_sigmoid(w0 + w1 * x_j)
            err = p_j - y_j
            grad0 += err
            grad1 += err * x_j
        grad0 = (grad0 / m_dec) + lam0 * (w0 - b0_prior)
        grad1 = (grad1 / m_dec) + lam1 * w1
        w0 -= lr * grad0
        w1 -= lr * grad1

    x_oos = _trailing_momentum_feature(train_blocks[-1])
    p_oos = _decimal_sigmoid(w0 + w1 * x_oos)
    return _clamp_unit(_q(p_oos))


def _build_calibration_bins(
    preds: Sequence[Decimal],
    successes: Sequence[bool],
) -> list[CalibrationBin]:
    bins: list[CalibrationBin] = []
    for label, lower, upper, top_inclusive in _BIN_SPECS:
        in_bin = [
            (p, s)
            for p, s in zip(preds, successes)
            if (lower <= p <= upper if top_inclusive else lower <= p < upper)
        ]
        count = len(in_bin)
        if count == 0:
            bins.append(
                CalibrationBin(
                    bin_label=label,
                    lower=lower,
                    upper=upper,
                    count=0,
                    mean_pred=None,
                    observed_freq=None,
                )
            )
        else:
            mean_pred = _q(sum((p for p, _ in in_bin), Decimal("0")) / Decimal(count))
            hits = sum(1 for _, s in in_bin if s)
            obs_freq = _q(Decimal(hits) / Decimal(count))
            bins.append(
                CalibrationBin(
                    bin_label=label,
                    lower=lower,
                    upper=upper,
                    count=count,
                    mean_pred=mean_pred,
                    observed_freq=obs_freq,
                )
            )
    return bins


def _compute_model_metrics(
    *,
    model_version: str,
    preds: Sequence[Decimal],
    successes: Sequence[bool],
) -> ModelCalibrationMetrics:
    n = len(preds)
    n_dec = Decimal(n)
    brier_sum = Decimal("0")
    log_loss_sum = Decimal("0")
    pred_sum = Decimal("0")
    hit_count = 0
    correct_count = 0

    for p, success in zip(preds, successes):
        y = Decimal("1") if success else Decimal("0")
        diff = p - y
        brier_sum += diff * diff
        p_c = max(_LOG_CLAMP_EPS, min(Decimal("1") - _LOG_CLAMP_EPS, p))
        log_loss_sum += -(
            y * p_c.ln() + (Decimal("1") - y) * (Decimal("1") - p_c).ln()
        )
        pred_sum += p
        if success:
            hit_count += 1
        # Strict tie rule: p > 0.5 predicts positive; p == 0.5 predicts non-positive.
        if (p > Decimal("0.5")) == success:
            correct_count += 1

    return ModelCalibrationMetrics(
        model_version=model_version,
        sample_count=n,
        brier_score=_q(brier_sum / n_dec),
        log_loss=_q(log_loss_sum / n_dec),
        directional_accuracy=_q(Decimal(correct_count) / n_dec),
        mean_predicted_probability=_q(pred_sum / n_dec),
        observed_hit_rate=_q(Decimal(hit_count) / n_dec),
        calibration_bins=_build_calibration_bins(preds, successes),
    )


def _abstained_result(
    *,
    company_id: str,
    benchmark_id: str | None,
    basis: ForecastBasis,
    as_of: datetime | None,
    total_blocks: int,
    min_train_blocks: int,
    sample_range: str,
    abstain_reason: str,
    is_synthetic: bool,
    fixture_label: str | None,
) -> WalkForwardCalibrationResult:
    return WalkForwardCalibrationResult(
        company_id=company_id,
        benchmark_id=benchmark_id,
        basis=basis,
        as_of=as_of,
        status="abstained",
        abstain_reason=abstain_reason,
        total_blocks=total_blocks,
        min_train_blocks=min_train_blocks,
        oos_block_count=0,
        sample_range=sample_range,
        baseline=None,
        challenger=None,
        brier_delta=None,
        log_loss_delta=None,
        preferred_model=None,
        folds=[],
        is_synthetic=is_synthetic,
        fixture_label=fixture_label,
    )


def evaluate_walk_forward_calibration(
    *,
    company_id: str,
    equity_bars: Sequence[ImportedPriceBar],
    calendar: Sequence[TradingCalendarDay],
    benchmark_bars: Sequence[ImportedPriceBar] | None = None,
    benchmark_id: str | None = None,
    as_of: datetime | None = None,
    policy: InstitutionalPolicy | None = None,
    reject_future: bool = True,
    is_synthetic: bool = True,
    fixture_label: str | None = "FICTIONAL_FIXTURE",
) -> WalkForwardCalibrationResult:
    """Evaluate strictly out-of-sample walk-forward calibration for Laplace vs shrunk-logit."""
    pol = policy if policy is not None else get_policy()
    as_of_utc = normalize_utc_as_of(as_of)

    use_benchmark = benchmark_bars is not None and benchmark_id is not None
    basis: ForecastBasis = (
        "split_adjusted_price_vs_benchmark"
        if use_benchmark
        else "split_adjusted_absolute_positive_price"
    )
    eff_benchmark_id = benchmark_id if use_benchmark else None

    trading_days = extract_trading_days(calendar)
    if not trading_days:
        return _abstained_result(
            company_id=company_id,
            benchmark_id=eff_benchmark_id,
            basis=basis,
            as_of=as_of_utc,
            total_blocks=0,
            min_train_blocks=pol.min_forecast_blocks,
            sample_range="unavailable",
            abstain_reason="Verified trading calendar contains no eligible trading sessions",
            is_synthetic=is_synthetic,
            fixture_label=fixture_label,
        )

    try:
        aligned = align_price_series(
            equity_bars,
            calendar,
            company_id=company_id,
            benchmark_bars=benchmark_bars if use_benchmark else None,
            benchmark_id=eff_benchmark_id,
            as_of=as_of_utc,
            reject_future=reject_future,
            expected_basis=SPLIT_ADJUSTED_BASIS,
        )
    except PriceGapError as exc:
        return _abstained_result(
            company_id=company_id,
            benchmark_id=eff_benchmark_id,
            basis=basis,
            as_of=as_of_utc,
            total_blocks=0,
            min_train_blocks=pol.min_forecast_blocks,
            sample_range="unavailable",
            abstain_reason=f"Aligned price history has missing sessions/gaps: {exc}",
            is_synthetic=is_synthetic,
            fixture_label=fixture_label,
        )
    except QuantError as exc:
        if "No eligible price observations" in str(exc):
            return _abstained_result(
                company_id=company_id,
                benchmark_id=eff_benchmark_id,
                basis=basis,
                as_of=as_of_utc,
                total_blocks=0,
                min_train_blocks=pol.min_forecast_blocks,
                sample_range="unavailable",
                abstain_reason=str(exc),
                is_synthetic=is_synthetic,
                fixture_label=fixture_label,
            )
        raise

    windowed = _slice_trailing_window(aligned, pol.max_trailing_years)
    horizon = pol.forecast_horizon_sessions
    all_blocks = evaluate_non_overlapping_blocks(windowed, horizon_sessions=horizon)
    total_blocks = len(all_blocks)
    sample_range = (
        f"{all_blocks[0].start_date.isoformat()}..{all_blocks[-1].end_date.isoformat()}"
        if all_blocks
        else f"{windowed.dates[0].isoformat()}..{windowed.dates[-1].isoformat()}"
    )

    if total_blocks <= pol.min_forecast_blocks:
        return _abstained_result(
            company_id=company_id,
            benchmark_id=eff_benchmark_id,
            basis=basis,
            as_of=as_of_utc,
            total_blocks=total_blocks,
            min_train_blocks=pol.min_forecast_blocks,
            sample_range=sample_range,
            abstain_reason=(
                f"Insufficient blocks for out-of-sample walk-forward evaluation: "
                f"total_blocks={total_blocks}, min_train_blocks={pol.min_forecast_blocks}, "
                f"oos_blocks=0 (require >= {pol.min_forecast_blocks + 1} blocks)"
            ),
            is_synthetic=is_synthetic,
            fixture_label=fixture_label,
        )

    m = len(windowed.dates)
    anchor_start = (m - 1) - (total_blocks * horizon)
    date_to_idx = {d: idx for idx, d in enumerate(windowed.dates)}

    folds: list[WalkForwardFold] = []
    laplace_preds: list[Decimal] = []
    challenger_preds: list[Decimal] = []
    successes: list[bool] = []

    for fold_offset, fold_idx in enumerate(range(pol.min_forecast_blocks, total_blocks)):
        base_idx = anchor_start + fold_idx * horizon
        # Slice strictly to closes <= train_end_date so zero future closes exist during fit.
        prefix_series = type(windowed)(
            instrument_id=windowed.instrument_id,
            benchmark_id=windowed.benchmark_id,
            basis=windowed.basis,
            dates=windowed.dates[: base_idx + 1],
            equity_closes=windowed.equity_closes[: base_idx + 1],
            benchmark_closes=(
                windowed.benchmark_closes[: base_idx + 1]
                if windowed.benchmark_closes is not None
                else None
            ),
            evidence_ids=windowed.evidence_ids,
        )
        train_blocks = evaluate_non_overlapping_blocks(
            prefix_series, horizon_sessions=horizon
        )
        assert len(train_blocks) == fold_idx

        k_train = sum(1 for b in train_blocks if b.success)
        n_train = len(train_blocks)
        p_laplace = _clamp_unit(
            _q(Decimal(k_train + pol.laplace_alpha) / Decimal(n_train + pol.laplace_beta))
        )
        p_challenger = _fit_and_predict_shrunk_logit(
            train_blocks,
            laplace_alpha=pol.laplace_alpha,
            laplace_beta=pol.laplace_beta,
        )

        oos_block = all_blocks[fold_idx]
        oos_base_idx = date_to_idx[oos_block.start_date]
        oos_start_date = windowed.dates[oos_base_idx + 1]

        folds.append(
            WalkForwardFold(
                fold_index=fold_offset,
                train_block_count=n_train,
                train_end_date=train_blocks[-1].end_date,
                oos_base_date=oos_block.start_date,
                oos_start_date=oos_start_date,
                oos_end_date=oos_block.end_date,
                realized_equity_return=_q(oos_block.equity_return),
                realized_benchmark_return=(
                    _q(oos_block.benchmark_return)
                    if oos_block.benchmark_return is not None
                    else None
                ),
                realized_success=oos_block.success,
                laplace_p=p_laplace,
                challenger_p=p_challenger,
            )
        )
        laplace_preds.append(p_laplace)
        challenger_preds.append(p_challenger)
        successes.append(oos_block.success)

    baseline_metrics = _compute_model_metrics(
        model_version=BASELINE_MODEL_VERSION,
        preds=laplace_preds,
        successes=successes,
    )
    challenger_metrics = _compute_model_metrics(
        model_version=CHALLENGER_MODEL_VERSION,
        preds=challenger_preds,
        successes=successes,
    )
    brier_delta = _q(challenger_metrics.brier_score - baseline_metrics.brier_score)
    log_loss_delta = _q(challenger_metrics.log_loss - baseline_metrics.log_loss)
    preferred = (
        CHALLENGER_MODEL_VERSION
        if challenger_metrics.brier_score < baseline_metrics.brier_score
        else BASELINE_MODEL_VERSION
    )

    return WalkForwardCalibrationResult(
        company_id=company_id,
        benchmark_id=eff_benchmark_id,
        basis=basis,
        as_of=as_of_utc,
        status="completed",
        abstain_reason=None,
        total_blocks=total_blocks,
        min_train_blocks=pol.min_forecast_blocks,
        oos_block_count=len(folds),
        sample_range=sample_range,
        baseline=baseline_metrics,
        challenger=challenger_metrics,
        brier_delta=brier_delta,
        log_loss_delta=log_loss_delta,
        preferred_model=preferred,
        folds=folds,
        is_synthetic=is_synthetic,
        fixture_label=fixture_label,
    )
