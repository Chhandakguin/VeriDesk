"""Authorized real-data ICICI Bank pilot and genuine RBI MS-01 Market Shock."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from backend.app.quant.forecast import (
    FORECAST_METHOD_VERSION,
    build_deterministic_forecast,
    evaluate_non_overlapping_blocks,
)
from backend.app.quant.returns import align_price_series
from backend.app.schemas.evidence import ClaimRecord, EvidenceRecord
from backend.app.sources.import_csv import TradingCalendarDay
from backend.app.sources.gdelt import GdeltNarrativeSummary, fetch_gdelt_narrative_metadata
from backend.app.sources.nse_mcp import NseHistoryBundle, fetch_nse_equity_and_benchmark
from backend.app.sources.rbi_policy import VerifiedRbiRateEvent, verify_rbi_repo_hike_event
from backend.app.sources.registry import SourceRightsRegister, get_default_register
from backend.app.sources.sec_edgar import SecFilingExtraction, fetch_latest_20f_exposure


@dataclass(frozen=True)
class RealPilotResult:
    """Rights-filtered real-data ICICI Bank pilot output (no raw NSE storage/export)."""

    symbol: str
    benchmark_id: str
    aligned_sessions: int
    sample_range: str
    corporate_actions_count: int
    adjustment_method_version: str
    historical_k: int
    historical_n: int
    historical_p: Decimal
    prospective_forecast_status: str
    prospective_abstain_reason: str | None
    sec_filing: SecFilingExtraction
    gdelt: GdeltNarrativeSummary
    model_transfer_allowed_claims: list[ClaimRecord]
    model_transfer_excluded_sources: list[str]
    export_payload: dict[str, Any]


@dataclass(frozen=True)
class GenuineShockAssessment:
    """Controlled MS-01 assessment pairing verified RBI hike with ICICI Form 20-F exposure."""

    event: VerifiedRbiRateEvent
    exposure_claim: ClaimRecord
    admitted_as_intervention: bool
    p_delta: Decimal
    financial_impact_status: str
    analytical_summary: str
    limitations: list[str]


def filter_claims_for_model_transfer(
    claims: list[ClaimRecord],
    claim_to_evidence_ids: dict[str, list[str]],
    evidence_by_id: dict[str, EvidenceRecord],
    register: SourceRightsRegister,
) -> tuple[list[ClaimRecord], list[str]]:
    """Permit only claims whose backing evidence sources explicitly allow model_transfer."""
    allowed: list[ClaimRecord] = []
    excluded_sources: set[str] = set()
    for cl in claims:
        eids = claim_to_evidence_ids.get(cl.claim_id, [])
        sids = [evidence_by_id[eid].source_id for eid in eids if eid in evidence_by_id]
        if sids and all(register.is_operation_permitted(sid, "model_transfer") for sid in sids):
            allowed.append(cl)
        else:
            excluded_sources.update(sids or ["unknown"])
    return allowed, sorted(excluded_sources)


def run_icici_real_pilot(
    *,
    nse_bundle: NseHistoryBundle | None = None,
    sec_filing: SecFilingExtraction | None = None,
    gdelt_summary: GdeltNarrativeSummary | None = None,
    register: SourceRightsRegister | None = None,
) -> RealPilotResult:
    """Execute rights-enforced real-data pilot for ICICIBANK vs NIFTY 50."""
    reg = register or get_default_register()
    nse = nse_bundle or fetch_nse_equity_and_benchmark(symbol="ICICIBANK", register=reg)
    sec = sec_filing or fetch_latest_20f_exposure(symbol="ICICIBANK", register=reg)
    gdelt = gdelt_summary or fetch_gdelt_narrative_metadata(company_name="ICICI Bank", register=reg)

    as_of = datetime.now(timezone.utc)
    common_dates = sorted({b.session_date for b in nse.equity_bars} & {b.session_date for b in nse.benchmark_bars})
    common_set = set(common_dates)
    eq_bars = [b for b in nse.equity_bars if b.session_date in common_set]
    bm_bars = [b for b in nse.benchmark_bars if b.session_date in common_set]
    historical_calendar = [
        TradingCalendarDay(
            exchange="NSE",
            session_date=d,
            is_trading_day=True,
            session_type="regular",
            is_synthetic=False,
        )
        for d in common_dates
    ]
    aligned = align_price_series(
        eq_bars,
        historical_calendar,
        company_id="ICICIBANK",
        benchmark_bars=bm_bars,
        benchmark_id="NIFTY50",
        as_of=as_of,
    )
    blocks = evaluate_non_overlapping_blocks(aligned, horizon_sessions=20)
    n = len(blocks)
    k = sum(1 for b in blocks if b.success)
    p = (Decimal(k + 1) / Decimal(n + 2)) if n > 0 else Decimal("0.5")

    # Prospective forecast abstains honestly when future exchange holiday calendar is unavailable
    prospective = build_deterministic_forecast(
        forecast_id="fc_real_icici_check",
        run_id="run_real_icici_check",
        company_id="ICICIBANK",
        equity_bars=eq_bars,
        calendar=[],
        benchmark_bars=bm_bars,
        benchmark_id="NIFTY50",
        as_of=as_of,
        committed_at=as_of,
    )

    sample_range = f"{aligned.dates[0].isoformat()}..{aligned.dates[-1].isoformat()}"
    ev_map = {sec.evidence.evidence_id: sec.evidence}
    cl_ev_map = {sec.claim.claim_id: [sec.evidence.evidence_id]}
    allowed_claims, excluded_sources = filter_claims_for_model_transfer([sec.claim], cl_ev_map, ev_map, reg)

    nse_entry = reg.get("nse_mcp_bhavcopy")
    # Export strictly strips raw NSE OHLCV arrays per NSE Copyright Policy
    export_payload = {
        "symbol": "ICICIBANK",
        "benchmark_id": "NIFTY50",
        "data_mode": "real",
        "aligned_sessions": len(aligned.dates),
        "sample_range": sample_range,
        "historical_blocks": {"k": k, "n": n, "p": str(p), "method_version": FORECAST_METHOD_VERSION},
        "prospective_forecast": {
            "status": prospective.status,
            "abstain_reason": prospective.abstain_reason,
        },
        "corporate_actions": {
            "count": nse.corporate_actions_count,
            "method": nse.adjustment_method_version,
        },
        "raw_prices_redacted": True,
        "attributions": [e for e in [nse_entry.attribution_text if nse_entry else None, sec.evidence.canonical_locator, gdelt.attribution] if e],
    }

    return RealPilotResult(
        symbol="ICICIBANK",
        benchmark_id="NIFTY50",
        aligned_sessions=len(aligned.dates),
        sample_range=sample_range,
        corporate_actions_count=nse.corporate_actions_count,
        adjustment_method_version=nse.adjustment_method_version,
        historical_k=k,
        historical_n=n,
        historical_p=p,
        prospective_forecast_status=prospective.status,
        prospective_abstain_reason=prospective.abstain_reason,
        sec_filing=sec,
        gdelt=gdelt,
        model_transfer_allowed_claims=allowed_claims,
        model_transfer_excluded_sources=excluded_sources,
        export_payload=export_payload,
    )


def evaluate_genuine_rbi_shock(
    *,
    sec_filing: SecFilingExtraction,
    rbi_event: VerifiedRbiRateEvent | None = None,
    register: SourceRightsRegister | None = None,
) -> GenuineShockAssessment:
    """Pair verified RBI +50 bps repo hike (MS-01) with ICICI Form 20-F loan pricing exposure."""
    reg = register or get_default_register()
    ev = rbi_event or verify_rbi_repo_hike_event(register=reg)
    summary = (
        f"Verified {ev.reference} ({ev.effective_date}): RBI raised policy repo rate by +{ev.change_bps} bps "
        f"({ev.previous_repo_pct}% -> {ev.new_repo_pct}%). Paired with {sec_filing.symbol} Form 20-F "
        f"({sec_filing.filing_date}), external-benchmark floating-rate retail/MSME loans linked to the RBI repo rate "
        "reprice at least quarterly (asset-side yield support), while deposit funding-cost repricing and borrower "
        "credit-quality risks under tighter liquidity remain uncertain."
    )
    return GenuineShockAssessment(
        event=ev,
        exposure_claim=sec_filing.claim,
        admitted_as_intervention=True,
        p_delta=Decimal("0"),
        financial_impact_status="unavailable_no_validated_exposure_model",
        analytical_summary=summary,
        limitations=[
            "No validated conditional rate-hike reference class (n >= 12); unconditional forecast p remains unchanged (delta = 0).",
            "Quantitative NIM/stress rupee impact is unavailable without a validated bank balance-sheet elasticity model.",
            "RBI model_transfer permission is unknown; RBI text is excluded from unpaid Gemini transfer.",
        ],
    )
