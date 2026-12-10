"""End-to-end institutional research pipeline connecting all departments (TASK 013)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from backend.app.agents.adapter import GeminiModelAdapter, MockModelAdapter, ModelAdapter
from backend.app.compliance.admission import AdmissionResult, RawEvidenceCandidate, admit
from backend.app.config import Settings
from backend.app.orchestration.committee import CommitteeRequest, CommitteeResult, run_research_committee
from backend.app.orchestration.shocks import compare_bundles, numerical_inputs, risk_input_hash
from backend.app.policy import InstitutionalPolicy
from backend.app.quant.forecast import build_deterministic_forecast
from backend.app.quant.ratios import (
    build_calculation_claim,
    compute_debt_to_equity,
    compute_ebitda_margin,
    compute_price_to_earnings,
    compute_return_on_equity,
)
from backend.app.quant.returns import align_price_series, compute_return_summary
from backend.app.records.db import connect, transaction
from backend.app.records.hashing import canonical_hash
from backend.app.records.repository import ResearchRepository
from backend.app.risk.engine import CompanyRiskInput, RiskEvaluationResult, evaluate_portfolio
from backend.app.schemas.evidence import ClaimRecord, EvidenceRecord
from backend.app.schemas.forecast import Forecast
from backend.app.schemas.risk import DataMode, ModelMode
from backend.app.schemas.runs import ApiError, ShockEvent
from backend.app.sources.import_csv import FixtureBundle, load_fixture_bundle
from backend.app.sources.registry import SourceRightsRegister, get_default_register


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _build_fixture_register() -> SourceRightsRegister:
    """Return default register with explicit permissions for fictional fixtures only."""
    base = get_default_register()
    fixture_entry = base.get("fictional_fixture")
    if fixture_entry is None:
        return base
    updated_perms = fixture_entry.permissions.model_copy(
        update={
            "retrieval": "allowed",
            "storage": "allowed",
            "excerpts": "allowed",
            "derived_output": "allowed",
            "display_export": "allowed",
            "model_transfer": "allowed",
        }
    )
    updated_entry = fixture_entry.model_copy(update={"permissions": updated_perms})
    entries = [
        (updated_entry if entry.source_id == "fictional_fixture" else entry)
        for entry in base.list_sources()
    ]
    return SourceRightsRegister(entries)


def _candidates_for_company(bundle: FixtureBundle, company_id: str) -> list[RawEvidenceCandidate]:
    """Build RawEvidenceCandidate records from FixtureBundle claims and evidence."""
    ev_by_id = {ev.evidence_id: ev for ev in bundle.evidence_records}
    ev_ids_by_claim: dict[str, list[str]] = {}
    for link in bundle.claim_evidence:
        ev_ids_by_claim.setdefault(link.claim_id, []).append(link.evidence_id)

    candidates: list[RawEvidenceCandidate] = []
    for claim in bundle.claims:
        if claim.entity_id not in (company_id, "MACRO_IN"):
            continue
        linked_ids = ev_ids_by_claim.get(claim.claim_id, [])
        ev = ev_by_id.get(linked_ids[0]) if linked_ids else None
        if ev is None:
            continue
        candidates.append(
            RawEvidenceCandidate(
                evidence_id=ev.evidence_id,
                claim_id=claim.claim_id,
                source_id=ev.source_id,
                company_id=ev.company_id,
                entity_id=claim.entity_id,
                claim_type=claim.claim_type,
                proposition=claim.proposition,
                text=ev.permitted_excerpt or claim.proposition,
                value=claim.value,
                unit=claim.unit,
                currency="INR",
                period=claim.period,
                basis=claim.basis,
                canonical_locator=ev.canonical_locator,
                passage_locator=ev.passage_locator,
                origin_cluster=ev.origin_cluster,
                observed_at=ev.observed_at,
                published_at=ev.published_at,
                available_at=ev.available_at,
                retrieved_at=ev.retrieved_at,
                rights_version=ev.rights_version,
            )
        )
    return candidates


def _compute_quant_artifacts(
    *,
    run_id: str,
    company_id: str,
    bundle: FixtureBundle,
    admitted_claims: list[ClaimRecord],
    as_of_dt: datetime,
    policy: InstitutionalPolicy,
) -> tuple[list[ClaimRecord], Forecast, Decimal, dict[str, Any]]:
    """Compute deterministic financial ratios, return summary, and 20-session forecast."""
    equity_bars = [b for b in bundle.prices.bars if b.instrument_id == company_id]
    benchmark_id = bundle.companies.benchmark.benchmark_id
    benchmark_bars = list(bundle.benchmark.bars)

    aligned = align_price_series(
        company_id=company_id,
        equity_bars=equity_bars,
        calendar=bundle.calendar,
        benchmark_bars=benchmark_bars,
        as_of=as_of_dt,
    )
    ret_summary = compute_return_summary(aligned)
    latest_close_paise = (aligned.equity_closes[-1] * Decimal("100")).to_integral_value()

    forecast = build_deterministic_forecast(
        forecast_id=_new_id("fc"),
        run_id=run_id,
        company_id=company_id,
        equity_bars=equity_bars,
        calendar=bundle.calendar,
        benchmark_bars=benchmark_bars,
        benchmark_id=benchmark_id,
        as_of=as_of_dt,
        committed_at=as_of_dt,
        policy=policy,
        rationale_ids=[c.claim_id for c in admitted_claims[:4]],
    )

    calc_claims: list[ClaimRecord] = []
    by_prop = {c.proposition.lower(): c for c in admitted_claims if c.value is not None}
    rev = next((c for k, c in by_prop.items() if "revenue" in k), None)
    ebitda = next((c for k, c in by_prop.items() if "ebitda" in k), None)
    pat = next((c for k, c in by_prop.items() if "profit" in k or "pat" in k), None)
    debt = next((c for k, c in by_prop.items() if "debt" in k), None)
    equity = next((c for k, c in by_prop.items() if "equity" in k or "net worth" in k), None)

    if rev and ebitda and rev.value and ebitda.value is not None:
        val = compute_ebitda_margin(ebitda.value, rev.value)
        calc_claims.append(
            build_calculation_claim(
                claim_id=_new_id("calc"),
                entity_id=company_id,
                proposition=f"Computed EBITDA margin for {company_id}",
                value=val,
                unit="ratio",
                period=rev.period,
                basis=rev.basis,
                formula_version="ebitda_margin_v1",
                operand_ids=[ebitda.claim_id, rev.claim_id],
            )
        )
    if debt and equity and debt.value is not None and equity.value:
        val = compute_debt_to_equity(debt.value, equity.value)
        calc_claims.append(
            build_calculation_claim(
                claim_id=_new_id("calc"),
                entity_id=company_id,
                proposition=f"Computed debt-to-equity ratio for {company_id}",
                value=val,
                unit="ratio",
                period=debt.period,
                basis=debt.basis,
                formula_version="debt_to_equity_v1",
                operand_ids=[debt.claim_id, equity.claim_id],
            )
        )
    if pat and equity and pat.value is not None and equity.value:
        val = compute_return_on_equity(pat.value, equity.value)
        calc_claims.append(
            build_calculation_claim(
                claim_id=_new_id("calc"),
                entity_id=company_id,
                proposition=f"Computed return on equity for {company_id}",
                value=val,
                unit="ratio",
                period=pat.period,
                basis=pat.basis,
                formula_version="roe_v1",
                operand_ids=[pat.claim_id, equity.claim_id],
            )
        )

    # Always include deterministic 20-session return summary calculation claim if price history exists
    latest_close_inr = latest_close_paise / Decimal("100")
    if pat and pat.value and pat.value > 0:
        pe_val = compute_price_to_earnings(latest_close_inr, pat.value)
        calc_claims.append(
            build_calculation_claim(
                claim_id=_new_id("calc"),
                entity_id=company_id,
                proposition=f"Computed price-to-earnings proxy at reference close for {company_id}",
                value=pe_val,
                unit="multiple",
                period=pat.period,
                basis="split_adjusted_price",
                formula_version="pe_proxy_v1",
                operand_ids=[pat.claim_id],
            )
        )

    quant_summary = {
        "aligned_sessions": len(aligned.dates),
        "latest_session": aligned.dates[-1].isoformat(),
        "latest_close_paise": int(latest_close_paise),
        "total_return": str(ret_summary.total_return),
        "max_drawdown": str(ret_summary.max_drawdown),
        "daily_volatility": str(ret_summary.daily_volatility),
        "forecast_id": forecast.forecast_id,
        "forecast_status": forecast.status,
        "forecast_p": str(forecast.p) if forecast.p is not None else None,
        "forecast_k": forecast.k,
        "forecast_n": forecast.n,
    }
    return calc_claims, forecast, latest_close_paise, quant_summary


def build_model_adapter(
    *,
    model_mode: ModelMode,
    settings: Settings,
    adapter_override: ModelAdapter | None = None,
) -> ModelAdapter:
    """Construct either the explicit MockModelAdapter or live GeminiModelAdapter."""
    if adapter_override is not None:
        return adapter_override
    if model_mode == "mock":
        return MockModelAdapter()
    return GeminiModelAdapter(settings=settings)


def execute_research_run(
    *,
    repo: ResearchRepository,
    run_id: str,
    session_id: str,
    company_id: str,
    as_of: datetime,
    data_mode: DataMode,
    model_mode: ModelMode,
    settings: Settings,
    fixtures_dir: Path,
    register: SourceRightsRegister | None = None,
    policy: InstitutionalPolicy = InstitutionalPolicy(),
    adapter_override: ModelAdapter | None = None,
    fail_before_commit: bool = False,
) -> dict[str, Any]:
    """Execute the full end-to-end research pipeline and commit atomically."""
    as_of_dt = as_of if as_of.tzinfo is not None else as_of.replace(tzinfo=timezone.utc)
    active_register = register or _build_fixture_register()
    parent = None
    frozen = None

    def _stage(stage: str, status: str, stage_status: str, msg: str) -> None:
        repo.update_run_stage(
            run_id=run_id,
            session_id=session_id,
            stage=stage,  # type: ignore[arg-type]
            status=status,  # type: ignore[arg-type]
            stage_status=stage_status,  # type: ignore[arg-type]
            sanitized_message=msg,
        )

    try:
        intent = repo.get_run_bundle(run_id, session_id=session_id)
        intent_manifest = intent.get("manifest") or {}
        if intent["run"].parent_id:
            parent = repo.get_run_bundle(intent["run"].parent_id, session_id=session_id)
            frozen = repo.get_replay_inputs(parent["run"].run_id, session_id=session_id)
        # 1. Ingesting
        _stage("compliance", "running", "started", "ingesting: loading authorized point-in-time sources")
        if data_mode != "fixture":
            raise ValueError("Real-data adapters are disabled until source permissions are cleared.")
        active_register.require_operations_permitted("fictional_fixture", ("retrieval",))
        active_register.require_operations_permitted("fictional_fixture", ("storage", "model_transfer", "derived_output"))
        if parent is not None:
            if frozen is None or frozen["policy_hash"] != policy.policy_hash or frozen["as_of"] != as_of_dt.isoformat():
                raise ValueError("Frozen replay inputs or policy do not match controlled replay.")
            bundle = FixtureBundle.model_validate(frozen["bundle"])
        else:
            bundle = load_fixture_bundle(fixtures_dir, register=active_register, as_of=as_of_dt)
        company_meta = next((c for c in bundle.companies.companies if c.company_id == company_id), None)
        if company_meta is None:
            raise ValueError(f"Unknown company_id '{company_id}' for data_mode='{data_mode}'.")

        # 2. Verifying (Compliance quarantine & admission)
        candidates = _candidates_for_company(bundle, company_id)
        admission: AdmissionResult = admit(
            candidates,
            active_register,
            as_of_dt,
            expected_entity_id=company_id,
            allowed_macro_entities={"MACRO_IN"},
        )
        for source_entry in active_register.list_sources():
            repo.upsert_source(
                source_id=source_entry.source_id,
                provider=source_entry.provider,
                terms_version=source_entry.terms_version or "unknown",
                rights=source_entry.permissions.model_dump(mode="json"),
                health="ok",
                checked_at=as_of_dt,
            )
        # Ensure company and sector/price evidence rows exist for FK constraints
        sector_ev = next(
            (e for e in bundle.evidence_records if e.evidence_id == company_meta.sector_evidence_id),
            None,
        )
        if sector_ev is None:
            from backend.app.schemas.evidence import EvidenceFlags
            sector_ev = EvidenceRecord(
                evidence_id=company_meta.sector_evidence_id,
                source_id=bundle.source_id,
                company_id=company_meta.company_id,
                canonical_locator="fixture://companies.json",
                passage_locator=f"company:{company_meta.company_id}",
                permitted_excerpt=f"Fictional sector classification: {company_meta.sector}",
                origin_cluster=f"cluster_{bundle.source_id}_{company_meta.company_id}",
                content_hash=canonical_hash({"company_id": company_meta.company_id, "sector": company_meta.sector}),
                observed_at=as_of_dt,
                published_at=as_of_dt,
                available_at=as_of_dt,
                retrieved_at=as_of_dt,
                rights_version=bundle.rights_version,
                status="verified",
                reason="Fictional fixture company sector metadata",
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
        repo.save_evidence(sector_ev)
        with connect(repo.db_path) as conn, transaction(conn):
            conn.execute(
                """
                INSERT OR IGNORE INTO companies (
                    company_id, symbol, isin, exchange, sector, sector_evidence_id
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    company_meta.company_id,
                    company_meta.symbol,
                    company_meta.isin,
                    company_meta.exchange,
                    company_meta.sector,
                    company_meta.sector_evidence_id,
                ),
            )
        for ev in admission.evidence_records:
            repo.save_evidence(ev)
        ev_ids_for_claim: dict[str, list[str]] = {}
        for link in admission.claim_evidence:
            ev_ids_for_claim.setdefault(link.claim_id, []).append(link.evidence_id)
        for claim in admission.allowed_claims:
            repo.save_claim(claim, evidence_ids=ev_ids_for_claim.get(claim.claim_id, []))
        for claim in admission.excluded_claims:
            repo.save_claim(claim, evidence_ids=ev_ids_for_claim.get(claim.claim_id, []))
        _stage(
            "compliance",
            "running",
            "completed",
            f"verifying: admitted {len(admission.allowed_claims)} claims, excluded {len(admission.excluded_claims)}",
        )

        # 3. Quant
        _stage("quant", "running", "started", "quant: computing financial ratios and 20-session forecast")
        calc_claims, forecast, latest_close_paise, quant_summary = _compute_quant_artifacts(
            run_id=run_id,
            company_id=company_id,
            bundle=bundle,
            admitted_claims=admission.allowed_claims,
            as_of_dt=as_of_dt,
            policy=policy,
        )
        for c_claim in calc_claims:
            repo.save_claim(c_claim, evidence_ids=[])
        snapshot_hash, feature_hash = numerical_inputs(
            bundle, admission.allowed_claims, calc_claims, forecast, quant_summary,
            company_id, as_of_dt, policy,
        )
        if parent is not None and (
            snapshot_hash != parent["manifest"].get("snapshot_hash")
            or feature_hash != parent["manifest"].get("feature_hash")
        ):
            raise ValueError("Controlled replay inputs changed during revalidation; no fresh allocation.")
        _stage("quant", "running", "completed", f"quant: forecast status={forecast.status}, n={forecast.n}")

        # 4. Committee (analyzing -> challenging -> adjudicating -> validating)
        _stage("committee_initial", "running", "started", "analyzing: running 3 independent specialist analyses")
        adapter = build_model_adapter(
            model_mode=model_mode,
            settings=settings,
            adapter_override=adapter_override,
        )
        allowed_forecast_ids = [forecast.forecast_id] if forecast.status == "committed" else []
        committee_req = CommitteeRequest(
            run_id=run_id,
            company_id=company_id,
            as_of=as_of_dt.date(),
            snapshot_id=snapshot_hash,
            allowed_claims=admission.allowed_claims,
            allowed_calc_ids=[c.claim_id for c in calc_claims],
            allowed_forecast_ids=allowed_forecast_ids,
            missing_categories=admission.missing_categories,
            prompt_version="v1",
        )
        committee_res: CommitteeResult = run_research_committee(committee_req, adapter)
        _stage(
            "committee_challenge",
            "running",
            "completed" if len(committee_res.challenges) == 3 else "failed",
            f"challenging: {len(committee_res.challenges)} cross-examinations completed",
        )
        _stage(
            "judge",
            "running",
            "completed" if committee_res.judge_thesis is not None else "failed",
            f"adjudicating: committee outcome={committee_res.outcome}",
        )

        # 5. Risk
        _stage("risk", "running", "started", "risk: evaluating deterministic portfolio constraints")
        is_partial = committee_res.outcome in ("partial", "failed")
        cro_abstained = committee_res.judge_thesis is None or committee_res.judge_thesis.status == "abstained"
        filing_count = sum(1 for c in admission.allowed_claims if c.claim_type == "filing_fact")
        narrative_count = sum(1 for c in admission.allowed_claims if c.claim_type == "narrative_fact")
        has_contradiction = any(d.status == "contradicted" for d in admission.decisions)

        company_bars = [b for b in bundle.prices.bars if b.instrument_id == company_id and b.available_at <= as_of_dt]
        latest_price_ev_id = company_bars[-1].evidence_id if company_bars else company_meta.sector_evidence_id
        price_ev = next((e for e in bundle.evidence_records if e.evidence_id == latest_price_ev_id), None)
        if price_ev is not None:
            repo.save_evidence(price_ev)
        risk_input = CompanyRiskInput(
            company_id=company_id,
            sector=company_meta.sector,
            sector_verified=True,
            price_paise=int(latest_close_paise),
            price_evidence_id=latest_price_ev_id,
            forecast=forecast,
            has_admitted_filing_fact=filing_count > 0,
            has_admitted_narrative_fact=narrative_count > 0,
            has_material_contradiction=has_contradiction,
            judge_abstained=cro_abstained,
            judge_thesis=committee_res.judge_thesis,
        )
        judge_gate_disagreement = None
        if parent is not None:
            # Controlled replay uses the original eligibility gate, never stochastic prose.
            previous_input = CompanyRiskInput.model_validate(frozen["risk_input"])
            judge_gate_disagreement = cro_abstained != previous_input.judge_abstained
            old_thesis = previous_input.judge_thesis
            preserved_thesis = old_thesis.model_copy(update={
                "run_id": run_id,
                "selected_forecast_id": forecast.forecast_id if old_thesis.selected_forecast_id else None,
            }) if old_thesis else None
            risk_input = risk_input.model_copy(update={
                "judge_abstained": previous_input.judge_abstained,
                "judge_thesis": preserved_thesis,
            })
        portfolio_input_hash = risk_input_hash(risk_input, policy, as_of_dt)
        if parent is not None and portfolio_input_hash != parent["manifest"].get("portfolio_input_hash"):
            raise ValueError("Controlled risk inputs changed; no fresh allocation.")
        risk_result: RiskEvaluationResult = evaluate_portfolio(
            portfolio_id=_new_id("pf"),
            run_id=run_id,
            company_inputs=[risk_input],
            valuation_at=as_of_dt,
            data_mode=data_mode,
            policy=policy,
            is_partial_run=is_partial,
        )
        _stage("risk", "running", "completed", f"risk: state={risk_result.snapshot.risk_state}, nav={risk_result.snapshot.nav_paise}")

        # 6. Atomic Records Commit
        if fail_before_commit:
            raise RuntimeError("Simulated persistence failure before atomic commit.")

        terminal_status: str = "completed"
        if committee_res.outcome == "partial":
            terminal_status = "partial"
        elif committee_res.outcome == "failed":
            terminal_status = "failed"

        all_arguments = list(committee_res.initial_arguments.values())
        target_arg_ids: dict[str, str] = {}
        run_claims = [
            {
                "claim_id": d.claim_id,
                "admission_status": d.status,
                "reason": d.reason,
            }
            for d in admission.decisions
            if d.claim_id is not None
        ]
        manifest = {
            **intent_manifest,
            "pipeline_stage": terminal_status if terminal_status != "completed" else committee_res.outcome,
            "outcome": committee_res.outcome,
            "data_mode": data_mode,
            "model_mode": model_mode,
            "is_synthetic": True,
            "fixture_label": "FICTIONAL_FIXTURE",
            "disclosure": risk_result.disclosure,
            "quant_summary": quant_summary,
            "missing_categories": admission.missing_categories,
            "evidence_decisions": [
                {
                    "evidence_id": d.evidence_id,
                    "claim_id": d.claim_id,
                    "status": d.status,
                    "reason": d.reason,
                    "origin_cluster": d.origin_cluster,
                }
                for d in admission.decisions
            ],
            "committee_calls": len(committee_res.call_records),
            "committee_retries_used": committee_res.retries_used,
            "committee_errors": [e.model_dump(mode="json") for e in committee_res.errors],
            "challenges": [c.model_dump(mode="json") for c in committee_res.challenges],
            "snapshot_hash": snapshot_hash,
            "feature_hash": feature_hash,
            "portfolio_input_hash": portfolio_input_hash,
            "policy_hash": policy.policy_hash,
            "policy_version": policy.policy_version,
            "reference_as_of": as_of_dt.isoformat(),
            "counterfactual": parent is not None,
            "judge_gate_disagreement": judge_gate_disagreement,
            "risk_eligibility": {"eligible_company_ids": risk_result.eligible_company_ids,
                                 "rejected_reasons": risk_result.rejected_reasons,
                                 "veto_reasons": risk_result.veto_reasons},
        }
        replay_inputs = {
            "bundle": bundle.model_dump(mode="json"), "as_of": as_of_dt.isoformat(),
            "policy_hash": policy.policy_hash, "policy": policy.model_dump(mode="json"),
            "risk_input": risk_input.model_dump(mode="json"),
        }
        usage = {
            "model_mode": model_mode,
            "model_id": getattr(adapter, "model_id", "mock-deterministic-v1"),
            "input_tokens": committee_res.input_tokens,
            "output_tokens": committee_res.output_tokens,
            "calls_dispatched": len(committee_res.call_records),
            "retries_used": committee_res.retries_used,
        }
        api_error = (
            ApiError(
                code=committee_res.errors[-1].category,
                message=committee_res.errors[-1].message,
                stage="judge",
                retryable=False,
                request_id=_new_id("err"),
            )
            if committee_res.errors
            else None
        )

        shock = None
        comparison = None
        if parent is not None:
            submission = intent_manifest["shock_submission"]
            comparison = compare_bundles(parent, {
                "run": intent["run"].model_copy(update={"status": terminal_status, "error": api_error}),
                "manifest": manifest, "usage": usage, "run_claims": run_claims,
                "forecasts": [forecast], "portfolio": risk_result.snapshot,
                "arguments": all_arguments, "thesis": committee_res.judge_thesis,
            })
            shock = ShockEvent(
                shock_id=intent_manifest["shock_id"], session_id=session_id,
                parent_run_id=parent["run"].run_id, child_run_id=run_id,
                item_hash=submission["item_hash"], permitted_payload="Raw submitted text withheld; see hash and compliance decision.",
                source_hint=None, classification=submission["classification"], comparable=comparison["comparable"],
            )
        repo.commit_validated_bundle(
            session_id=session_id,
            run_id=run_id,
            terminal_status=terminal_status,  # type: ignore[arg-type]
            completed_at=_utc_now(),
            arguments=all_arguments,
            thesis=committee_res.judge_thesis,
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
            target_argument_ids=target_arg_ids,
            replay_inputs=replay_inputs,
            shock=shock,
            shock_diff=comparison,
            verification_attempts=(intent_manifest.get("shock_submission") or {}).get("verification_attempts"),
        )
        return {
            "run_id": run_id,
            "status": terminal_status,
            "outcome": committee_res.outcome,
            "manifest": manifest,
            "usage": usage,
        }
    except Exception as exc:
        err = ApiError(
            code="pipeline_error",
            message=str(exc)[:240],
            stage="failed",
            retryable=False,
            request_id=_new_id("err"),
        )
        repo.update_run_stage(
            run_id=run_id,
            session_id=session_id,
            stage="failed",
            status="failed",
            stage_status="failed",
            sanitized_message=err.message,
            error=err,
        )
        return {
            "run_id": run_id,
            "status": "failed",
            "outcome": "failed",
            "error": err.model_dump(mode="json"),
        }
