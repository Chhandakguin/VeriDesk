"""Semantic controlled-replay inputs and computed, session-scoped comparisons."""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from backend.app.records.hashing import canonical_hash, hash_features, hash_snapshot, semantic_forecast, semantic_portfolio


def numerical_inputs(bundle, claims, calculations, forecast, quant_summary, company_id, as_of, policy):
    """Hash typed values as well as IDs; never hash random calculation/forecast IDs."""
    bars = [b for b in bundle.prices.bars if b.instrument_id == company_id]
    prices = sorted(bars + list(bundle.benchmark.bars), key=lambda b: (b.instrument_id, b.session_date))
    evidence = {e.evidence_id: e for e in bundle.evidence_records}
    admitted_ids = {c.claim_id for c in claims}
    links = sorted((l.claim_id, l.evidence_id) for l in bundle.claim_evidence if l.claim_id in admitted_ids)
    snapshot = hash_snapshot(
        claim_ids=admitted_ids, price_ids=[b.evidence_id for b in prices],
        extra={
            "claims": sorted([c.model_dump(mode="json") for c in claims], key=lambda c: c["claim_id"]),
            "evidence": [evidence[eid].model_dump(mode="json") for _, eid in links],
            "prices": [b.model_dump(mode="json") for b in prices],
            "calendar": [d.model_dump(mode="json") for d in bundle.calendar],
            "rights_version": bundle.rights_version, "as_of": as_of.isoformat(),
        },
    )
    features = hash_features({
        "snapshot_hash": snapshot, "as_of": as_of.isoformat(), "policy_hash": policy.policy_hash,
        "forecast": semantic_forecast(forecast),
        "quant": {k: v for k, v in quant_summary.items() if k != "forecast_id"},
        "calculations": [c.model_dump(mode="json", exclude={"claim_id"}) for c in calculations],
    })
    return snapshot, features


def risk_input_hash(item, policy, as_of):
    """All deterministic risk inputs, including effective judge gate; no stochastic prose."""
    data = item.model_dump(mode="json", exclude={"forecast", "judge_thesis"})
    data["forecast"] = semantic_forecast(item.forecast)
    data["judge_valid_selection"] = bool(item.judge_thesis and item.judge_thesis.status == "valid"
                                        and item.forecast and item.judge_thesis.selected_forecast_id == item.forecast.forecast_id)
    return canonical_hash({"company_input": data, "policy": policy.model_dump(mode="json"),
                           "as_of": as_of.isoformat(), "prior_state": None,
                           "cash_paise": policy.starting_nav_paise})


def compare_bundles(parent: dict[str, Any], child: dict[str, Any]) -> dict[str, Any]:
    """Compare actual committed values; unavailable never means invariant success."""
    pm, cm = parent.get("manifest") or {}, child.get("manifest") or {}
    pr, cr = parent["run"], child["run"]
    pf = semantic_forecast(parent["forecasts"][0]) if parent["forecasts"] else None
    cf = semantic_forecast(child["forecasts"][0]) if child["forecasts"] else None
    pp, cp = semantic_portfolio(parent["portfolio"]), semantic_portfolio(child["portfolio"])
    reasons = []
    if cr.status != "completed" or cm.get("outcome") not in ("complete", "abstained"):
        reasons.append("child_incomplete_or_failed")
    if not pf or not cf or not pp or not cp:
        reasons.append("committed_outputs_unavailable")
    event_keys = ("event", "benchmark_id", "basis", "reference_date", "start_date", "target_date", "method_version", "sample_range")
    event_matches = bool(pf and cf and all(pf[k] == cf[k] for k in event_keys))
    if not event_matches:
        reasons.append("forecast_event_contract_unavailable_or_different")
    raw_replay_unavailable = (
        cm.get("full_numerical_replay_available") is False
        or cm.get("raw_replay_inputs_available") is False
    )
    if raw_replay_unavailable:
        reasons.append("raw_replay_inputs_unavailable")
    hashes = {}
    for key in ("snapshot_hash", "feature_hash", "policy_hash", "portfolio_input_hash"):
        a, b = pm.get(key), cm.get(key)
        hashes[key] = {"parent": a, "child": b, "equal": a == b if a and b else None}
        if not a or not b:
            reasons.append(f"{key}_unavailable")
    comparable = not reasons
    unchanged = all(v["equal"] is True for v in hashes.values())
    forecast_equal = pf == cf if pf and cf else None
    portfolio_equal = pp == cp if pp and cp else None
    stress_equal = pp["stress"] == cp["stress"] if pp and cp else None
    invariant = (
        (forecast_equal and portfolio_equal and stress_equal)
        if comparable and unchanged and not raw_replay_unavailable
        else None
    )
    pc = {x["claim_id"] for x in parent.get("run_claims", []) if x["reason"] == "admitted_verified_fact"}
    cc = {x["claim_id"] for x in child.get("run_claims", []) if x["reason"] == "admitted_verified_fact"}
    is_real_mode = pr.data_mode == "real" or cr.data_mode == "real"
    real_assessment = cm.get("real_shock_assessment")
    prob_delta_status = (
        "undefined_abstained_forecast"
        if pf and cf and (pf["p"] is None or cf["p"] is None)
        else "defined"
        if comparable
        else "unavailable"
    )

    def provenance(bundle):
        r = bundle["run"]
        m = bundle.get("manifest") or {}
        return {"data_mode": r.data_mode, "model_mode": r.model_mode, "model_id": (bundle.get("usage") or {}).get("model_id", r.model_id),
                "is_synthetic": m.get("is_synthetic"), "fixture_label": m.get("fixture_label"),
                "as_of": m.get("reference_as_of"), "policy_version": m.get("policy_version"),
                "usage": bundle.get("usage")}

    limitations = (
        list(real_assessment.get("limitations", []))
        if isinstance(real_assessment, dict) and real_assessment.get("limitations")
        else (
            [
                "Real-market ICICI Bank shock assessment: raw NSE price replay inputs are not retained (ephemeral-only rights), so full numerical replay invariance is unavailable.",
                "RBI text is excluded from unpaid Gemini transfer; pattern inspection is defense in depth.",
            ]
            if is_real_mode
            else [
                "Fictional fixture replay; no external event authentication.",
                "Pattern inspection is defense in depth, not universal injection immunity.",
            ]
        )
    )

    return {
        "parent_id": pr.run_id, "child_id": cr.run_id, "child_status": cr.status,
        "mode": "controlled", "counterfactual": True,
        "comparable": comparable,
        "full_numerical_replay_available": not raw_replay_unavailable,
        "reasons": reasons,
        "provenance": {"parent": provenance(parent), "child": provenance(child)},
        "submitted_evidence": cm.get("shock_submission"),
        "real_shock_assessment": real_assessment,
        "claim_changes": {"added": sorted(cc - pc), "removed": sorted(pc - cc)} if comparable else {"added": sorted(cc - pc), "removed": sorted(pc - cc)} if raw_replay_unavailable else None,
        "hashes": hashes,
        "audit_manifest_hashes": {"parent": canonical_hash(pm, exclude_keys=frozenset()), "child": canonical_hash(cm, exclude_keys=frozenset())},
        "forecast": {
            "parent": pf,
            "child": cf,
            "event_comparable": event_matches,
            "probability_delta": (
                str(Decimal(cf["p"]) - Decimal(pf["p"]))
                if comparable and pf is not None and cf is not None and pf["p"] is not None and cf["p"] is not None
                else None
            ),
            "probability_delta_status": prob_delta_status,
        },
        "portfolio": {"parent": pp, "child": cp,
                      "cash_delta_paise": cp["cash_paise"] - pp["cash_paise"] if comparable else None,
                      "nav_delta_paise": cp["nav_paise"] - pp["nav_paise"] if comparable else None,
                      "eligibility": {"parent": pm.get("risk_eligibility"), "child": cm.get("risk_eligibility")}},
        "stress": {"parent": pp["stress"] if pp else None, "child": cp["stress"] if cp else None,
                   "worst_loss_delta_paise": cp["stress"]["worst_loss_paise"] - pp["stress"]["worst_loss_paise"] if comparable else None},
        "thesis": {"parent": parent["thesis"].model_dump(mode="json") if parent["thesis"] else None,
                   "child": child["thesis"].model_dump(mode="json") if child["thesis"] else None,
                   "judge_gate_disagreement": cm.get("judge_gate_disagreement"), "prose_invariance_required": False,
                   "ai_committee_reassessed": cm.get("ai_committee_reassessed")},
        "uncertainty": {"parent": [a.uncertainty for a in parent["arguments"]], "child": [a.uncertainty for a in child["arguments"]],
                        "child_errors": cm.get("committee_errors", []), "run_error": cr.error.model_dump(mode="json") if cr.error else None},
        "invariants": {"inputs_unchanged": unchanged if comparable else None, "forecast_equal": forecast_equal,
                       "portfolio_equal": portfolio_equal, "stress_equal": stress_equal,
                       "numerical_invariance_held": invariant,
                       "status": "passed" if invariant is True else "failed" if invariant is False else "not_applicable" if comparable else "unavailable"},
        "previous_committed_decision": {"run_id": pr.run_id, "portfolio": pp, "forecast": pf} if not comparable else None,
        "limitations": limitations,
    }
