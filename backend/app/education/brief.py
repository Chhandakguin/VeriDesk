"""Deterministic Investor Education brief renderer from persisted research outputs."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from pydantic import Field

from backend.app.schemas.common import StrictModel

OutcomeClassification = Literal[
    "pending",
    "complete",
    "forecast_abstained",
    "portfolio_ineligible",
    "risk_vetoed",
    "partial",
    "failed",
]

_GLOSSARY: list[dict[str, str]] = [
    {
        "term": "Deterministic Probability",
        "definition": "A historical frequency estimate p = (k + 1) / (n + 2) computed strictly from non-overlapping past trading blocks, never guessed by an AI model.",
    },
    {
        "term": "20-Trading-Session Horizon",
        "definition": "The fixed forward window of 20 aligned exchange trading days over which a committed forecast is evaluated.",
    },
    {
        "term": "Forecast Abstention",
        "definition": "An explicit refusal to output a probability when historical data, calendar alignment, or required evidence is insufficient.",
    },
    {
        "term": "Portfolio Ineligibility",
        "definition": "A committed forecast with p <= 0.55 does not clear the institutional 55% eligibility threshold for a paper equity allocation.",
    },
    {
        "term": "Risk Veto",
        "definition": "An independent software-enforced block or reduction by the Risk Engine (e.g., 20% position cap, 35% sector cap, 20% cash floor, 10% drawdown latch, or 8% stress budget).",
    },
    {
        "term": "Evidence Firewall",
        "definition": "The Compliance gate that quarantines untrusted, unverified, or duplicate narratives before any analyst model sees them.",
    },
]


class GlossaryEntry(StrictModel):
    term: str
    definition: str


class InvestorBrief(StrictModel):
    """Beginner-friendly, strictly grounded summary of a persisted research run."""

    outcome_classification: OutcomeClassification
    what_is_known: str
    what_remains_uncertain: str
    strongest_opposing_view: str
    invalidation_conditions: str
    forecast_explanation: str
    portfolio_explanation: str
    supporting_claim_ids: list[str] = Field(default_factory=list)
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    glossary: list[GlossaryEntry] = Field(default_factory=list)
    disclaimer: str


def _dedupe_preserve(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        cleaned = item.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _classify_outcome(run: Any, forecast: Any, portfolio: Any) -> OutcomeClassification:
    status = str(getattr(run, "status", "") or "").lower()
    if status == "failed":
        return "failed"
    if status == "partial":
        return "partial"
    if status in ("queued", "running"):
        return "pending"
    if status == "abstained" or (forecast is not None and (forecast.status == "abstained" or forecast.p is None)):
        return "forecast_abstained"
    if portfolio is not None and portfolio.risk_state in ("vetoed", "risk_off_drawdown_latch", "cash_only"):
        if portfolio.risk_state == "vetoed" or portfolio.risk_state == "risk_off_drawdown_latch":
            return "risk_vetoed"
    if forecast is not None and forecast.p is not None and Decimal(forecast.p) <= Decimal("0.55"):
        return "portfolio_ineligible"
    if portfolio is not None and not portfolio.positions and forecast is not None and forecast.p is not None and Decimal(forecast.p) > Decimal("0.55"):
        return "risk_vetoed"
    return "complete"


def _extract_verified_fact_summaries(
    bundle: dict[str, Any],
    run_claims: list[dict[str, Any]],
    admitted_claim_ids: list[str],
) -> list[str]:
    """Build plain-language verified fact summaries from canonical admitted claims."""
    claim_lookup: dict[str, Any] = {}
    for source_key in ("allowed_claims", "claims"):
        for item in bundle.get(source_key) or []:
            cid = getattr(item, "claim_id", None) or (item.get("claim_id") if isinstance(item, dict) else None)
            if cid:
                claim_lookup[str(cid)] = item
    for item in run_claims:
        cid = item.get("claim_id")
        if cid and cid not in claim_lookup and item.get("proposition"):
            claim_lookup[str(cid)] = item

    summaries: list[str] = []
    for cid in admitted_claim_ids:
        rec = claim_lookup.get(cid)
        if rec is None:
            continue
        prop = getattr(rec, "proposition", None) or (rec.get("proposition") if isinstance(rec, dict) else None)
        if prop:
            summaries.append(str(prop).strip())

    if summaries:
        return _dedupe_preserve(summaries)[:4]
    if admitted_claim_ids:
        preview = ", ".join(admitted_claim_ids[:4])
        suffix = "..." if len(admitted_claim_ids) > 4 else ""
        return [f"{len(admitted_claim_ids)} compliance-admitted claim(s) recorded ({preview}{suffix})."]
    return ["No compliance-admitted claims recorded."]


def _extract_validated_calc_summaries(manifest: dict[str, Any], forecast: Any) -> list[str]:
    """Build plain-language summaries of server-validated quantitative calculations."""
    parts: list[str] = []
    qs = manifest.get("quant_summary")
    if isinstance(qs, dict):
        sessions = qs.get("aligned_sessions")
        latest = qs.get("latest_session")
        tot_ret = qs.get("total_return")
        if sessions is not None and latest is not None:
            ret_note = f", total return {tot_ret}" if tot_ret is not None else ""
            parts.append(f"{sessions} aligned trading sessions through {latest}{ret_note}.")
    if forecast is not None and forecast.status == "committed" and forecast.p is not None:
        pct = (Decimal(forecast.p) * Decimal("100")).quantize(Decimal("0.1"))
        parts.append(
            f"20-session historical frequency p = ({forecast.k} + 1) / ({forecast.n} + 2) = {pct}% "
            f"(n={forecast.n} non-overlapping blocks)."
        )
    elif forecast is not None and forecast.status == "abstained":
        hist = manifest.get("historical_estimate")
        if isinstance(hist, dict) and hist.get("n") is not None:
            if hist.get("p") is None:
                parts.append(
                    f"Historical outperformance probability unavailable (insufficient sample: "
                    f"k={hist.get('k')}/n={hist.get('n')}; minimum {hist.get('min_required_windows', 12)} "
                    f"non-overlapping windows required, sample {hist.get('sample_range', '—')}). "
                    f"Forward forecast abstained ({forecast.abstain_reason or 'future calendar unverified'})."
                )
            else:
                status_label = "Provisional historical outperformance estimate (exchange calendar unverified; non-prospective)" if hist.get("status") == "provisional" else "Historical outperformance estimate (non-prospective)"
                parts.append(
                    f"{status_label}: "
                    f"k={hist.get('k')}/n={hist.get('n')} ({hist.get('p_pct', hist.get('p'))}, "
                    f"sample {hist.get('sample_range', '—')}). "
                    f"Forward forecast abstained ({forecast.abstain_reason or 'future calendar unverified'})."
                )
        else:
            parts.append("Quantitative forecast abstained (insufficient eligible blocks or alignment).")
    return parts


def render_investor_brief(bundle: dict[str, Any]) -> dict[str, Any]:
    """Render a deterministic InvestorBrief dictionary from a persisted run bundle."""
    run = bundle["run"]
    manifest = bundle.get("manifest") or {}
    arguments = list(bundle.get("arguments") or [])
    thesis = bundle.get("thesis")
    forecasts = list(bundle.get("forecasts") or [])
    portfolio = bundle.get("portfolio")
    run_claims = list(bundle.get("run_claims") or [])
    evidence_decisions = list(manifest.get("evidence_decisions") or [])

    forecast = forecasts[0] if forecasts else None
    classification = _classify_outcome(run, forecast, portfolio)

    admitted_claim_ids = [c["claim_id"] for c in run_claims if c.get("reason") == "admitted_verified_fact"]
    admitted_evidence_ids = [
        d["evidence_id"] for d in evidence_decisions if d.get("status") == "verified" and d.get("evidence_id")
    ]

    if classification == "pending":
        brief = InvestorBrief(
            outcome_classification="pending",
            what_is_known="Research run is still in progress. Verified findings appear after committee validation and atomic commit.",
            what_remains_uncertain="Committee analysis, deterministic forecast, and risk checks are not yet finalized.",
            strongest_opposing_view="Pending ring cross-examination.",
            invalidation_conditions="Pending committee validation.",
            forecast_explanation="Deterministic 20-trading-session forecast has not been committed yet.",
            portfolio_explanation="Independent Risk Engine evaluation runs after committee validation.",
            supporting_claim_ids=[],
            supporting_evidence_ids=[],
            glossary=[GlossaryEntry(**g) for g in _GLOSSARY],
            disclaimer="Educational research and paper simulation only. Not personalized investment advice.",
        )
        return brief.model_dump(mode="json")

    # What is known: strictly separate verified facts & validated calculations from CRO/analyst interpretations
    fact_summaries = _extract_verified_fact_summaries(bundle, run_claims, admitted_claim_ids)
    calc_summaries = _extract_validated_calc_summaries(manifest, forecast)
    known_parts: list[str] = [f"Verified facts: {' '.join(fact_summaries)}"]
    if calc_summaries:
        known_parts.append(f"Validated calculations: {' '.join(calc_summaries)}")

    if thesis is not None:
        known_parts.append(f"CRO interpretation: {thesis.thesis_inference}")
        claim_refs = _dedupe_preserve(list(thesis.accepted_claim_ids) or admitted_claim_ids)
    elif classification == "failed":
        err_msg = run.error.message if getattr(run, "error", None) else "Pipeline execution failed."
        known_parts.append(
            f"Run failed before a validated thesis could be committed ({err_msg}). No new allocation was authorized."
        )
        claim_refs = admitted_claim_ids
    elif classification == "partial":
        known_parts.append(
            "Committee execution completed only partially; no full adjudication was committed and no new equity allocation was authorized."
        )
        claim_refs = admitted_claim_ids
    else:
        known_parts.append("No CRO interpretation was committed.")
        claim_refs = admitted_claim_ids
    context_mode = manifest.get("research_context_mode")
    if context_mode == "restricted_context_ai_research":
        excluded = manifest.get("restricted_sources_excluded_from_ai") or []
        known_parts.append(
            f"AI research context: Restricted to rights-cleared filings/metadata only "
            f"(excluded from AI transfer: {', '.join(excluded)})."
        )
    elif context_mode == "deterministic_only":
        known_parts.append("AI research context: Deterministic quantitative analysis only (AI committee skipped).")
    what_is_known = " ".join(known_parts)

    # What remains uncertain
    uncertainties: list[str] = []
    if thesis is not None:
        uncertainties.extend(thesis.remaining_disagreement)
    for arg in arguments:
        uncertainties.extend(arg.uncertainty)
    uncertainties = _dedupe_preserve(uncertainties)
    what_remains_uncertain = " · ".join(uncertainties) if uncertainties else "No explicit analyst uncertainties recorded."

    # Strongest opposing interpretation (explicitly labeled as interpretation)
    opposing_parts: list[str] = []
    for arg in arguments:
        if arg.phase == "challenge" or arg.stance in ("oppose", "mixed", "insufficient"):
            opposing_parts.append(f"Analyst interpretation ({arg.role}/{arg.phase}): {arg.inference}")
    opposing_parts = _dedupe_preserve(opposing_parts)
    if opposing_parts:
        strongest_opposing_view = " | ".join(opposing_parts[:2])
    elif thesis is not None and thesis.remaining_disagreement:
        strongest_opposing_view = (
            f"CRO interpretation (remaining disagreement): {' · '.join(thesis.remaining_disagreement)}"
        )
    else:
        strongest_opposing_view = "No opposing specialist interpretation or challenge was recorded."

    # Invalidation conditions
    invalidations: list[str] = []
    for arg in arguments:
        invalidations.extend(arg.invalidation_conditions)
    if thesis is not None:
        invalidations.extend(thesis.remaining_disagreement)
    invalidations = _dedupe_preserve(invalidations)
    invalidation_conditions = " · ".join(invalidations) if invalidations else "Thesis would be invalidated if admitted financial or price evidence is contradicted."

    # Forecast explanation
    if forecast is None:
        forecast_explanation = "No deterministic forecast was committed for this run."
    elif forecast.status == "abstained" or forecast.p is None:
        hist = manifest.get("historical_estimate")
        hist_note = (
            f" Separate historical outperformance estimate (non-prospective): k={hist.get('k')} / n={hist.get('n')} "
            f"({hist.get('p_pct', hist.get('p'))} over {hist.get('sample_range', '—')})."
            if isinstance(hist, dict) and hist.get("n") is not None
            else ""
        )
        forecast_explanation = (
            f"Forward forecast unavailable (ABSTAINED) for '{forecast.event}' (horizon: 20 trading sessions, basis: {forecast.basis}). "
            f"Reason: {forecast.abstain_reason or 'Insufficient eligible historical blocks or calendar alignment.'} "
            f"No forward probability was committed.{hist_note}"
        )
    else:
        pct = (Decimal(forecast.p) * Decimal("100")).quantize(Decimal("0.1"))
        eligibility_note = (
            "Above the 55% policy eligibility heuristic (subject to independent Risk Engine checks)."
            if Decimal(forecast.p) > Decimal("0.55")
            else "At or below the 55% policy heuristic (portfolio ineligible, NOT a forecast abstention)."
        )
        forecast_explanation = (
            f"Event: {forecast.event}. Horizon: 20 trading sessions ({forecast.start_date} to {forecast.target_date}). "
            f"Deterministic probability p = ({forecast.k} + 1) / ({forecast.n} + 2) = {pct}% "
            f"(k={forecast.k} successes in n={forecast.n} non-overlapping blocks, method {forecast.method_version}). "
            f"{eligibility_note}"
        )

    # Portfolio & risk explanation
    if portfolio is None:
        portfolio_explanation = "No paper portfolio snapshot was committed (mandatory research stages did not complete)."
    else:
        nav_inr = Decimal(portfolio.nav_paise) / Decimal("100")
        cash_inr = Decimal(portfolio.cash_paise) / Decimal("100")
        if classification == "forecast_abstained":
            state_detail = "Paper portfolio remains in cash because the quantitative forecast abstained."
        elif classification == "portfolio_ineligible":
            state_detail = "Paper portfolio remains in cash because p <= 0.55 (portfolio ineligible)."
        elif classification == "risk_vetoed":
            state_detail = f"Independent Risk Engine enforced '{portfolio.risk_state}' (risk veto / drawdown latch / stress budget)."
        elif classification == "partial":
            state_detail = "No new equity allocation was authorized because committee execution was partial."
        elif classification == "failed":
            state_detail = "No new equity allocation was authorized because the run failed."
        else:
            state_detail = f"Illustrative paper allocation at reference prices (risk state: {portfolio.risk_state}, {len(portfolio.positions)} position(s))."
        portfolio_explanation = (
            f"{state_detail} Paper NAV: INR {nav_inr:,.2f}, Cash: INR {cash_inr:,.2f}. "
            "Institutional limits: 20% max single position, 35% max sector, 20% min cash floor, "
            "10% drawdown latch, 8% worst-case stress budget, 10 bps simulated fee."
        )

    brief = InvestorBrief(
        outcome_classification=classification,
        what_is_known=what_is_known,
        what_remains_uncertain=what_remains_uncertain,
        strongest_opposing_view=strongest_opposing_view,
        invalidation_conditions=invalidation_conditions,
        forecast_explanation=forecast_explanation,
        portfolio_explanation=portfolio_explanation,
        supporting_claim_ids=claim_refs,
        supporting_evidence_ids=_dedupe_preserve(admitted_evidence_ids),
        glossary=[GlossaryEntry(**g) for g in _GLOSSARY],
        disclaimer="Educational research and paper simulation only. Not personalized investment advice.",
    )
    return brief.model_dump(mode="json")
