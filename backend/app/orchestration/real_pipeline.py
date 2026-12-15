"""Two-path rights-aware real-market research orchestration for ICICI Bank (TASK 020A / 020A.1).

Path A — Local deterministic intelligence:
  - NSE MCP historical prices & corporate actions (ephemeral in-memory only; never persisted or exported raw)
  - NIFTY 50 alignment, exchange-session continuity check (explicitly provisional without verified calendar)
  - Historical outperformance estimate enforcing minimum n >= 12 non-overlapping windows (p = None when n < 12)
  - Honest prospective forecast abstention when future NSE holiday calendar is unverified
  - Deterministic paper portfolio risk evaluation (100% virtual cash; zero fabricated market prices)
  - Official RBI circular verification with strict proposition-level matching (no AI transfer)

Path B — External AI research (strictly rights-filtered):
  - Receives ONLY independently rights-cleared, point-in-time eligible claims (SEC EDGAR Form 20-F)
  - Zero raw NSE OHLCV bars, zero NSE-derived statistics, and zero RBI text cross the unpaid Gemini boundary
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
import re
from typing import Any, Callable
import uuid

from backend.app.agents.adapter import ModelAdapter
from backend.app.compliance.quarantine import detect_prompt_injection
from backend.app.config import Settings
from backend.app.orchestration.committee import CommitteeRequest, CommitteeResult, run_research_committee
from backend.app.orchestration.shocks import compare_bundles, risk_input_hash
from backend.app.policy import InstitutionalPolicy
from backend.app.quant.forecast import FORECAST_METHOD_VERSION, evaluate_non_overlapping_blocks
from backend.app.quant.returns import align_price_series
from backend.app.records.db import connect, transaction
from backend.app.records.hashing import canonical_hash
from backend.app.records.repository import ResearchRepository
from backend.app.risk.engine import CompanyRiskInput, RiskEvaluationResult, evaluate_portfolio
from backend.app.schemas.evidence import ClaimRecord, EvidenceFlags, EvidenceRecord
from backend.app.schemas.forecast import Forecast
from backend.app.schemas.risk import ModelMode
from backend.app.schemas.runs import ApiError, ResearchRun, ShockEvent
from backend.app.sources.gdelt import GdeltNarrativeSummary, fetch_gdelt_narrative_metadata
from backend.app.sources.import_csv import TradingCalendarDay
from backend.app.sources.nse_mcp import NseHistoryBundle, fetch_nse_equity_and_benchmark
from backend.app.sources.rbi_policy import (
    RbiVerificationError,
    VerifiedRbiRateEvent,
    verify_rbi_repo_hike_event,
)
from backend.app.sources.real_pilot import (
    ICICI_REAL_COMPANY_METADATA,
    MIN_HISTORICAL_WINDOWS,
    RealPilotResult,
    assess_session_continuity,
    evaluate_genuine_rbi_shock,
    is_evidence_available_as_of,
    run_icici_real_pilot,
    slice_bundle_as_of,
    verify_rbi_submission_against_official,
)
from backend.app.sources.registry import SourceRightsRegister, get_default_register, get_v2_public_register
from backend.app.sources.sec_edgar import (
    SecEdgarError,
    SecFilingExtraction,
    fetch_latest_20f_exposure,
)

SUPPORTED_REAL_COMPANIES: frozenset[str] = frozenset({"ICICIBANK"})
ICICI_ISIN = "INE090A01021"

_RBI_SHOCK_PATTERN = re.compile(
    r"\b(rbi|reserve bank of india|repo rate|mpc|monetary policy|rbi/2026-27/322|50\s*bps|6\.00%)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RealDataProviders:
    """Injectable provider callables for offline testing and live execution."""

    fetch_nse: Callable[..., NseHistoryBundle] = fetch_nse_equity_and_benchmark
    fetch_sec: Callable[..., SecFilingExtraction] = fetch_latest_20f_exposure
    fetch_gdelt: Callable[..., GdeltNarrativeSummary] = fetch_gdelt_narrative_metadata
    verify_rbi: Callable[..., VerifiedRbiRateEvent] = verify_rbi_repo_hike_event


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def get_supported_real_companies() -> list[dict[str, Any]]:
    """Return the rights-cleared real-market company catalog (ICICI Bank pilot only)."""
    return [dict(ICICI_REAL_COMPANY_METADATA)]


def is_rbi_policy_shock_text(text: str, source_hint: str | None = None) -> bool:
    """Detect whether untrusted text mentions RBI/repo keywords to trigger official lookup.

    NOTE: Keyword detection ONLY triggers official RBI verification; it NEVER establishes
    verification on its own. Proposition verification is enforced by
    `verify_rbi_submission_against_official`.
    """
    combined = f"{text or ''} {source_hint or ''}"
    return bool(_RBI_SHOCK_PATTERN.search(combined))


def _sync_real_source_registry(
    repo: ResearchRepository,
    register: SourceRightsRegister,
    checked_at: datetime,
    health_overrides: dict[str, str] | None = None,
) -> None:
    """Persist metadata for real-data providers without storing any raw restricted content."""
    overrides = health_overrides or {}
    for source_entry in register.list_sources():
        if source_entry.source_id not in ("nse_mcp_bhavcopy", "sec_edgar", "gdelt_metadata", "rbi_official"):
            continue
        repo.upsert_source(
            source_id=source_entry.source_id,
            provider=source_entry.provider,
            terms_version=source_entry.terms_version or "unknown",
            rights=source_entry.permissions.model_dump(mode="json"),
            health=overrides.get(source_entry.source_id, "ok"),
            checked_at=checked_at,
        )


def _ensure_icici_company_row(
    repo: ResearchRepository,
    *,
    sector_evidence: EvidenceRecord | None,
    register: SourceRightsRegister | None = None,
) -> None:
    """Ensure ICICIBANK company row exists without fabricating verified evidence (P9)."""
    if sector_evidence is not None:
        repo.save_evidence(sector_evidence, register=register)
    with connect(repo.db_path) as conn, transaction(conn):
        conn.execute(
            """
            INSERT OR IGNORE INTO companies (
                company_id, symbol, isin, exchange, sector, sector_evidence_id
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                "ICICIBANK",
                "ICICIBANK",
                ICICI_ISIN,
                "NSE",
                ICICI_REAL_COMPANY_METADATA["sector"],
                sector_evidence.evidence_id if sector_evidence is not None else None,
            ),
        )


def _compute_nse_local_summary(
    nse_bundle: NseHistoryBundle,
    as_of_date: date | None,
    *,
    verified_calendar: list[TradingCalendarDay] | None = None,
) -> dict[str, Any]:
    """Compute Path A local deterministic NSE metrics even if SEC EDGAR is unavailable."""
    sliced = slice_bundle_as_of(nse_bundle, as_of_date)
    eq_by_date = {b.session_date: b for b in sliced.equity_bars}
    bm_by_date = {b.session_date: b for b in sliced.benchmark_bars}
    segments, continuity = assess_session_continuity(
        list(eq_by_date.keys()),
        list(bm_by_date.keys()),
        verified_calendar=verified_calendar,
    )
    all_common_dates = [d for seg in segments for d in seg]
    if not all_common_dates:
        raise ValueError("Insufficient aligned NSE sessions for ICICIBANK vs NIFTY50.")

    as_of_dt = (
        datetime(as_of_date.year, as_of_date.month, as_of_date.day, 23, 59, 59, tzinfo=timezone.utc)
        if as_of_date is not None
        else _utc_now()
    )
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
        estimate_status = continuity.estimate_status
    else:
        p = None
        estimate_status = "insufficient_sample"

    latest_session = all_common_dates[-1]
    sample_range = f"{all_common_dates[0].isoformat()}..{latest_session.isoformat()}"
    return {
        "k": k,
        "n": n,
        "p": p,
        "estimate_status": estimate_status,
        "aligned_sessions": len(all_common_dates),
        "latest_session": latest_session,
        "sample_range": sample_range,
        "continuity": continuity,
        "corporate_actions_count": sliced.corporate_actions_count,
        "adjustment_method_version": sliced.adjustment_method_version,
    }


def _build_abstained_real_forecast(
    *,
    run_id: str,
    company_id: str,
    k: int,
    n: int,
    sample_range: str,
    reference_date: date,
) -> Forecast:
    """Create an explicitly abstained prospective forecast preserving historical k/n audit metadata."""
    return Forecast(
        forecast_id=_new_id("fc"),
        run_id=run_id,
        company_id=company_id,
        event=f"{company_id} 20-session split-adjusted price return > NIFTY50",
        benchmark_id="NIFTY50",
        basis="split_adjusted_price_vs_benchmark",
        reference_date=reference_date,
        start_date=None,
        target_date=None,
        committed_at=None,
        p=None,
        k=k,
        n=n,
        method_version=FORECAST_METHOD_VERSION,
        sample_range=sample_range,
        rationale_ids=[],
        status="abstained",
        abstain_reason="future_nse_trading_calendar_unverified",
    )


def _build_historical_estimate_payload(
    *,
    k: int,
    n: int,
    p: Decimal | None,
    estimate_status: str,
    aligned_sessions: int,
    sample_range: str,
    latest_session: date,
    corporate_actions_count: int,
    adjustment_method_version: str,
    continuity_dict: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build explicit historical outperformance statistics strictly separated from prospective forecast."""
    satisfies_contract = bool(
        p is not None
        and n >= MIN_HISTORICAL_WINDOWS
        and (continuity_dict or {}).get("satisfies_validated_forecast_contract") is True
    )
    return {
        "k": k,
        "n": n,
        "p": str(p) if p is not None else None,
        "p_pct": f"{(p * Decimal('100')):.1f}%" if p is not None else None,
        "status": estimate_status,
        "min_required_windows": MIN_HISTORICAL_WINDOWS,
        "satisfies_validated_forecast_contract": satisfies_contract,
        "aligned_sessions": aligned_sessions,
        "sample_range": sample_range,
        "latest_session": latest_session.isoformat(),
        "benchmark_id": "NIFTY50",
        "basis": "split_adjusted_price_vs_benchmark",
        "method_version": FORECAST_METHOD_VERSION,
        "corporate_actions_count": corporate_actions_count,
        "adjustment_method_version": adjustment_method_version,
        "continuity": continuity_dict,
        "is_prospective_forecast": False,
    }


def _collect_real_attributions(
    register: SourceRightsRegister,
    sec: SecFilingExtraction | None,
    gdelt: GdeltNarrativeSummary | None,
    rbi_event: VerifiedRbiRateEvent | None = None,
) -> list[str]:
    nse_entry = register.get("nse_mcp_bhavcopy")
    rbi_entry = register.get("rbi_official")
    items = [
        nse_entry.attribution_text if nse_entry else None,
        f"SEC EDGAR Form 20-F ({sec.accession_number}): {sec.evidence.canonical_locator}" if sec else None,
        gdelt.attribution if gdelt and gdelt.status == "available" and gdelt.attribution else None,
        (
            f"{rbi_entry.attribution_text} ({rbi_event.reference}, {rbi_event.effective_date})"
            if rbi_event and rbi_entry
            else None
        ),
    ]
    return [item for item in items if item]


def execute_real_research_run(
    *,
    repo: ResearchRepository,
    run_id: str,
    session_id: str,
    company_id: str,
    as_of: datetime,
    model_mode: ModelMode,
    settings: Settings,
    register: SourceRightsRegister | None = None,
    policy: InstitutionalPolicy = InstitutionalPolicy(),
    adapter_override: ModelAdapter | None = None,
    providers: RealDataProviders | None = None,
    deterministic_only: bool = False,
    fail_before_commit: bool = False,
    shock_raw_text: str | None = None,
    shock_source_hint: str | None = None,
) -> dict[str, Any]:
    """Execute a rights-aware two-path real-market research run for ICICIBANK."""
    from backend.app.orchestration.pipeline import build_model_adapter

    as_of_dt = as_of if as_of.tzinfo is not None else as_of.replace(tzinfo=timezone.utc)
    reg = register or get_v2_public_register()
    prov = providers or RealDataProviders()

    def _stage(stage: str, status: str, stage_status: str, msg: str) -> None:
        repo.update_run_stage(
            run_id=run_id,
            session_id=session_id,
            stage=stage,  # type: ignore[arg-type]
            status=status,  # type: ignore[arg-type]
            stage_status=stage_status,  # type: ignore[arg-type]
            sanitized_message=msg,
        )

    intent = repo.get_run_bundle(run_id, session_id=session_id)
    intent_manifest = intent.get("manifest") or {}
    if intent["run"].parent_id:
        return execute_real_market_shock(
            repo=repo,
            run_id=run_id,
            session_id=session_id,
            parent_run_id=intent["run"].parent_id,
            as_of=as_of_dt,
            settings=settings,
            register=reg,
            policy=policy,
            providers=prov,
            shock_raw_text=shock_raw_text,
            shock_source_hint=shock_source_hint,
        )

    if company_id not in SUPPORTED_REAL_COMPANIES:
        raise ValueError(
            f"Unsupported real-market company '{company_id}'. "
            f"Rights-cleared pilot currently supports: {sorted(SUPPORTED_REAL_COMPANIES)}."
        )

    _stage("compliance", "running", "started", "ingesting: retrieving rights-cleared NSE, SEC EDGAR, and GDELT sources")

    # Enforce default-deny rights fail-closed for retrieval, derived_output, display, export, and storage
    reg.require_operations_permitted("nse_mcp_bhavcopy", ("retrieval", "derived_output", "display"))
    reg.require_operations_permitted("sec_edgar", ("retrieval", "storage", "derived_output", "display"))

    nse_bundle = prov.fetch_nse(symbol=company_id, register=reg)
    explicit_as_of_date = as_of_dt.date() if intent_manifest.get("explicit_as_of") else None

    sec_filing: SecFilingExtraction | None = None
    sec_error: str | None = None
    sec_availability_status = "available"
    try:
        raw_sec = prov.fetch_sec(symbol=company_id, register=reg)
        # P3: Point-in-time cutoff enforcement on SEC filings
        if explicit_as_of_date is not None and not is_evidence_available_as_of(raw_sec.filing_date, explicit_as_of_date):
            sec_filing = None
            sec_availability_status = "unavailable_for_as_of_cutoff"
            sec_error = (
                f"SEC filing date {raw_sec.filing_date} is after requested historical cutoff "
                f"{explicit_as_of_date.isoformat()}; excluded for point-in-time integrity."
            )
        else:
            sec_filing = raw_sec
    except SecEdgarError as exc:
        sec_error = str(exc)
        sec_availability_status = "unavailable"

    gdelt_summary = prov.fetch_gdelt(company_name="ICICI Bank", register=reg)
    # P3: Exclude live GDELT metadata when running a historical as_of cutoff
    if (
        explicit_as_of_date is not None
        and gdelt_summary.status == "available"
        and explicit_as_of_date < _utc_now().date()
    ):
        gdelt_summary = GdeltNarrativeSummary(
            company_query=gdelt_summary.company_query,
            status="unavailable_for_as_of_cutoff",
            article_count=0,
            unique_domains=0,
            average_tone=None,
            origin_clusters=[],
            attribution=gdelt_summary.attribution,
            reason=f"GDELT live metadata excluded for historical cutoff {explicit_as_of_date.isoformat()}.",
        )

    _sync_real_source_registry(
        repo,
        reg,
        as_of_dt,
        health_overrides={
            "nse_mcp_bhavcopy": "ok",
            "sec_edgar": "ok" if sec_filing is not None else "degraded",
            "gdelt_metadata": "ok" if gdelt_summary.status == "available" else "degraded",
            "rbi_official": "ok",
        },
    )

    # Path A — Local deterministic NSE alignment, continuity check, and historical estimate
    _stage("quant", "running", "started", "quant: computing local NSE alignment, continuity check, and historical estimate")

    admitted_evidence: list[EvidenceRecord] = []
    admitted_claims: list[ClaimRecord] = []
    run_claims: list[dict[str, str]] = []
    evidence_decisions: list[dict[str, Any]] = []
    allowed_for_ai: list[ClaimRecord] = []
    excluded_from_ai: list[str] = ["nse_mcp_bhavcopy", "rbi_official"]

    if sec_filing is not None:
        pilot: RealPilotResult = run_icici_real_pilot(
            nse_bundle=nse_bundle,
            sec_filing=sec_filing,
            gdelt_summary=gdelt_summary,
            register=reg,
            as_of_date=explicit_as_of_date,
        )
        effective_as_of_date = explicit_as_of_date or pilot.latest_session or as_of_dt.date()
        latest_session = pilot.latest_session or effective_as_of_date
        hist_k, hist_n, hist_p = pilot.historical_k, pilot.historical_n, pilot.historical_p
        hist_status = pilot.historical_estimate_status
        aligned_sessions = pilot.aligned_sessions
        sample_range = pilot.sample_range
        continuity_dict = pilot.continuity.to_dict() if pilot.continuity else None
        ca_count = pilot.corporate_actions_count
        ca_method = pilot.adjustment_method_version
        allowed_for_ai = list(pilot.model_transfer_allowed_claims)
        excluded_from_ai = sorted(set(pilot.model_transfer_excluded_sources) | {"nse_mcp_bhavcopy", "rbi_official"})

        _ensure_icici_company_row(repo, sector_evidence=sec_filing.evidence, register=reg)
        admitted_evidence.append(sec_filing.evidence)
        admitted_claims.append(sec_filing.claim)
        repo.save_claim(sec_filing.claim, evidence_ids=[sec_filing.evidence.evidence_id])
        run_claims.append({
            "claim_id": sec_filing.claim.claim_id,
            "admission_status": "verified",
            "reason": "admitted_verified_fact",
        })
        evidence_decisions.append({
            "evidence_id": sec_filing.evidence.evidence_id,
            "claim_id": sec_filing.claim.claim_id,
            "status": "verified",
            "reason": "verified_sec_edgar_form_20f",
            "origin_cluster": sec_filing.evidence.origin_cluster,
        })
    else:
        local_stats = _compute_nse_local_summary(nse_bundle, explicit_as_of_date)
        effective_as_of_date = explicit_as_of_date or local_stats["latest_session"]
        latest_session = local_stats["latest_session"]
        hist_k, hist_n, hist_p = local_stats["k"], local_stats["n"], local_stats["p"]
        hist_status = local_stats["estimate_status"]
        aligned_sessions = local_stats["aligned_sessions"]
        sample_range = local_stats["sample_range"]
        continuity_dict = local_stats["continuity"].to_dict()
        ca_count = local_stats["corporate_actions_count"]
        ca_method = local_stats["adjustment_method_version"]
        # P9: Never fabricate verified sec_edgar evidence when SEC is unavailable or excluded
        _ensure_icici_company_row(repo, sector_evidence=None)

    _stage(
        "compliance",
        "running",
        "completed",
        f"verifying: admitted {len(admitted_claims)} rights-cleared claim(s); NSE prices isolated locally",
    )

    forecast = _build_abstained_real_forecast(
        run_id=run_id,
        company_id=company_id,
        k=hist_k,
        n=hist_n,
        sample_range=sample_range,
        reference_date=effective_as_of_date,
    )
    historical_estimate = _build_historical_estimate_payload(
        k=hist_k,
        n=hist_n,
        p=hist_p,
        estimate_status=hist_status,
        aligned_sessions=aligned_sessions,
        sample_range=sample_range,
        latest_session=latest_session,
        corporate_actions_count=ca_count,
        adjustment_method_version=ca_method,
        continuity_dict=continuity_dict,
    )

    snapshot_hash = canonical_hash({
        "company_id": company_id,
        "data_mode": "real",
        "as_of": effective_as_of_date.isoformat(),
        "sample_range": sample_range,
        "aligned_sessions": aligned_sessions,
        "sec_accession": sec_filing.accession_number if sec_filing else None,
        "gdelt_status": gdelt_summary.status,
    })
    feature_hash = canonical_hash({
        "snapshot_hash": snapshot_hash,
        "historical_k": hist_k,
        "historical_n": hist_n,
        "historical_p": str(hist_p) if hist_p is not None else None,
        "historical_status": hist_status,
        "prospective_status": forecast.status,
        "continuity_gaps": (continuity_dict or {}).get("gap_count", 0),
    })
    _stage(
        "quant",
        "running",
        "completed",
        f"quant: historical k={hist_k}/n={hist_n} (status={hist_status}); prospective forecast abstained",
    )

    # Path B — External AI Committee (strictly rights-filtered; ZERO NSE or RBI data transferred)
    missing_categories: list[str] = ["nse_prices_excluded_from_ai_transfer"]
    if sec_filing is None:
        missing_categories.append(
            "sec_edgar_unavailable_for_as_of_cutoff"
            if sec_availability_status == "unavailable_for_as_of_cutoff"
            else "sec_edgar_filings_unavailable"
        )
    if gdelt_summary.status != "available":
        missing_categories.append("narrative_metadata_unavailable")

    all_arguments = []
    challenges_serialized: list[dict[str, Any]] = []
    judge_thesis = None
    committee_errors: list[dict[str, Any]] = []
    committee_calls = 0
    committee_retries = 0
    input_tokens = 0
    output_tokens = 0
    active_model_id = settings.gemini_model if model_mode == "live" else "mock-deterministic-v1"
    api_error: ApiError | None = None

    # Re-evaluate at the dispatch boundary; policy may have changed after the
    # worker dequeued this run.
    reg = repo.current_register()
    if not reg.is_operation_permitted("sec_edgar", "model_transfer"):
        allowed_for_ai = []
    if model_mode == "live":
        destination = "gemini_paid" if settings.enable_real_ai_transfer else "gemini_unpaid"
        if not settings.enable_real_ai_transfer or not all(
            reg.is_destination_transfer_permitted(
                source_id, destination, real_ai_transfer_enabled=settings.enable_real_ai_transfer
            ) for source_id in {"sec_edgar"}
        ):
            allowed_for_ai = []
    if not deterministic_only and allowed_for_ai:
        research_context_mode = "restricted_context_ai_research"
        _stage(
            "committee_initial",
            "running",
            "started",
            "analyzing: running AI committee on rights-cleared SEC context only (NSE & RBI excluded)",
        )
        adapter = build_model_adapter(
            model_mode=model_mode,
            settings=settings,
            adapter_override=adapter_override,
        )
        active_model_id = getattr(adapter, "model_id", active_model_id)
        # CRITICAL RIGHTS BOUNDARY: allowed_forecast_ids=[] and allowed_calc_ids=[] ensure
        # ZERO NSE-derived statistics (k, n, p) cross into unpaid Gemini prompts.
        committee_req = CommitteeRequest(
            run_id=run_id,
            company_id=company_id,
            as_of=effective_as_of_date,
            snapshot_id=snapshot_hash,
            allowed_claims=allowed_for_ai,
            allowed_calc_ids=[],
            allowed_forecast_ids=[],
            missing_categories=missing_categories,
            prompt_version="v1",
        )
        committee_res: CommitteeResult = run_research_committee(committee_req, adapter)
        all_arguments = list(committee_res.initial_arguments.values())
        challenges_serialized = [c.model_dump(mode="json") for c in committee_res.challenges]
        judge_thesis = committee_res.judge_thesis
        committee_errors = [e.model_dump(mode="json") for e in committee_res.errors]
        committee_calls = len(committee_res.call_records)
        committee_retries = committee_res.retries_used
        input_tokens = committee_res.input_tokens
        output_tokens = committee_res.output_tokens
        if committee_res.errors:
            api_error = ApiError(
                code=committee_res.errors[-1].category,
                message=committee_res.errors[-1].message,
                stage="judge",
                retryable=False,
                request_id=_new_id("err"),
            )
        _stage(
            "committee_challenge",
            "running",
            "completed" if len(committee_res.challenges) == 3 else "failed",
            f"challenging: {len(committee_res.challenges)} cross-examinations completed",
        )
        _stage(
            "judge",
            "running",
            "completed" if judge_thesis is not None else "failed",
            f"adjudicating: committee outcome={committee_res.outcome}",
        )
        terminal_status = (
            "partial"
            if committee_res.outcome == "partial" or sec_filing is None
            else "failed"
            if committee_res.outcome == "failed"
            else "completed"
        )
        manifest_outcome = "abstained" if terminal_status == "completed" else terminal_status
    else:
        research_context_mode = "deterministic_only"
        _stage(
            "committee_initial",
            "running",
            "skipped",
            "deterministic_only: AI committee skipped (no model-transferable filings or deterministic mode)",
        )
        terminal_status = "partial" if sec_filing is None else "completed"
        manifest_outcome = "partial" if sec_filing is None else "abstained"

    # Independent Risk Engine (P6 & P9: NEVER fabricate price_paise or link SEC evidence as price_evidence_id)
    _stage("risk", "running", "started", "risk: evaluating deterministic portfolio constraints (abstained forecast)")
    risk_input = CompanyRiskInput(
        company_id=company_id,
        sector=ICICI_REAL_COMPANY_METADATA["sector"],
        sector_verified=(sec_filing is not None),
        price_paise=None,
        price_evidence_id=None,
        forecast=forecast,
        has_admitted_filing_fact=sec_filing is not None,
        has_admitted_narrative_fact=gdelt_summary.status == "available",
        has_material_contradiction=False,
        judge_abstained=(judge_thesis is None or judge_thesis.status == "abstained"),
        judge_thesis=judge_thesis,
    )
    portfolio_input_hash = risk_input_hash(risk_input, policy, as_of_dt)
    risk_result: RiskEvaluationResult = evaluate_portfolio(
        portfolio_id=_new_id("pf"),
        run_id=run_id,
        company_inputs=[risk_input],
        valuation_at=as_of_dt,
        data_mode="real",
        policy=policy,
        is_partial_run=(terminal_status == "partial"),
    )
    _stage(
        "risk",
        "running",
        "completed",
        f"risk: state={risk_result.snapshot.risk_state}, 100% virtual cash (abstained prospective forecast)",
    )

    if fail_before_commit:
        raise RuntimeError("Simulated persistence failure before atomic commit.")

    data_availability = {
        "nse_mcp_bhavcopy": {
            "status": "available_local_only",
            "aligned_sessions": aligned_sessions,
            "sample_range": sample_range,
            "model_transfer": "denied",
            "storage": "denied_ephemeral_only",
        },
        "sec_edgar": (
            {
                "status": "available",
                "accession_number": sec_filing.accession_number,
                "filing_date": sec_filing.filing_date,
                "model_transfer": "allowed",
            }
            if sec_filing is not None
            else {
                "status": sec_availability_status,
                "reason": sec_error or "sec_edgar_unavailable",
                "model_transfer": "unavailable",
            }
        ),
        "gdelt_metadata": {
            "status": gdelt_summary.status,
            "reason": gdelt_summary.reason,
            "article_count": gdelt_summary.article_count,
            "model_transfer": "allowed" if gdelt_summary.status == "available" else "unavailable",
        },
        "rbi_official": {
            "status": "available_on_shock_verification",
            "model_transfer": "denied_unknown",
            "storage": "denied_ephemeral_only",
        },
    }

    attributions = _collect_real_attributions(reg, sec_filing, gdelt_summary)
    manifest = {
        **intent_manifest,
        "pipeline_stage": terminal_status,
        "outcome": manifest_outcome,
        "company_id": company_id,
        "company_name": ICICI_REAL_COMPANY_METADATA["name"],
        "data_mode": "real",
        "model_mode": model_mode,
        "model_id": active_model_id,
        "is_synthetic": False,
        "fixture_label": None,
        "research_context_mode": research_context_mode,
        "restricted_sources_excluded_from_ai": excluded_from_ai,
        "data_availability": data_availability,
        "historical_estimate": historical_estimate,
        "prospective_forecast_status": forecast.status,
        "raw_prices_redacted": True,
        "attributions": attributions,
        "disclosure": risk_result.disclosure,
        "quant_summary": {
            "aligned_sessions": aligned_sessions,
            "latest_session": latest_session.isoformat(),
            "sample_range": sample_range,
            "historical_k": hist_k,
            "historical_n": hist_n,
            "historical_p": str(hist_p) if hist_p is not None else None,
            "historical_status": hist_status,
            "prospective_status": forecast.status,
        },
        "missing_categories": missing_categories,
        "evidence_decisions": evidence_decisions,
        "committee_calls": committee_calls,
        "committee_retries_used": committee_retries,
        "committee_errors": committee_errors,
        "challenges": challenges_serialized,
        "snapshot_hash": snapshot_hash,
        "feature_hash": feature_hash,
        "portfolio_input_hash": portfolio_input_hash,
        "policy_hash": policy.policy_hash,
        "policy_version": policy.policy_version,
        "reference_as_of": effective_as_of_date.isoformat(),
        "counterfactual": False,
        "judge_gate_disagreement": None,
        "risk_eligibility": {
            "eligible_company_ids": risk_result.eligible_company_ids,
            "rejected_reasons": risk_result.rejected_reasons,
            "veto_reasons": risk_result.veto_reasons,
        },
    }

    usage = {
        "model_mode": model_mode,
        "model_id": active_model_id,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "calls_dispatched": committee_calls,
        "retries_used": committee_retries,
    }

    # Store ONLY rights-cleared derived summary + SEC metadata for Market Shock assessment.
    # Raw NSE OHLCV prices are NEVER persisted in replay_inputs (so full numerical replay is unavailable).
    replay_inputs = {
        "data_mode": "real",
        "company_id": company_id,
        "as_of": effective_as_of_date.isoformat(),
        "policy_hash": policy.policy_hash,
        "historical_estimate": historical_estimate,
        "sec_filing": (
            {
                "symbol": sec_filing.symbol,
                "cik": sec_filing.cik,
                "form": sec_filing.form,
                "accession_number": sec_filing.accession_number,
                "filing_date": sec_filing.filing_date,
                "canonical_url": sec_filing.canonical_url,
                "evidence": sec_filing.evidence.model_dump(mode="json"),
                "claim": sec_filing.claim.model_dump(mode="json"),
            }
            if sec_filing is not None
            else None
        ),
        "gdelt_status": gdelt_summary.status,
        "gdelt_reason": gdelt_summary.reason,
        "gdelt_attribution": gdelt_summary.attribution,
        "raw_prices_redacted": True,
        "raw_replay_inputs_available": False,
    }

    repo.commit_validated_bundle(
        session_id=session_id,
        run_id=run_id,
        terminal_status=terminal_status,  # type: ignore[arg-type]
        completed_at=_utc_now(),
        arguments=all_arguments,
        thesis=judge_thesis,
        forecasts=[forecast],
        portfolio=risk_result.snapshot,
        run_claims=run_claims,
        constraints={
            "eligible_company_ids": risk_result.eligible_company_ids,
            "rejected_reasons": risk_result.rejected_reasons,
            "veto_reasons": risk_result.veto_reasons,
            "breaches": risk_result.snapshot.breaches,
        },
        manifest=manifest,
        usage=usage,
        error=api_error,
        target_argument_ids={},
        replay_inputs=replay_inputs,
    )
    return {
        "run_id": run_id,
        "status": terminal_status,
        "outcome": manifest_outcome,
        "forecast_id": forecast.forecast_id,
        "portfolio_id": risk_result.snapshot.portfolio_id,
        "usage": usage,
    }


def execute_real_market_shock(
    *,
    repo: ResearchRepository,
    run_id: str,
    session_id: str,
    parent_run_id: str,
    as_of: datetime,
    settings: Settings,
    register: SourceRightsRegister | None = None,
    policy: InstitutionalPolicy = InstitutionalPolicy(),
    providers: RealDataProviders | None = None,
    shock_raw_text: str | None = None,
    shock_source_hint: str | None = None,
) -> dict[str, Any]:
    """Execute a rights-enforced Market Shock child run against a real-data ICICI Bank parent."""
    reg = register or get_default_register()
    prov = providers or RealDataProviders()
    now_utc = _utc_now()

    def _stage(stage: str, status: str, stage_status: str, msg: str) -> None:
        repo.update_run_stage(
            run_id=run_id,
            session_id=session_id,
            stage=stage,  # type: ignore[arg-type]
            status=status,  # type: ignore[arg-type]
            stage_status=stage_status,  # type: ignore[arg-type]
            sanitized_message=msg,
        )

    intent = repo.get_run_bundle(run_id, session_id=session_id)
    intent_manifest = intent.get("manifest") or {}
    parent = repo.get_run_bundle(parent_run_id, session_id=session_id)
    parent_run: ResearchRun = parent["run"]
    parent_manifest: dict[str, Any] = parent.get("manifest") or {}
    parent_forecasts: list[Forecast] = parent.get("forecasts") or []
    parent_portfolio = parent.get("portfolio")
    frozen = repo.get_replay_inputs(parent_run_id, session_id=session_id) or {}

    if not parent_forecasts or parent_portfolio is None:
        raise ValueError("Parent real-market run is missing committed forecast or portfolio state.")

    parent_forecast = parent_forecasts[0]
    company_id = parent_run.company_ids[0]
    parent_is_abstained = parent_forecast.status == "abstained" or parent_forecast.p is None

    shock_id = str(intent_manifest.get("shock_id") or _new_id("shk"))
    submission = dict(intent_manifest.get("shock_submission") or {})
    # Prefer in-memory QueuedJob text so raw untrusted text never needs to be stored in manifest_json
    raw_text = str(shock_raw_text if shock_raw_text is not None else (intent_manifest.get("shock_raw_text") or submission.get("text") or ""))
    source_hint = shock_source_hint if shock_source_hint is not None else intent_manifest.get("shock_source_hint")

    _stage("compliance", "running", "started", "screening: evaluating Market Shock submission under real-data rights")
    item_hash = canonical_hash({"text": raw_text, "source_hint": source_hint, "company_id": company_id})
    injection_detected = bool(detect_prompt_injection(f"{raw_text} {source_hint or ''}"))
    screened_classification = "suspicious" if injection_detected else "unverified"
    screened_reasons = (
        ["prompt_injection_detected", "untrusted_submission_quarantined"]
        if injection_detected
        else ["unverified_external_allegation"]
    )

    verification_attempts: list[dict[str, Any]] = []
    rbi_assessment_dict: dict[str, Any] | None = None
    admitted_rbi = False
    classification = screened_classification
    shock_reasons = list(screened_reasons)

    # Determine effective baseline cutoff date for chronology honesty
    hist_est = parent_manifest.get("historical_estimate") or {}
    latest_sess_str = hist_est.get("latest_session")
    baseline_cutoff = parent_run.as_of
    if latest_sess_str:
        try:
            latest_sess_dt = date.fromisoformat(str(latest_sess_str))
            if latest_sess_dt > baseline_cutoff:
                baseline_cutoff = latest_sess_dt
        except ValueError:
            pass

    # P4: Keyword matching ONLY triggers official RBI lookup; strict proposition verification decides verdict
    if screened_classification != "suspicious" and is_rbi_policy_shock_text(raw_text, source_hint):
        verification_attempts.append({
            "source_id": "rbi_official",
            "action": "verify_rbi_repo_hike_event",
            "note": "Independent official RBI lookup triggered; submitted propositions checked against official record.",
        })
        try:
            rbi_event = prov.verify_rbi(register=reg)
            prop_check = verify_rbi_submission_against_official(raw_text, source_hint, rbi_event)
            verification_attempts[-1]["proposition_verification"] = {
                "status": prop_check.status,
                "matched_facts": prop_check.matched_facts,
                "contradictions": prop_check.contradictions,
                "missing_or_unverified": prop_check.missing_or_unverified,
            }

            if prop_check.status == "verified":
                sec_data = frozen.get("sec_filing")
                if sec_data:
                    sec_filing = SecFilingExtraction(
                        symbol=sec_data["symbol"],
                        cik=sec_data["cik"],
                        form=sec_data.get("form", "20-F"),
                        accession_number=sec_data["accession_number"],
                        filing_date=sec_data["filing_date"],
                        canonical_url=sec_data["canonical_url"],
                        evidence=EvidenceRecord.model_validate(sec_data["evidence"]),
                        claim=ClaimRecord.model_validate(sec_data["claim"]),
                    )
                else:
                    sec_filing = prov.fetch_sec(symbol=company_id, register=reg)

                assessment = evaluate_genuine_rbi_shock(
                    sec_filing=sec_filing,
                    rbi_event=rbi_event,
                    register=reg,
                    baseline_as_of=baseline_cutoff,
                    baseline_forecast_abstained=parent_is_abstained,
                    raw_replay_inputs_available=False,
                )
                admitted_rbi = True
                classification = "verified"
                shock_reasons = [
                    "verified_rbi_official_circular",
                    assessment.chronology_status,
                    assessment.probability_delta_status,
                    "rbi_excluded_from_unpaid_ai_transfer",
                ]
                rbi_assessment_dict = {
                    "event": {
                        "reference": assessment.event.reference,
                        "effective_date": assessment.event.effective_date,
                        "previous_repo_pct": str(assessment.event.previous_repo_pct),
                        "new_repo_pct": str(assessment.event.new_repo_pct),
                        "change_bps": assessment.event.change_bps,
                        "source_id": "rbi_official",
                        "plain_text_locator": assessment.event.plain_text_locator,
                        "attribution": "Source: Reserve Bank of India (www.rbi.org.in)",
                    },
                    "admitted_as_intervention": assessment.admitted_as_intervention,
                    "p_delta": str(assessment.p_delta) if assessment.p_delta is not None else None,
                    "probability_delta_status": assessment.probability_delta_status,
                    "financial_impact_status": assessment.financial_impact_status,
                    "chronology_status": assessment.chronology_status,
                    "valid_before_after_replay": assessment.valid_before_after_replay,
                    "raw_replay_inputs_available": assessment.raw_replay_inputs_available,
                    "ai_committee_reassessed": assessment.ai_committee_reassessed,
                    "analytical_summary": assessment.analytical_summary,
                    "limitations": list(assessment.limitations),
                }
                verification_attempts[-1]["status"] = "verified"
                verification_attempts[-1]["reference"] = assessment.event.reference
            elif prop_check.status == "contradicted":
                admitted_rbi = False
                classification = "contradicted"
                shock_reasons = [prop_check.reason, *prop_check.contradictions]
                verification_attempts[-1]["status"] = "contradicted"
                verification_attempts[-1]["official_reference"] = rbi_event.reference
            else:
                admitted_rbi = False
                classification = "unverified"
                shock_reasons = [prop_check.reason, *prop_check.missing_or_unverified]
                verification_attempts[-1]["status"] = "unverified"
        except (RbiVerificationError, SecEdgarError) as exc:
            verification_attempts[-1]["status"] = "failed"
            verification_attempts[-1]["error"] = str(exc)
            shock_reasons.append("rbi_official_verification_failed")

    if not admitted_rbi:
        screened_evidence = EvidenceRecord(
            evidence_id=_new_id("ev_shk"),
            source_id="rbi_official",
            company_id=company_id,
            canonical_locator=f"shock://{shock_id}",
            passage_locator=f"shock:{shock_id}",
            permitted_excerpt="[QUARANTINED UNTRUSTED SUBMISSION]",
            origin_cluster=f"cluster_shock_{item_hash[:12]}",
            content_hash=item_hash,
            observed_at=now_utc,
            published_at=None,
            available_at=now_utc,
            retrieved_at=now_utc,
            rights_version="2026-11-24",
            status=classification,  # type: ignore[arg-type]
            reason="; ".join(shock_reasons),
            flags=EvidenceFlags(
                authentic=False,
                supported=False,
                relevant=True,
                injection_detected=injection_detected,
                rights_retrieval="denied",
                rights_storage="denied",
                rights_display="denied",
                rights_export="denied",
                rights_model_transfer="denied",
            ),
        )
        # Zero-TTL / storage-denied sources (e.g., rbi_official) MUST NOT persist raw/quarantined rows to SQLite.
        if reg.is_operation_permitted(screened_evidence.source_id, "storage"):
            entry = reg.get(screened_evidence.source_id)
            if entry is not None and entry.storage_ttl_seconds != 0:
                repo.save_evidence(screened_evidence, register=reg)

    _stage(
        "compliance",
        "running",
        "completed",
        (
            f"verified official RBI event ({rbi_assessment_dict['event']['reference']}); excluded from unpaid AI transfer"
            if admitted_rbi and rbi_assessment_dict
            else f"quarantined untrusted event ({classification})"
        ),
    )

    child_forecast = Forecast(
        forecast_id=_new_id("fc"),
        run_id=run_id,
        company_id=company_id,
        event=parent_forecast.event,
        benchmark_id=parent_forecast.benchmark_id,
        basis=parent_forecast.basis,
        reference_date=parent_forecast.reference_date,
        start_date=None,
        target_date=None,
        committed_at=None,
        p=None,
        k=parent_forecast.k,
        n=parent_forecast.n,
        method_version=parent_forecast.method_version,
        sample_range=parent_forecast.sample_range,
        rationale_ids=[],
        status="abstained",
        abstain_reason=parent_forecast.abstain_reason or "future_nse_trading_calendar_unverified",
    )

    # P6: Remove fabricated price_paise=100_000 and NEVER pass SEC filing evidence_id as price_evidence_id
    has_sec_filing = bool(frozen.get("sec_filing"))
    risk_input = CompanyRiskInput(
        company_id=company_id,
        sector=ICICI_REAL_COMPANY_METADATA["sector"],
        sector_verified=has_sec_filing,
        price_paise=None,
        price_evidence_id=None,
        forecast=child_forecast,
        has_admitted_filing_fact=has_sec_filing,
        has_admitted_narrative_fact=(frozen.get("gdelt_status") == "available"),
        has_material_contradiction=(classification == "contradicted"),
        judge_abstained=True,
        judge_thesis=None,
    )
    child_portfolio_input_hash = risk_input_hash(risk_input, policy, now_utc)
    risk_result = evaluate_portfolio(
        portfolio_id=_new_id("pf"),
        run_id=run_id,
        company_inputs=[risk_input],
        valuation_at=now_utc,
        data_mode="real",
        policy=policy,
        is_partial_run=False,
    )

    updated_submission = {
        "shock_id": shock_id,
        "item_hash": item_hash,
        "status": classification,
        "classification": classification,
        "reasons": shock_reasons,
        "scenario": (
            f"RBI {rbi_assessment_dict['event']['reference']} (+{rbi_assessment_dict['event']['change_bps']} bps)"
            if rbi_assessment_dict
            else submission.get("scenario")
        ),
        "verification_attempts": verification_attempts,
    }

    # P5: Compute child's own semantic hashes; NEVER copy parent's snapshot/feature/portfolio hashes
    # as though a verified event or unavailable-input replay changed nothing.
    child_snapshot_hash = canonical_hash({
        "parent_snapshot_hash": parent_manifest.get("snapshot_hash"),
        "company_id": company_id,
        "data_mode": "real",
        "shock_id": shock_id,
        "item_hash": item_hash,
        "classification": classification,
        "admitted_rbi": admitted_rbi,
        "rbi_reference": rbi_assessment_dict["event"]["reference"] if rbi_assessment_dict else None,
        "raw_replay_inputs_available": False,
    })
    child_feature_hash = canonical_hash({
        "snapshot_hash": child_snapshot_hash,
        "raw_replay_inputs_available": False,
        "historical_k": child_forecast.k,
        "historical_n": child_forecast.n,
        "prospective_status": child_forecast.status,
    })

    # P5: Persist child run_claims matching what is passed to compare_bundles
    child_run_claims = [
        {
            "claim_id": rc["claim_id"],
            "admission_status": rc["admission_status"],
            "reason": rc["reason"],
        }
        for rc in (parent.get("run_claims") or [])
    ]

    child_manifest = {
        key: val
        for key, val in parent_manifest.items()
        if key not in ("shock_raw_text", "shock_source_hint", "snapshot_hash", "feature_hash", "portfolio_input_hash")
    }
    child_manifest.update({
        "outcome": "abstained",
        "pipeline_stage": "completed",
        "counterfactual": True,
        "parent_run_id": parent_run_id,
        "shock_id": shock_id,
        "shock_submission": updated_submission,
        "real_shock_assessment": rbi_assessment_dict,
        "ai_committee_reassessed": False,
        "raw_prices_redacted": True,
        "raw_replay_inputs_available": False,
        "full_numerical_replay_available": False,
        "snapshot_hash": child_snapshot_hash,
        "feature_hash": child_feature_hash,
        "portfolio_input_hash": child_portfolio_input_hash,
        "policy_hash": policy.policy_hash,
        "risk_eligibility": {
            "eligible_company_ids": risk_result.eligible_company_ids,
            "rejected_reasons": risk_result.rejected_reasons,
            "veto_reasons": risk_result.veto_reasons,
        },
    })

    usage = {
        "model_mode": parent_run.model_mode,
        "model_id": parent_run.model_id,
        "input_tokens": 0,
        "output_tokens": 0,
        "calls_dispatched": 0,
        "retries_used": 0,
    }

    comparison = compare_bundles(
        parent,
        {
            "run": intent["run"].model_copy(
                update={
                    "status": "completed",
                    "error": None,
                    "snapshot_hash": child_snapshot_hash,
                    "feature_hash": child_feature_hash,
                    "portfolio_input_hash": child_portfolio_input_hash,
                }
            ),
            "manifest": child_manifest,
            "usage": usage,
            "run_claims": child_run_claims,
            "forecasts": [child_forecast],
            "portfolio": risk_result.snapshot,
            "arguments": [],
            "thesis": None,
        },
    )

    shock_record = ShockEvent(
        shock_id=shock_id,
        session_id=session_id,
        parent_run_id=parent_run_id,
        child_run_id=run_id,
        item_hash=item_hash,
        permitted_payload=(
            rbi_assessment_dict["analytical_summary"]
            if rbi_assessment_dict
            else "Raw submitted text withheld; see hash and compliance decision."
        ),
        source_hint=None,
        mode="controlled",
        classification=classification,  # type: ignore[arg-type]
        comparable=comparison["comparable"],
    )

    repo.commit_validated_bundle(
        session_id=session_id,
        run_id=run_id,
        terminal_status="completed",
        completed_at=_utc_now(),
        arguments=[],
        thesis=None,
        forecasts=[child_forecast],
        portfolio=risk_result.snapshot,
        run_claims=child_run_claims,
        constraints={
            "eligible_company_ids": risk_result.eligible_company_ids,
            "rejected_reasons": risk_result.rejected_reasons,
            "veto_reasons": risk_result.veto_reasons,
            "breaches": risk_result.snapshot.breaches,
        },
        manifest=child_manifest,
        usage=usage,
        error=None,
        target_argument_ids={},
        replay_inputs=None,
        shock=shock_record,
        shock_diff=comparison,
        verification_attempts=verification_attempts,
    )
    return {
        "run_id": run_id,
        "status": "completed",
        "outcome": "abstained",
        "forecast_id": child_forecast.forecast_id,
        "portfolio_id": risk_result.snapshot.portfolio_id,
        "usage": usage,
    }
