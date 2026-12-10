"""Authorized real-data ICICI Bank pilot and genuine RBI MS-01 Market Shock."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import re
from typing import Any, Literal

from backend.app.quant.forecast import (
    FORECAST_METHOD_VERSION,
    build_deterministic_forecast,
    evaluate_non_overlapping_blocks,
)
from backend.app.quant.returns import align_price_series
from backend.app.schemas.evidence import ClaimRecord, EvidenceRecord
from backend.app.sources.gdelt import GdeltNarrativeSummary, fetch_gdelt_narrative_metadata
from backend.app.sources.import_csv import TradingCalendarDay
from backend.app.sources.nse_mcp import NseHistoryBundle, fetch_nse_equity_and_benchmark
from backend.app.sources.rbi_policy import VerifiedRbiRateEvent, verify_rbi_repo_hike_event
from backend.app.sources.registry import SourceRightsRegister, get_default_register
from backend.app.sources.sec_edgar import SecFilingExtraction, fetch_latest_20f_exposure

MAX_CONTINUOUS_CALENDAR_GAP_DAYS = 5
MIN_HISTORICAL_WINDOWS = 12

ICICI_REAL_COMPANY_METADATA: dict[str, Any] = {
    "company_id": "ICICIBANK",
    "ticker": "ICICIBANK",
    "name": "ICICI Bank Limited",
    "exchange": "NSE",
    "sector": "Financial Services",
    "benchmark_id": "NIFTY50",
    "data_mode": "real",
    "is_synthetic": False,
    "cik": "0001103838",
    "rights_summary": (
        "NSE MCP bhavcopy (ephemeral local deterministic analysis only; excluded from AI transfer and raw storage); "
        "SEC EDGAR Form 20-F (rights-cleared for AI committee context); "
        "GDELT 2.0 metadata (optional narrative metadata only); "
        "RBI Official circular (local deterministic verification only; excluded from unpaid AI transfer)."
    ),
}

_MONTH_MAP: dict[str, int] = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}


@dataclass(frozen=True)
class SessionContinuityReport:
    """Explicit exchange-session continuity diagnostics for aligned NSE series."""

    continuous: bool
    aligned_sessions: int
    gap_count: int
    max_gap_days: int
    unaligned_dates_excluded: int
    segments_count: int
    excluded_gap_boundaries: list[str]
    verified_exchange_calendar: bool
    continuity_note: str
    continuity_status: Literal["verified", "unverified", "discontinuous"] = "unverified"
    estimate_status: Literal["validated", "provisional"] = "provisional"
    satisfies_validated_forecast_contract: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "continuous": self.continuous,
            "aligned_sessions": self.aligned_sessions,
            "gap_count": self.gap_count,
            "max_gap_days": self.max_gap_days,
            "unaligned_dates_excluded": self.unaligned_dates_excluded,
            "segments_count": self.segments_count,
            "excluded_gap_boundaries": list(self.excluded_gap_boundaries),
            "verified_exchange_calendar": self.verified_exchange_calendar,
            "continuity_status": self.continuity_status,
            "estimate_status": self.estimate_status,
            "satisfies_validated_forecast_contract": self.satisfies_validated_forecast_contract,
            "continuity_note": self.continuity_note,
        }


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
    historical_p: Decimal | None
    prospective_forecast_status: str
    prospective_abstain_reason: str | None
    sec_filing: SecFilingExtraction | None
    gdelt: GdeltNarrativeSummary
    model_transfer_allowed_claims: list[ClaimRecord]
    model_transfer_excluded_sources: list[str]
    export_payload: dict[str, Any]
    latest_session: date | None = None
    continuity: SessionContinuityReport | None = None
    historical_estimate_status: str = "provisional"
    sec_availability_status: str = "available"


@dataclass(frozen=True)
class RbiSubmissionVerification:
    """Proposition-level verification of untrusted text against an official RBI event."""

    status: Literal["verified", "contradicted", "unverified"]
    matched_facts: list[str]
    contradictions: list[str]
    missing_or_unverified: list[str]
    reason: str


@dataclass(frozen=True)
class GenuineShockAssessment:
    """Controlled MS-01 assessment pairing verified RBI hike with ICICI Form 20-F exposure."""

    event: VerifiedRbiRateEvent
    exposure_claim: ClaimRecord
    admitted_as_intervention: bool
    p_delta: Decimal | None
    financial_impact_status: str
    analytical_summary: str
    limitations: list[str]
    chronology_status: str = "historical_event_assessment"
    valid_before_after_replay: bool = False
    ai_committee_reassessed: bool = False
    probability_delta_status: str = "unchanged_no_conditional_sample"
    raw_replay_inputs_available: bool = False


def is_evidence_available_as_of(
    published_or_filing_date: date | str | None,
    as_of_date: date | None,
) -> bool:
    """Return True iff evidence date is on or before as_of_date (or as_of_date is None)."""
    if as_of_date is None:
        return True
    if published_or_filing_date is None:
        return False
    if isinstance(published_or_filing_date, str):
        try:
            ev_date = date.fromisoformat(published_or_filing_date[:10])
        except ValueError:
            return False
    else:
        ev_date = published_or_filing_date
    return ev_date <= as_of_date


def slice_bundle_as_of(nse_bundle: NseHistoryBundle, as_of_date: date | None) -> NseHistoryBundle:
    """Return an ephemeral point-in-time slice with observations strictly on or before as_of_date."""
    if as_of_date is None:
        return nse_bundle
    eq = [b for b in nse_bundle.equity_bars if b.session_date <= as_of_date]
    bm = [b for b in nse_bundle.benchmark_bars if b.session_date <= as_of_date]
    latest_paise = eq[-1].close_paise if eq else nse_bundle.unadjusted_latest_close_paise
    return NseHistoryBundle(
        symbol=nse_bundle.symbol,
        benchmark_name=nse_bundle.benchmark_name,
        equity_bars=eq,
        benchmark_bars=bm,
        unadjusted_latest_close_paise=latest_paise,
        corporate_actions_count=nse_bundle.corporate_actions_count,
        adjustment_method_version=nse_bundle.adjustment_method_version,
        ephemeral_only=True,
    )


def assess_session_continuity(
    equity_dates: list[date],
    benchmark_dates: list[date],
    *,
    max_calendar_gap_days: int = MAX_CONTINUOUS_CALENDAR_GAP_DAYS,
    verified_calendar: list[TradingCalendarDay] | None = None,
) -> tuple[list[list[date]], SessionContinuityReport]:
    """Partition common trading dates into continuous segments without compressing calendar gaps.

    When `verified_calendar` is not provided, exchange-session completeness CANNOT be proven
    from the intersection of two price series and a calendar-gap heuristic alone (a session
    missing from both series can go undetected). In that case, `continuity_status` is explicitly
    `"unverified"`, `estimate_status` is `"provisional"`, and
    `satisfies_validated_forecast_contract` is `False`.
    """
    eq_set = set(equity_dates)
    bm_set = set(benchmark_dates)
    common_dates = sorted(eq_set & bm_set)
    has_verified_cal = bool(verified_calendar)

    if not common_dates:
        report = SessionContinuityReport(
            continuous=False,
            aligned_sessions=0,
            gap_count=0,
            max_gap_days=0,
            unaligned_dates_excluded=len(eq_set ^ bm_set),
            segments_count=0,
            excluded_gap_boundaries=[],
            verified_exchange_calendar=has_verified_cal,
            continuity_status="discontinuous" if has_verified_cal else "unverified",
            estimate_status="validated" if has_verified_cal else "provisional",
            satisfies_validated_forecast_contract=False,
            continuity_note="No common aligned trading sessions found between equity and benchmark.",
        )
        return [], report

    first_dt, last_dt = common_dates[0], common_dates[-1]
    interior_unaligned = sorted(
        d for d in (eq_set ^ bm_set) if first_dt < d < last_dt
    )

    verified_missing: list[date] = []
    if has_verified_cal and verified_calendar is not None:
        common_set = set(common_dates)
        verified_trading_days = sorted(
            day.session_date
            for day in verified_calendar
            if day.is_trading_day and first_dt <= day.session_date <= last_dt
        )
        verified_missing = [d for d in verified_trading_days if d not in common_set]

    segments: list[list[date]] = [[common_dates[0]]]
    gap_boundaries: list[str] = []
    max_gap_days = 0

    for prev_dt, curr_dt in zip(common_dates, common_dates[1:]):
        delta_days = (curr_dt - prev_dt).days
        if delta_days > max_gap_days:
            max_gap_days = delta_days
        has_missing_verified = any(prev_dt < m < curr_dt for m in verified_missing)
        has_missing_counterpart = any(prev_dt < u < curr_dt for u in interior_unaligned)
        if has_missing_verified:
            gap_boundaries.append(
                f"{prev_dt.isoformat()}..{curr_dt.isoformat()} (missing_verified_exchange_session)"
            )
            segments.append([curr_dt])
        elif has_missing_counterpart or (not has_verified_cal and delta_days > max_calendar_gap_days):
            reason = "unaligned_exchange_session" if has_missing_counterpart else f"calendar_gap_{delta_days}d"
            gap_boundaries.append(f"{prev_dt.isoformat()}..{curr_dt.isoformat()} ({reason})")
            segments.append([curr_dt])
        else:
            segments[-1].append(curr_dt)

    gap_count = len(gap_boundaries)
    continuous = gap_count == 0
    if has_verified_cal:
        continuity_status: Literal["verified", "unverified", "discontinuous"] = (
            "verified" if continuous else "discontinuous"
        )
        estimate_status: Literal["validated", "provisional"] = "validated"
        satisfies_contract = continuous
        note = (
            "Exchange-session continuity verified against authoritative historical trading calendar."
            if continuous
            else (
                f"Detected {gap_count} missing session(s) against authoritative trading calendar; "
                "20-session blocks computed strictly within continuous segments."
            )
        )
    else:
        continuity_status = "unverified"
        estimate_status = "provisional"
        satisfies_contract = False
        note = (
            "Provisional continuity check only (authoritative historical NSE exchange calendar unavailable): "
            f"no unaligned sessions or gaps > {max_calendar_gap_days} calendar days observed between series, "
            "but a session missing from both series cannot be detected without an authoritative calendar."
            if continuous
            else (
                f"Provisional continuity check (authoritative historical exchange calendar unavailable): "
                f"detected {gap_count} break(s); 20-session blocks computed strictly within continuous segments."
            )
        )

    report = SessionContinuityReport(
        continuous=continuous,
        aligned_sessions=len(common_dates),
        gap_count=gap_count,
        max_gap_days=max_gap_days,
        unaligned_dates_excluded=len(interior_unaligned),
        segments_count=len(segments),
        excluded_gap_boundaries=gap_boundaries,
        verified_exchange_calendar=has_verified_cal,
        continuity_status=continuity_status,
        estimate_status=estimate_status,
        satisfies_validated_forecast_contract=satisfies_contract,
        continuity_note=note,
    )
    return segments, report


def _extract_dates_from_text(text: str) -> list[date]:
    """Extract explicit calendar dates mentioned in submitted text."""
    found: list[date] = []
    # ISO YYYY-MM-DD
    for y, m, d in re.findall(r"\b(20\d{2})[-/](\d{1,2})[-/](\d{1,2})\b", text):
        try:
            found.append(date(int(y), int(m), int(d)))
        except ValueError:
            pass
    # DD-MM-YYYY or DD/MM/YYYY
    for d, m, y in re.findall(r"\b(\d{1,2})[-/](\d{1,2})[-/](20\d{2})\b", text):
        try:
            found.append(date(int(y), int(m), int(d)))
        except ValueError:
            pass
    # Month D, YYYY (e.g. December 4, 2026 / Dec 4 2026)
    month_pat = "|".join(_MONTH_MAP.keys())
    for mon, day_s, yr in re.findall(
        rf"\b({month_pat})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(20\d{{2}})\b",
        text,
        flags=re.IGNORECASE,
    ):
        try:
            found.append(date(int(yr), _MONTH_MAP[mon.lower()], int(day_s)))
        except ValueError:
            pass
    # D Month YYYY (e.g. 4 December 2026 / 04 Dec 2026)
    for day_s, mon, yr in re.findall(
        rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({month_pat})\.?,?\s+(20\d{{2}})\b",
        text,
        flags=re.IGNORECASE,
    ):
        try:
            found.append(date(int(yr), _MONTH_MAP[mon.lower()], int(day_s)))
        except ValueError:
            pass
    return found


def verify_rbi_submission_against_official(
    text: str,
    source_hint: str | None,
    official_event: VerifiedRbiRateEvent,
) -> RbiSubmissionVerification:
    """Strictly verify submitted text propositions against an independently retrieved RBI record.

    Keyword matching may trigger official RBI lookup, but NEVER establishes verification.
    Any contradiction in direction, rate, magnitude, effective date, or circular ID results
    in `contradicted`. Incomplete, ambiguous, or unrelated/rumor text remains `unverified`.
    """
    raw = (text or "").strip()
    hint = (source_hint or "").strip()
    lower = raw.lower()
    combined = f"{raw} {hint}".strip()

    matched: list[str] = []
    contradictions: list[str] = []
    missing: list[str] = []

    official_ref = official_event.reference.upper()
    official_date = date.fromisoformat(official_event.effective_date)
    official_prev = Decimal(official_event.previous_repo_pct)
    official_new = Decimal(official_event.new_repo_pct)
    official_bps = int(official_event.change_bps)
    official_delta_pct = (Decimal(abs(official_bps)) / Decimal("100")).quantize(Decimal("0.01"))
    official_dir = "hike" if official_bps > 0 else ("cut" if official_bps < 0 else "hold")

    # 1. Event identity check: must be an RBI policy repo-rate proposition, not an unrelated rumor/fraud allegation
    has_rbi_entity = bool(re.search(r"\b(rbi|reserve bank of india|mpc|monetary policy)\b", combined, re.IGNORECASE))
    has_repo_topic = bool(re.search(r"\b(repo\s+rate|policy\s+repo|laf\s+repo|liquidity\s+adjustment\s+facility)\b", lower))
    has_circular_token = bool(re.search(r"\bRBI/\d{4}-\d{2}/\d+\b", combined, re.IGNORECASE))
    is_fraud_or_rumor = bool(
        re.search(
            r"\b(fraud|scam|embezzl\w*|rumor|rumour|whistleblower|insider\s+trading|accounting\s+irregularit\w*|secretly|leaked\s+memo|money\s+laundering|sanction\w*\s+on\s+icici)\b",
            lower,
        )
    )

    if is_fraud_or_rumor and not has_repo_topic:
        return RbiSubmissionVerification(
            status="unverified",
            matched_facts=[],
            contradictions=[],
            missing_or_unverified=["unverified_rumor_or_allegation_not_rbi_repo_policy"],
            reason="submitted_text_lacks_verifiable_rbi_policy_facts",
        )

    if not (has_rbi_entity and (has_repo_topic or has_circular_token)):
        return RbiSubmissionVerification(
            status="unverified",
            matched_facts=[],
            contradictions=[],
            missing_or_unverified=["missing_rbi_repo_rate_event_identity"],
            reason="submitted_text_lacks_verifiable_rbi_policy_facts",
        )
    matched.append("event_identity:rbi_repo_rate")

    # 2. Circular ID check
    circ_ids = [c.upper() for c in re.findall(r"\bRBI/\d{4}-\d{2}/\d+\b", combined, flags=re.IGNORECASE)]
    anchor_matched = False
    for cid in circ_ids:
        if cid == official_ref:
            matched.append(f"circular_id:{official_ref}")
            anchor_matched = True
        else:
            contradictions.append(f"circular_id_mismatch:{cid}_vs_{official_ref}")

    # 3. Effective date check
    dates_found = _extract_dates_from_text(raw)
    for dt in dates_found:
        if dt == official_date:
            matched.append(f"effective_date:{official_date.isoformat()}")
            anchor_matched = True
        else:
            contradictions.append(f"effective_date_mismatch:{dt.isoformat()}_vs_{official_date.isoformat()}")

    # 4. Direction check
    hike_signal = bool(
        re.search(
            r"\b(rais(?:e|ed|es|ing)|hik(?:e|ed|es|ing)|increas(?:e|ed|es|ing)|lift(?:ed|s)?|up\s+by)\b|\+\s*\d+\s*bps",
            lower,
        )
    )
    cut_signal = bool(
        re.search(
            r"\b(cut(?:s|ting)?|lower(?:ed|s|ing)?|reduc(?:e|ed|es|ing)|decreas(?:e|ed|es|ing)|slash(?:ed|es|ing)?|down\s+by)\b|-\s*\d+\s*bps",
            lower,
        )
    )
    hold_signal = bool(
        re.search(
            r"\b(unchanged|status\s+quo|held\s+(?:steady|at|unchanged)|keeps?\s+(?:repo\s+)?(?:rate\s+)?unchanged|rate\s+hold|pause[ds]?)\b",
            lower,
        )
    )

    direction_matched = False
    if official_dir == "hike":
        if cut_signal:
            contradictions.append("direction_mismatch:submitted_cut_vs_official_hike")
        if hold_signal:
            contradictions.append("direction_mismatch:submitted_hold_vs_official_hike")
        if hike_signal and not cut_signal and not hold_signal:
            matched.append("direction:hike")
            direction_matched = True
    elif official_dir == "cut":
        if hike_signal:
            contradictions.append("direction_mismatch:submitted_hike_vs_official_cut")
        if hold_signal:
            contradictions.append("direction_mismatch:submitted_hold_vs_official_cut")
        if cut_signal and not hike_signal and not hold_signal:
            matched.append("direction:cut")
            direction_matched = True

    # 5. Magnitude check (bps)
    quant_matched = False
    bps_matches = re.findall(r"([+-]?\d+(?:\.\d+)?)\s*(?:bps|basis\s+points?)\b", lower)
    for raw_bps in bps_matches:
        try:
            val_bps = Decimal(raw_bps)
        except InvalidOperation:
            continue
        if abs(val_bps) == Decimal(abs(official_bps)):
            if (raw_bps.startswith("-") and official_bps > 0) or (raw_bps.startswith("+") and official_bps < 0):
                contradictions.append(f"magnitude_sign_mismatch:{raw_bps}_bps_vs_{official_bps}_bps")
            else:
                matched.append(f"magnitude:{official_bps}bps")
                quant_matched = True
        else:
            contradictions.append(f"magnitude_mismatch:{raw_bps}_bps_vs_{official_bps}_bps")

    # 6. Rate level check (from X% to Y%, or standalone X%)
    pair_matches = re.findall(
        r"(\d+(?:\.\d+)?)\s*%\s*(?:to|->|→|-)\s*(\d+(?:\.\d+)?)\s*%",
        raw,
        flags=re.IGNORECASE,
    )
    for prev_s, new_s in pair_matches:
        try:
            p_val, n_val = Decimal(prev_s), Decimal(new_s)
        except InvalidOperation:
            continue
        if p_val == official_prev and n_val == official_new:
            matched.append(f"rate_transition:{official_prev}%->{official_new}%")
            quant_matched = True
            if n_val > p_val and official_dir == "hike":
                direction_matched = True
        else:
            contradictions.append(
                f"rate_transition_mismatch:{p_val}%->{n_val}%_vs_{official_prev}%->{official_new}%"
            )

    # Check "by X%" (magnitude in percentage points) vs level percentages
    by_pct_matches = re.findall(r"\bby\s+(\d+(?:\.\d+)?)\s*(?:%|percentage\s+points?|pp)\b", lower)
    for delta_s in by_pct_matches:
        try:
            d_val = Decimal(delta_s)
        except InvalidOperation:
            continue
        if d_val == official_delta_pct:
            matched.append(f"magnitude_pct:{official_delta_pct}%")
            quant_matched = True
        else:
            contradictions.append(f"magnitude_pct_mismatch:{d_val}%_vs_{official_delta_pct}%")

    # Check standalone "%"-rates (excluding already-matched delta "by 0.50%")
    all_pct_matches = re.findall(r"(?<!by\s)(\d+(?:\.\d+)?)\s*%", lower)
    for pct_s in all_pct_matches:
        try:
            val = Decimal(pct_s)
        except InvalidOperation:
            continue
        if val == official_delta_pct and delta_s_in_by(lower, pct_s):
            continue
        if val == official_new:
            matched.append(f"new_rate:{official_new}%")
            quant_matched = True
        elif val == official_prev:
            matched.append(f"previous_rate:{official_prev}%")
        else:
            contradictions.append(f"rate_level_mismatch:{val}%_vs_official_{official_prev}%->{official_new}%")

    if contradictions:
        return RbiSubmissionVerification(
            status="contradicted",
            matched_facts=sorted(set(matched)),
            contradictions=sorted(set(contradictions)),
            missing_or_unverified=[],
            reason="submitted_text_contradicts_official_rbi_circular",
        )

    if not direction_matched:
        missing.append("missing_confirmed_policy_direction")
    if not quant_matched:
        missing.append("missing_confirmed_rate_or_bps_magnitude")
    if not anchor_matched:
        missing.append("missing_official_date_or_circular_reference")

    if is_fraud_or_rumor:
        missing.append("unverified_allegation_mixed_with_policy_keywords")

    if missing:
        return RbiSubmissionVerification(
            status="unverified",
            matched_facts=sorted(set(matched)),
            contradictions=[],
            missing_or_unverified=missing,
            reason="submitted_text_lacks_verifiable_rbi_policy_facts",
        )

    return RbiSubmissionVerification(
        status="verified",
        matched_facts=sorted(set(matched)),
        contradictions=[],
        missing_or_unverified=[],
        reason="verified_rbi_official_circular",
    )


def delta_s_in_by(lower_text: str, pct_s: str) -> bool:
    return bool(re.search(rf"\bby\s+{re.escape(pct_s)}\s*%", lower_text))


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
    as_of_date: date | None = None,
    verified_calendar: list[TradingCalendarDay] | None = None,
) -> RealPilotResult:
    """Execute rights-enforced real-data pilot for ICICIBANK vs NIFTY 50."""
    reg = register or get_default_register()
    reg.require_operations_permitted("nse_mcp_bhavcopy", ("retrieval", "derived_output", "display_export"))

    raw_nse = nse_bundle or fetch_nse_equity_and_benchmark(symbol="ICICIBANK", register=reg)
    nse = slice_bundle_as_of(raw_nse, as_of_date)
    raw_sec = sec_filing or fetch_latest_20f_exposure(symbol="ICICIBANK", register=reg)
    raw_gdelt = gdelt_summary or fetch_gdelt_narrative_metadata(company_name="ICICI Bank", register=reg)

    # P3: Point-in-time filtering across SEC filings and GDELT metadata
    sec: SecFilingExtraction | None = raw_sec
    sec_availability_status = "available"
    if sec is not None and as_of_date is not None:
        if not is_evidence_available_as_of(sec.filing_date, as_of_date):
            sec = None
            sec_availability_status = "unavailable_for_as_of_cutoff"

    gdelt = raw_gdelt
    if (
        as_of_date is not None
        and gdelt.status == "available"
        and as_of_date < datetime.now(timezone.utc).date()
    ):
        gdelt = GdeltNarrativeSummary(
            company_query=gdelt.company_query,
            status="unavailable_for_as_of_cutoff",
            article_count=0,
            unique_domains=0,
            average_tone=None,
            origin_clusters=[],
            attribution=gdelt.attribution,
            reason=f"GDELT live metadata excluded for historical cutoff {as_of_date.isoformat()}.",
        )

    as_of_dt = (
        datetime(as_of_date.year, as_of_date.month, as_of_date.day, 23, 59, 59, tzinfo=timezone.utc)
        if as_of_date is not None
        else datetime.now(timezone.utc)
    )
    eq_by_date = {b.session_date: b for b in nse.equity_bars}
    bm_by_date = {b.session_date: b for b in nse.benchmark_bars}
    segments, continuity = assess_session_continuity(
        list(eq_by_date.keys()),
        list(bm_by_date.keys()),
        verified_calendar=verified_calendar,
    )

    all_common_dates = [d for seg in segments for d in seg]
    if not all_common_dates:
        raise ValueError("Insufficient aligned NSE sessions for ICICIBANK vs NIFTY50.")

    eq_bars = [eq_by_date[d] for d in all_common_dates]
    bm_bars = [bm_by_date[d] for d in all_common_dates]

    # Evaluate non-overlapping 20-session blocks strictly within each continuous segment
    all_blocks = []
    for seg_dates in segments:
        if len(seg_dates) < 21:
            continue
        seg_cal = [
            TradingCalendarDay(
                exchange="NSE",
                session_date=d,
                is_trading_day=True,
                session_type="regular",
                is_synthetic=False,
            )
            for d in seg_dates
        ]
        seg_aligned = align_price_series(
            [eq_by_date[d] for d in seg_dates],
            seg_cal,
            company_id="ICICIBANK",
            benchmark_bars=[bm_by_date[d] for d in seg_dates],
            benchmark_id="NIFTY50",
            as_of=as_of_dt,
        )
        all_blocks.extend(evaluate_non_overlapping_blocks(seg_aligned, horizon_sessions=20))

    n = len(all_blocks)
    k = sum(1 for b in all_blocks if b.success)

    # P1: Enforce approved minimum of 12 valid non-overlapping windows; never substitute 0.5
    if n >= MIN_HISTORICAL_WINDOWS:
        p: Decimal | None = Decimal(k + 1) / Decimal(n + 2)
        historical_estimate_status = continuity.estimate_status
    else:
        p = None
        historical_estimate_status = "insufficient_sample"

    # Prospective forecast abstains honestly when future exchange holiday calendar is unavailable
    prospective = build_deterministic_forecast(
        forecast_id="fc_real_icici_check",
        run_id="run_real_icici_check",
        company_id="ICICIBANK",
        equity_bars=eq_bars,
        calendar=[],
        benchmark_bars=bm_bars,
        benchmark_id="NIFTY50",
        as_of=as_of_dt,
        committed_at=as_of_dt,
    )

    latest_session = all_common_dates[-1]
    sample_range = f"{all_common_dates[0].isoformat()}..{latest_session.isoformat()}"

    candidate_claims: list[ClaimRecord] = [sec.claim] if sec is not None else []
    ev_map: dict[str, EvidenceRecord] = {sec.evidence.evidence_id: sec.evidence} if sec is not None else {}
    cl_ev_map: dict[str, list[str]] = {sec.claim.claim_id: [sec.evidence.evidence_id]} if sec is not None else {}

    allowed_claims, excluded_sources = filter_claims_for_model_transfer(
        candidate_claims, cl_ev_map, ev_map, reg
    )
    excluded_set = set(excluded_sources) | {"nse_mcp_bhavcopy", "rbi_official"}

    nse_entry = reg.get("nse_mcp_bhavcopy")
    # Export strictly strips raw NSE OHLCV arrays per NSE Copyright Policy
    export_payload = {
        "symbol": "ICICIBANK",
        "benchmark_id": "NIFTY50",
        "data_mode": "real",
        "aligned_sessions": len(all_common_dates),
        "latest_session": latest_session.isoformat(),
        "sample_range": sample_range,
        "continuity": continuity.to_dict(),
        "historical_blocks": {
            "k": k,
            "n": n,
            "p": str(p) if p is not None else None,
            "min_required_windows": MIN_HISTORICAL_WINDOWS,
            "status": historical_estimate_status,
            "satisfies_validated_forecast_contract": (
                n >= MIN_HISTORICAL_WINDOWS and continuity.satisfies_validated_forecast_contract
            ),
            "method_version": FORECAST_METHOD_VERSION,
        },
        "prospective_forecast": {
            "status": prospective.status,
            "p": None,
            "abstain_reason": prospective.abstain_reason,
        },
        "corporate_actions": {
            "count": nse.corporate_actions_count,
            "method": nse.adjustment_method_version,
        },
        "sec_availability_status": sec_availability_status,
        "raw_prices_redacted": True,
        "attributions": [
            e
            for e in [
                nse_entry.attribution_text if nse_entry else None,
                sec.evidence.canonical_locator if sec is not None else None,
                gdelt.attribution if gdelt.status == "available" else None,
            ]
            if e
        ],
    }

    return RealPilotResult(
        symbol="ICICIBANK",
        benchmark_id="NIFTY50",
        aligned_sessions=len(all_common_dates),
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
        model_transfer_excluded_sources=sorted(excluded_set),
        export_payload=export_payload,
        latest_session=latest_session,
        continuity=continuity,
        historical_estimate_status=historical_estimate_status,
        sec_availability_status=sec_availability_status,
    )


def evaluate_genuine_rbi_shock(
    *,
    sec_filing: SecFilingExtraction,
    rbi_event: VerifiedRbiRateEvent | None = None,
    register: SourceRightsRegister | None = None,
    baseline_as_of: date | None = None,
    baseline_forecast_abstained: bool | None = None,
    raw_replay_inputs_available: bool = False,
) -> GenuineShockAssessment:
    """Pair verified RBI +50 bps repo hike (MS-01) with ICICI Form 20-F loan pricing exposure."""
    reg = register or get_default_register()
    reg.require_operations_permitted("rbi_official", ("retrieval", "derived_output", "display_export"))
    ev = rbi_event or verify_rbi_repo_hike_event(register=reg)

    event_date = date.fromisoformat(ev.effective_date)
    if baseline_as_of is not None and event_date > baseline_as_of:
        chronology_status = "post_cutoff_intervention"
        valid_before_after_replay = bool(raw_replay_inputs_available)
        if raw_replay_inputs_available:
            chronology_note = (
                f"Valid post-cutoff intervention: RBI circular date ({ev.effective_date}) is after "
                f"the baseline point-in-time cutoff ({baseline_as_of.isoformat()})."
            )
        else:
            chronology_note = (
                f"Post-cutoff chronology ({ev.effective_date} > {baseline_as_of.isoformat()}), "
                "but raw NSE price replay inputs are not retained (ephemeral-only rights); "
                "full controlled numerical replay is unavailable (valid_before_after_replay = false)."
            )
    else:
        chronology_status = "historical_event_assessment"
        valid_before_after_replay = False
        cutoff_label = baseline_as_of.isoformat() if baseline_as_of is not None else "latest available session"
        chronology_note = (
            f"Historical event assessment: RBI circular date ({ev.effective_date}) is on or before "
            f"the baseline cutoff ({cutoff_label}); not treated as unseen post-cutoff information."
        )

    if baseline_forecast_abstained is True:
        p_delta: Decimal | None = None
        prob_delta_status = "undefined_abstained_forecast"
        prob_limitation = (
            "Prospective forecast is abstained (future NSE holiday calendar unverified); "
            "probability delta is undefined (None), not 0.00."
        )
    else:
        p_delta = Decimal("0")
        prob_delta_status = "unchanged_no_conditional_sample"
        prob_limitation = (
            "No validated conditional rate-hike reference class (n >= 12); "
            "unconditional forecast p remains unchanged (delta = 0)."
        )

    summary = (
        f"Verified {ev.reference} ({ev.effective_date}): RBI raised policy repo rate by +{ev.change_bps} bps "
        f"({ev.previous_repo_pct}% -> {ev.new_repo_pct}%). {chronology_note} "
        f"Paired with {sec_filing.symbol} Form 20-F ({sec_filing.filing_date}), external-benchmark floating-rate "
        "retail/MSME loans linked to the RBI repo rate reprice at least quarterly (asset-side yield support), "
        "while deposit funding-cost repricing, margin lag, and borrower credit-quality pressure under tighter "
        "liquidity remain uncertain."
    )
    return GenuineShockAssessment(
        event=ev,
        exposure_claim=sec_filing.claim,
        admitted_as_intervention=True,
        p_delta=p_delta,
        financial_impact_status="unavailable_no_validated_exposure_model",
        analytical_summary=summary,
        limitations=[
            prob_limitation,
            "Quantitative NIM/stress rupee impact is unavailable without a validated bank balance-sheet elasticity model.",
            "RBI model_transfer permission is unknown; RBI text is excluded from unpaid Gemini transfer (ai_committee_reassessed = false).",
            chronology_note,
        ],
        chronology_status=chronology_status,
        valid_before_after_replay=valid_before_after_replay,
        ai_committee_reassessed=False,
        probability_delta_status=prob_delta_status,
        raw_replay_inputs_available=raw_replay_inputs_available,
    )
