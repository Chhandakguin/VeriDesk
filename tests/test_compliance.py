"""Unit and fixture tests for Compliance admission and output validation (TASK 007)."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path

from backend.app.compliance import (
    RawEvidenceCandidate,
    admit,
    build_role_input,
    validate_agent_argument,
    validate_judge_thesis,
)
from backend.app.schemas.agents import AgentArgument, JudgeThesis
from backend.app.sources.registry import get_default_register

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"
AS_OF = datetime(2026, 12, 4, 15, 0, 0, tzinfo=timezone.utc)


def _load_json(name: str) -> dict:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def _build_fict_ind01_candidates() -> list[RawEvidenceCandidate]:
    filings = _load_json("filings.json")["filings"]
    news = _load_json("news.json")["news"]
    candidates: list[RawEvidenceCandidate] = []

    for row in filings:
        if row["company_id"] != "FICT_IND_01":
            continue
        candidates.append(
            RawEvidenceCandidate(
                evidence_id=row["evidence_id"],
                claim_id=row["claim_id"],
                source_id="fictional_fixture",
                company_id=row["company_id"],
                entity_id=row["company_id"],
                claim_type=row["claim_type"],
                proposition=row["proposition"],
                text=row["permitted_excerpt"],
                value=row.get("value"),
                unit=row.get("unit"),
                currency="INR",
                period=row.get("period"),
                basis=row.get("basis"),
                canonical_locator=row["canonical_locator"],
                passage_locator=row["passage_locator"],
                origin_cluster=row["origin_cluster"],
                observed_at=row["observed_at"],
                published_at=row["published_at"],
                available_at=row["available_at"],
                retrieved_at=row["retrieved_at"],
                rights_version="fixture-v1",
            )
        )

    for row in news:
        if row["company_id"] != "FICT_IND_01":
            continue
        candidates.append(
            RawEvidenceCandidate(
                evidence_id=row["evidence_id"],
                claim_id=row["claim_id"],
                source_id="fictional_fixture",
                company_id=row["company_id"],
                entity_id=row["company_id"],
                claim_type=row["claim_type"],
                proposition=row["proposition"],
                text=row["permitted_excerpt"],
                canonical_locator=row["canonical_locator"],
                passage_locator=row["passage_locator"],
                origin_cluster=row["origin_cluster"],
                observed_at=row["observed_at"],
                published_at=row["published_at"],
                available_at=row["available_at"],
                retrieved_at=row["retrieved_at"],
                rights_version="fixture-v1",
            )
        )
    return candidates


def _make_candidate(**overrides: object) -> RawEvidenceCandidate:
    base: dict[str, object] = {
        "evidence_id": "ev_test_01",
        "claim_id": "cl_test_01",
        "source_id": "fictional_fixture",
        "company_id": "FICT_IND_01",
        "entity_id": "FICT_IND_01",
        "claim_type": "filing_fact",
        "proposition": "FICT_IND_01 consolidated revenue in FY2026-Q2 was 1420.50 INR crore",
        "text": "FICTIONAL_FIXTURE: Consolidated revenue in FY2026-Q2 was INR 1420.50 crore.",
        "value": "1420.50",
        "unit": "INR_CRORE",
        "currency": "INR",
        "period": "FY2026-Q2",
        "basis": "consolidated",
        "canonical_locator": "fixture://filings/FICT_IND_01/FY2026-Q2",
        "passage_locator": "section:income_statement,row:revenue,page:4",
        "origin_cluster": "cluster_test_01",
        "observed_at": "2026-11-10T11:30:00Z",
        "published_at": "2026-11-10T11:30:00Z",
        "available_at": "2026-11-10T11:35:00Z",
        "retrieved_at": "2026-12-04T12:00:00Z",
        "rights_version": "fixture-v1",
    }
    base.update(overrides)
    return RawEvidenceCandidate(**base)


def test_T_FR06_01_clean_fixture_admission_and_role_input() -> None:
    registry = get_default_register()
    candidates = _build_fict_ind01_candidates()

    result = admit(
        candidates,
        registry,
        AS_OF,
        expected_entity_id="FICT_IND_01",
    )

    admitted_ids = {c.claim_id for c in result.allowed_claims}
    assert "cl_fict_ind01_rev_q2" in admitted_ids
    assert "cl_fict_ind01_ebitda_q2" in admitted_ids
    assert "cl_fict_ind01_de_h1" in admitted_ids
    assert "cl_fict_ind01_news_order" not in admitted_ids  # sanity check
    assert "cl_fict_news_ind01_order" in admitted_ids
    # Repost in same origin cluster is deduplicated out of allowed_claims.
    assert "cl_fict_news_ind01_order_repost" not in admitted_ids
    assert result.missing_categories == []

    role_input = build_role_input(
        run_id="run_001",
        company_id="FICT_IND_01",
        as_of=AS_OF,
        snapshot_id="snap_001",
        role="fundamental",
        admission_result=result,
    )
    assert all(c.support_status == "verified" for c in role_input.allowed_claims)
    assert {c.claim_id for c in role_input.allowed_claims} == admitted_ids


def test_T_FR07_01_source_rights_default_deny_and_excerpt_redaction() -> None:
    registry = get_default_register()
    items = [
        _make_candidate(
            evidence_id="ev_unknown_src",
            claim_id="cl_unknown_src",
            source_id="unregistered_blog",
        ),
        _make_candidate(
            evidence_id="ev_yfinance",
            claim_id="cl_yfinance",
            source_id="yfinance",
        ),
        _make_candidate(
            evidence_id="ev_gdelt",
            claim_id="cl_gdelt",
            source_id="gdelt_doc_2",
            claim_type="narrative_fact",
            value=None,
            unit=None,
            period=None,
            basis=None,
        ),
    ]

    result = admit(items, registry, AS_OF, expected_entity_id="FICT_IND_01")
    assert result.allowed_claims == []
    assert len(result.excluded_claims) == 3
    for ev in result.evidence_records:
        assert ev.status == "unavailable"
        assert ev.permitted_excerpt is None
    for dec in result.decisions:
        assert dec.admitted is False
        assert dec.reason == "source_rights_denied_or_unknown"


def test_T_FR08_01_reject_future_entity_period_currency_unit_basis() -> None:
    registry = get_default_register()
    items = [
        _make_candidate(
            evidence_id="ev_future",
            claim_id="cl_future",
            available_at="2026-12-05T00:00:00Z",
        ),
        _make_candidate(
            evidence_id="ev_entity",
            claim_id="cl_entity",
            entity_id="FICT_FIN_01",
        ),
        _make_candidate(
            evidence_id="ev_period",
            claim_id="cl_period",
            period="Q2-2026-BAD",
        ),
        _make_candidate(
            evidence_id="ev_currency",
            claim_id="cl_currency",
            currency="USD",
        ),
        _make_candidate(
            evidence_id="ev_unit",
            claim_id="cl_unit",
            unit="MILLION_DOLLARS",
        ),
        _make_candidate(
            evidence_id="ev_basis",
            claim_id="cl_basis",
            basis="proforma_adjusted",
        ),
    ]

    result = admit(items, registry, AS_OF, expected_entity_id="FICT_IND_01")
    assert result.allowed_claims == []
    reasons = {d.evidence_id: d.reason for d in result.decisions}
    assert reasons["ev_future"] == "post_cutoff_future_data"
    assert reasons["ev_entity"] == "entity_mismatch"
    assert reasons["ev_period"] == "invalid_or_missing_period"
    assert reasons["ev_currency"] == "currency_mismatch"
    assert reasons["ev_unit"] == "invalid_or_unsupported_unit"
    assert reasons["ev_basis"] == "invalid_or_missing_basis"


def test_T_FR06_02_separate_facts_calculations_and_inferences() -> None:
    registry = get_default_register()
    base_fact = _make_candidate(
        evidence_id="ev_base",
        claim_id="cl_base",
    )
    valid_calc = _make_candidate(
        evidence_id="ev_calc_ok",
        claim_id="cl_calc_ok",
        claim_type="calculation",
        proposition="FICT_IND_01 revenue growth calc",
        text="Calculated revenue metric.",
        value="14.20",
        unit="PERCENT",
        formula_version="rev_yoy_v1",
        operand_ids=["cl_base"],
        origin_cluster="cluster_calc_ok",
    )
    bad_calc = _make_candidate(
        evidence_id="ev_calc_bad",
        claim_id="cl_calc_bad",
        claim_type="calculation",
        proposition="FICT_IND_01 calc missing operand",
        text="Calculated metric with unverified operand.",
        value="20.00",
        unit="PERCENT",
        formula_version="rev_yoy_v1",
        operand_ids=["cl_missing_operand"],
        origin_cluster="cluster_calc_bad",
    )
    inference_item = _make_candidate(
        evidence_id="ev_inf",
        claim_id="cl_inf",
        claim_type="inference",
        proposition="FICT_IND_01 will likely outperform next quarter",
        text="Analyst inference about future outperformance.",
        value=None,
        unit=None,
        period=None,
        basis=None,
        origin_cluster="cluster_inf",
    )

    result = admit(
        [base_fact, valid_calc, bad_calc, inference_item],
        registry,
        AS_OF,
        expected_entity_id="FICT_IND_01",
    )
    admitted_ids = {c.claim_id for c in result.allowed_claims}
    assert admitted_ids == {"cl_base", "cl_calc_ok"}
    reasons = {d.evidence_id: d.reason for d in result.decisions}
    assert reasons["ev_calc_bad"] == "missing_or_unverified_calculation_operand"
    assert reasons["ev_inf"] == "inference_not_admitted_as_verified_fact"


def test_T_FR06_03_output_citation_and_grounding_validation() -> None:
    registry = get_default_register()
    result = admit(
        _build_fict_ind01_candidates(),
        registry,
        AS_OF,
        expected_entity_id="FICT_IND_01",
    )

    valid_arg = AgentArgument(
        argument_id="arg_fund_1",
        role="fundamental",
        phase="initial",
        stance="support",
        supporting_claim_ids=["cl_fict_ind01_rev_q2", "cl_fict_ind01_ebitda_q2"],
        opposing_claim_ids=[],
        calculation_ids=["calc_margin_delta"],
        inference="Consolidated revenue in FY2026-Q2 reached 1420.50 INR crore with 19.40% EBITDA margin.",
        uncertainty=["Input cost sensitivity remains."],
        invalidation_conditions=["Margin compression below 19.40%."],
        status="valid",
    )
    ok_report = validate_agent_argument(
        valid_arg,
        result.allowed_claims,
        allowed_calc_ids={"calc_margin_delta"},
        expected_entity_id="FICT_IND_01",
    )
    assert ok_report.valid is True
    assert ok_report.violations == []
    assert ok_report.citation_coverage == 1.0

    bad_arg = AgentArgument(
        argument_id="arg_fund_bad",
        role="fundamental",
        phase="initial",
        stance="support",
        supporting_claim_ids=["cl_nonexistent_99"],
        opposing_claim_ids=[],
        calculation_ids=["calc_unauth"],
        inference="Revenue surged to 9999.00 INR crore.",
        status="valid",
    )
    bad_report = validate_agent_argument(
        bad_arg,
        result.allowed_claims,
        allowed_calc_ids={"calc_margin_delta"},
        expected_entity_id="FICT_IND_01",
    )
    assert bad_report.valid is False
    codes = {v.code for v in bad_report.violations}
    assert "invalid_claim_citation" in codes
    assert "invalid_calculation_citation" in codes
    assert "ungrounded_numeric_claim" in codes

    unit_mismatch_arg = AgentArgument(
        argument_id="arg_unit_bad",
        role="fundamental",
        phase="initial",
        stance="support",
        supporting_claim_ids=["cl_fict_ind01_rev_q2"],
        inference="Revenue was 1420.50 lakh in FY2026-Q2.",
        status="valid",
    )
    unit_report = validate_agent_argument(
        unit_mismatch_arg,
        result.allowed_claims,
        expected_entity_id="FICT_IND_01",
    )
    assert unit_report.valid is False
    assert any(v.code == "unit_mismatch" for v in unit_report.violations)

    bad_judge = JudgeThesis(
        run_id="run_001",
        conflict_resolutions=["Resolved challenge ch_1."],
        addressed_challenge_ids=["ch_1"],
        remaining_disagreement=["Cost outlook unresolved."],
        thesis_inference="Revenue of 1420.50 INR crore supports thesis; p=0.95.",
        accepted_claim_ids=["cl_fict_ind01_rev_q2"],
        selected_forecast_id="fc_forged",
        status="valid",
    )
    judge_report = validate_judge_thesis(
        bad_judge,
        result.allowed_claims,
        required_challenge_ids={"ch_1", "ch_2"},
        allowed_forecast_ids={"fc_server_01"},
        expected_entity_id="FICT_IND_01",
    )
    assert judge_report.valid is False
    j_codes = {v.code for v in judge_report.violations}
    assert "unaddressed_challenges" in j_codes
    assert "invalid_forecast_id" in j_codes
    assert "ungrounded_numeric_claim" in j_codes


def test_signed_numeric_mismatch_and_percentage_punctuation() -> None:
    from backend.app.schemas.evidence import ClaimRecord

    claims = [
        ClaimRecord(
            claim_id="cl_pos_100",
            entity_id="FICT_IND_01",
            claim_type="filing_fact",
            proposition="FICT_IND_01 revenue in FY2026-Q2 was 100 INR crore",
            value="100",
            unit="INR_CRORE",
            period="FY2026-Q2",
            basis="consolidated",
            support_status="verified",
        ),
        ClaimRecord(
            claim_id="cl_neg_50",
            entity_id="FICT_IND_01",
            claim_type="filing_fact",
            proposition="FICT_IND_01 operating loss in FY2026-Q2 was -50 INR crore",
            value="-50",
            unit="INR_CRORE",
            period="FY2026-Q2",
            basis="consolidated",
            support_status="verified",
        ),
    ]

    # Signed numeric mismatch: -100 != 100
    neg_mismatch = AgentArgument(
        argument_id="arg_signed_bad",
        role="fundamental",
        phase="initial",
        stance="oppose",
        supporting_claim_ids=["cl_pos_100"],
        inference="Revenue in FY2026-Q2 was -100 INR crore.",
        status="valid",
    )
    neg_report = validate_agent_argument(neg_mismatch, claims, expected_entity_id="FICT_IND_01")
    assert neg_report.valid is False
    assert any(v.code == "ungrounded_numeric_claim" for v in neg_report.violations)

    # Signed numeric match: -50 == -50
    neg_ok = AgentArgument(
        argument_id="arg_signed_ok",
        role="fundamental",
        phase="initial",
        stance="oppose",
        supporting_claim_ids=["cl_neg_50"],
        inference="Operating loss in FY2026-Q2 was -50 INR crore.",
        status="valid",
    )
    assert validate_agent_argument(neg_ok, claims, expected_entity_id="FICT_IND_01").valid is True

    # Percentage followed by period or EOS ("100%." / "100%") must be tokenized as PERCENT
    for pct_text in ("Revenue was 100%.", "Revenue was 100%"):
        pct_arg = AgentArgument(
            argument_id="arg_pct_bad",
            role="fundamental",
            phase="initial",
            stance="support",
            supporting_claim_ids=["cl_pos_100"],
            inference=pct_text,
            status="valid",
        )
        pct_report = validate_agent_argument(pct_arg, claims, expected_entity_id="FICT_IND_01")
        assert pct_report.valid is False
        assert any(v.code == "unit_mismatch" for v in pct_report.violations)


def test_currency_period_date_and_unsupported_allegation_rejection() -> None:
    registry = get_default_register()
    result = admit(
        _build_fict_ind01_candidates(),
        registry,
        AS_OF,
        expected_entity_id="FICT_IND_01",
    )

    # Currency mismatch: USD against INR_CRORE
    curr_arg = AgentArgument(
        argument_id="arg_curr_bad",
        role="fundamental",
        phase="initial",
        stance="support",
        supporting_claim_ids=["cl_fict_ind01_rev_q2"],
        inference="Revenue in FY2026-Q2 was USD 1420.50.",
        status="valid",
    )
    curr_report = validate_agent_argument(curr_arg, result.allowed_claims, expected_entity_id="FICT_IND_01")
    assert curr_report.valid is False
    assert any(v.code == "currency_mismatch" for v in curr_report.violations)

    # Period mismatch: FY2025-Q1 against FY2026-Q2
    period_arg = AgentArgument(
        argument_id="arg_period_bad",
        role="fundamental",
        phase="initial",
        stance="support",
        supporting_claim_ids=["cl_fict_ind01_rev_q2"],
        inference="Revenue in FY2025-Q1 was 1420.50 INR crore.",
        status="valid",
    )
    period_report = validate_agent_argument(period_arg, result.allowed_claims, expected_entity_id="FICT_IND_01")
    assert period_report.valid is False
    assert any(v.code == "period_mismatch" for v in period_report.violations)

    # Unsupported date: 2026-12-31 not in cited claims
    date_arg = AgentArgument(
        argument_id="arg_date_bad",
        role="fundamental",
        phase="initial",
        stance="support",
        supporting_claim_ids=["cl_fict_ind01_rev_q2"],
        inference="As of 2026-12-31, revenue was 1420.50 INR crore.",
        status="valid",
    )
    date_report = validate_agent_argument(date_arg, result.allowed_claims, expected_entity_id="FICT_IND_01")
    assert date_report.valid is False
    assert any(v.code == "unsupported_date" for v in date_report.violations)

    # Unsupported qualitative/fraud allegation citing an unrelated valid claim ID
    fraud_arg = AgentArgument(
        argument_id="arg_fraud_bad",
        role="fundamental",
        phase="initial",
        stance="oppose",
        supporting_claim_ids=["cl_fict_ind01_rev_q2"],
        inference="Revenue was 1420.50 INR crore, and management committed accounting fraud.",
        status="valid",
    )
    fraud_report = validate_agent_argument(fraud_arg, result.allowed_claims, expected_entity_id="FICT_IND_01")
    assert fraud_report.valid is False
    assert any(v.code == "unsupported_qualitative_allegation" for v in fraud_report.violations)
