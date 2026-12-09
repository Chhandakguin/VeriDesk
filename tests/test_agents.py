"""Offline unit tests for backend/app/agents/prompts.py and roles.py (TASK 009).

Consumes ZERO live Gemini API quota.
"""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from backend.app.agents.adapter import MockModelAdapter
from backend.app.agents.prompts import (
    PROMPT_VERSION,
    build_adjudication_prompt,
    build_challenge_prompt,
    build_initial_analysis_prompt,
    get_role_system_instruction,
)
from backend.app.agents.roles import (
    ANALYST_ROLES,
    RING_CHALLENGE_PAIRS,
    RoleValidationError,
    run_adjudication,
    run_cross_examination,
    run_initial_analysis,
    validate_agent_argument,
    validate_challenge,
    validate_judge_thesis,
)
from backend.app.schemas.agents import (
    AgentArgument,
    Challenge,
    CommitteeRole,
    JudgeThesis,
    RoleInput,
)
from backend.app.schemas.evidence import ClaimRecord


def _sample_claims() -> list[ClaimRecord]:
    return [
        ClaimRecord(
            claim_id="CLM-001",
            entity_id="COMP-SYN-01",
            claim_type="filing_fact",
            proposition="Synthetic revenue grew 12% YoY in FY26Q2.",
            value="12",
            unit="percent",
            period="FY26Q2",
            basis="consolidated",
            support_status="verified",
        ),
        ClaimRecord(
            claim_id="CLM-002",
            entity_id="COMP-SYN-01",
            claim_type="narrative_fact",
            proposition="Deduplicated news cluster notes supplier concentration.",
            support_status="verified",
        ),
    ]


def _make_role_input(role: CommitteeRole) -> RoleInput:
    return RoleInput(
        run_id="RUN-001",
        company_id="COMP-SYN-01",
        as_of=date(2026, 12, 10),
        snapshot_id="SNAP-001",
        role=role,
        allowed_claims=_sample_claims(),
        allowed_calc_ids=["FCST-001", "CALC-001"],
        missing_categories=[],
        prior_arguments=[],
        prompt_version=PROMPT_VERSION,
    )


def test_T_FR04_01_distinct_role_system_instructions_and_prompts() -> None:
    """All four approved roles have distinct system instructions and boundary rules."""
    instructions = {role: get_role_system_instruction(role) for role in (*ANALYST_ROLES, "cro")}
    assert len(set(instructions.values())) == 4
    assert "Negative-Space Investigation" in instructions["fundamental"]
    assert "Narrative Intelligence" in instructions["market"]
    assert "Statistical & Probabilistic" in instructions["quantitative"]
    assert "Chief Research Officer" in instructions["cro"]
    for text in instructions.values():
        assert "untrusted data" in text
        assert "NO tool, database, shell, network, secret, or policy-edit privileges" in text

    p_fund = build_initial_analysis_prompt(_make_role_input("fundamental"))
    p_mkt = build_initial_analysis_prompt(_make_role_input("market"))
    assert "fundamental" in p_fund
    assert "market" in p_mkt
    assert p_fund != p_mkt


def test_T_FR04_02_all_four_roles_execute_with_explicit_mock_label() -> None:
    """All 3 analysts, 3 ring challenges, and CRO adjudication succeed with MockModelAdapter."""
    adapter = MockModelAdapter()
    initial_args: dict[str, AgentArgument] = {}

    for role in ANALYST_ROLES:
        res = run_initial_analysis(_make_role_input(role), adapter)
        assert res.model_mode == "mock"
        assert res.role == role
        assert res.output.role == role
        assert res.output.phase == "initial"
        initial_args[role] = res.output

    challenges: list[Challenge] = []
    for challenger, target in RING_CHALLENGE_PAIRS:
        res_ch = run_cross_examination(
            _make_role_input(challenger),
            initial_args[target],
            adapter,
        )
        assert res_ch.model_mode == "mock"
        assert res_ch.output.challenger_role == challenger
        assert res_ch.output.target_argument_id == initial_args[target].argument_id
        challenges.append(res_ch.output)

    cro_res = run_adjudication(
        _make_role_input("cro"),
        list(initial_args.values()),
        challenges,
        adapter,
    )
    assert cro_res.model_mode == "mock"
    assert cro_res.role == "cro"
    assert cro_res.output.selected_forecast_id == "FCST-001"
    assert set(cro_res.output.addressed_challenge_ids) == {c.challenge_id for c in challenges}


def test_T_SEC01_01_prohibited_fields_and_urls_rejected() -> None:
    """RoleInput and AgentArgument reject extra fields, tool privileges, and arbitrary URLs."""
    with pytest.raises(ValidationError):
        RoleInput(
            run_id="RUN-001",
            company_id="COMP-SYN-01",
            as_of=date(2026, 12, 10),
            snapshot_id="SNAP-001",
            role="fundamental",
            allowed_claims=_sample_claims(),
            prompt_version=PROMPT_VERSION,
            tools=["shell_exec"],  # type: ignore[call-arg]
        )

    with pytest.raises(ValidationError):
        AgentArgument(
            argument_id="arg-1",
            role="fundamental",
            phase="initial",
            stance="support",
            supporting_claim_ids=["CLM-001"],
            inference="See https://evil.example.com for unverified rumor.",
            status="valid",
        )

    with pytest.raises(ValidationError):
        AgentArgument(
            argument_id="arg-1",
            role="fundamental",
            phase="initial",
            stance="support",
            supporting_claim_ids=["CLM-001"],
            inference="Grounded text.",
            status="valid",
            target_weight=0.25,  # type: ignore[call-arg]
        )


def test_T_FR06_01_id_membership_rejection_across_roles() -> None:
    """Validators reject invented claim IDs, calc IDs, wrong targets, and missed challenges."""
    fund_input = _make_role_input("fundamental")
    bad_claim_arg = AgentArgument(
        argument_id="arg-fund-1",
        role="fundamental",
        phase="initial",
        stance="support",
        supporting_claim_ids=["CLM-INVENTED"],
        inference="Grounded inference.",
        status="valid",
    )
    with pytest.raises(RoleValidationError, match="Unauthorized claim IDs"):
        validate_agent_argument(bad_claim_arg, fund_input)

    bad_calc_arg = AgentArgument(
        argument_id="arg-quant-1",
        role="quantitative",
        phase="initial",
        stance="support",
        supporting_claim_ids=["CLM-001"],
        calculation_ids=["FCST-INVENTED"],
        inference="Grounded quant inference.",
        status="valid",
    )
    with pytest.raises(RoleValidationError, match="Unauthorized calculation IDs"):
        validate_agent_argument(bad_calc_arg, _make_role_input("quantitative"))

    target_arg = AgentArgument(
        argument_id="arg-mkt-1",
        role="market",
        phase="initial",
        stance="mixed",
        supporting_claim_ids=["CLM-002"],
        inference="Market narrative inference.",
        status="valid",
    )
    bad_challenge = Challenge(
        challenge_id="chg-1",
        challenger_role="fundamental",
        target_argument_id="arg-mkt-1",
        challenged_claim_ids=["CLM-001"],  # Not cited by target_arg
        objection="Objection.",
        response_to_objection_or_revision="Revised view.",
        unresolved_issue="Open issue.",
    )
    with pytest.raises(RoleValidationError, match="not cited by target argument"):
        validate_challenge(bad_challenge, fund_input, target_arg)

    valid_challenge = Challenge(
        challenge_id="chg-1",
        challenger_role="fundamental",
        target_argument_id="arg-mkt-1",
        challenged_claim_ids=["CLM-002"],
        objection="Objection.",
        response_to_objection_or_revision="Revised view.",
        unresolved_issue="Open issue.",
    )
    cro_input = _make_role_input("cro")
    missed_challenge_thesis = JudgeThesis(
        run_id="RUN-001",
        addressed_challenge_ids=[],
        thesis_inference="Adjudication.",
        accepted_claim_ids=["CLM-001"],
        selected_forecast_id="FCST-001",
        status="valid",
    )
    with pytest.raises(RoleValidationError, match="did not address all challenges"):
        validate_judge_thesis(missed_challenge_thesis, cro_input, [valid_challenge])

    bad_forecast_thesis = JudgeThesis(
        run_id="RUN-001",
        addressed_challenge_ids=["chg-1"],
        thesis_inference="Adjudication.",
        accepted_claim_ids=["CLM-001"],
        selected_forecast_id="FCST-FAKE",
        status="valid",
    )
    with pytest.raises(RoleValidationError, match="Unauthorized selected_forecast_id"):
        validate_judge_thesis(bad_forecast_thesis, cro_input, [valid_challenge])


def test_T_FR04_03_role_boundary_guards() -> None:
    """CRO cannot run analyst calls; analysts cannot run adjudication or self-challenge."""
    adapter = MockModelAdapter()
    with pytest.raises(RoleValidationError):
        run_initial_analysis(_make_role_input("cro"), adapter)

    with pytest.raises(RoleValidationError):
        run_adjudication(_make_role_input("fundamental"), [], [], adapter)

    fund_arg = run_initial_analysis(_make_role_input("fundamental"), adapter).output
    with pytest.raises(ValueError, match="cannot challenge its own"):
        build_challenge_prompt(_make_role_input("fundamental"), fund_arg)

    with pytest.raises(ValueError, match="Only the 'cro' role"):
        build_adjudication_prompt(_make_role_input("market"), [fund_arg], [])
