"""Scoped role runners and strict post-output validators (TASK 009).

Enforces:
- Role-specific system instructions and scoped RoleInput prompts
- Strict Pydantic validation and ID membership checks against allowed_claims,
  allowed_calc_ids, target_argument, and challenges
- Zero tool, DB, policy, or secret privileges for AI roles
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, TypeVar

from pydantic import BaseModel

from backend.app.agents.adapter import ModelAdapter, ModelCallResult
from backend.app.agents.prompts import (
    PROMPT_VERSION,
    build_adjudication_prompt,
    build_challenge_prompt,
    build_initial_analysis_prompt,
    get_role_system_instruction,
)
from backend.app.schemas.agents import (
    AgentArgument,
    AnalystRole,
    ArgumentPhase,
    Challenge,
    CommitteeRole,
    JudgeThesis,
    RoleInput,
)
from backend.app.schemas.risk import ModelMode

T = TypeVar("T", bound=BaseModel)

ANALYST_ROLES: tuple[AnalystRole, ...] = ("fundamental", "market", "quantitative")
RING_CHALLENGE_PAIRS: tuple[tuple[AnalystRole, AnalystRole], ...] = (
    ("fundamental", "market"),
    ("market", "quantitative"),
    ("quantitative", "fundamental"),
)


class RoleValidationError(ValueError):
    """Raised when a model output violates role scope or ID membership rules."""

    category: str = "validation_failure"


@dataclass(frozen=True)
class RoleExecutionResult(Generic[T]):
    """Validated role output paired with model execution metadata."""

    role: CommitteeRole
    output: T
    model_id: str
    model_mode: ModelMode
    prompt_version: str
    latency_ms: float
    attempts: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    provider_id: str = "unknown"
    model_requested: str | None = None


def _allowed_claim_ids(role_input: RoleInput) -> set[str]:
    return {claim.claim_id for claim in role_input.allowed_claims}


def _allowed_calc_ids(role_input: RoleInput) -> set[str]:
    return set(role_input.allowed_calc_ids)


def validate_agent_argument(
    argument: AgentArgument,
    role_input: RoleInput,
    *,
    expected_phase: ArgumentPhase = "initial",
) -> AgentArgument:
    """Validate role, phase, and ID membership of an AgentArgument."""
    if role_input.role == "cro":
        raise RoleValidationError("CRO role cannot produce an analyst AgentArgument.")
    if argument.role != role_input.role:
        raise RoleValidationError(
            f"Argument role '{argument.role}' does not match RoleInput role '{role_input.role}'."
        )
    if argument.phase != expected_phase:
        raise RoleValidationError(
            f"Argument phase '{argument.phase}' does not match expected '{expected_phase}'."
        )
    try:
        argument.validate_membership(
            allowed_claim_ids=_allowed_claim_ids(role_input),
            allowed_calc_ids=_allowed_calc_ids(role_input),
        )
    except ValueError as exc:
        raise RoleValidationError(str(exc)) from exc
    return argument


def validate_challenge(
    challenge: Challenge,
    role_input: RoleInput,
    target_argument: AgentArgument,
) -> Challenge:
    """Validate challenger role, target argument, and ID membership of a Challenge."""
    if role_input.role == "cro":
        raise RoleValidationError("CRO role cannot issue a ring Challenge.")
    if challenge.challenger_role != role_input.role:
        raise RoleValidationError(
            f"Challenge role '{challenge.challenger_role}' does not match '{role_input.role}'."
        )
    if challenge.challenger_role == target_argument.role:
        raise RoleValidationError("An analyst role cannot challenge its own argument.")
    if challenge.target_argument_id != target_argument.argument_id:
        raise RoleValidationError(
            f"Challenge target_argument_id '{challenge.target_argument_id}' does not match "
            f"'{target_argument.argument_id}'."
        )

    allowed_claims = _allowed_claim_ids(role_input)
    bad_challenged = set(challenge.challenged_claim_ids) - allowed_claims
    if bad_challenged:
        raise RoleValidationError(
            f"Unauthorized challenged_claim_ids referenced: {sorted(bad_challenged)}"
        )

    target_claims = set(target_argument.supporting_claim_ids) | set(
        target_argument.opposing_claim_ids
    )
    if target_claims:
        not_in_target = set(challenge.challenged_claim_ids) - target_claims
        if not_in_target:
            raise RoleValidationError(
                f"Challenged claims not cited by target argument: {sorted(not_in_target)}"
            )

    bad_supporting = set(challenge.supporting_claim_ids) - allowed_claims
    if bad_supporting:
        raise RoleValidationError(
            f"Unauthorized supporting_claim_ids referenced: {sorted(bad_supporting)}"
        )
    return challenge


def validate_judge_thesis(
    thesis: JudgeThesis,
    role_input: RoleInput,
    challenges: list[Challenge],
) -> JudgeThesis:
    """Validate CRO JudgeThesis run_id, challenge coverage, claims, and forecast ID."""
    if role_input.role != "cro":
        raise RoleValidationError("Only the 'cro' role can produce a JudgeThesis.")
    if thesis.run_id != role_input.run_id:
        raise RoleValidationError(
            f"JudgeThesis run_id '{thesis.run_id}' does not match '{role_input.run_id}'."
        )

    allowed_claims = _allowed_claim_ids(role_input)
    bad_accepted = set(thesis.accepted_claim_ids) - allowed_claims
    if bad_accepted:
        raise RoleValidationError(
            f"Unauthorized accepted_claim_ids referenced: {sorted(bad_accepted)}"
        )

    expected_challenge_ids = {ch.challenge_id for ch in challenges}
    addressed_ids = set(thesis.addressed_challenge_ids)
    missing_challenges = expected_challenge_ids - addressed_ids
    if missing_challenges:
        raise RoleValidationError(
            f"JudgeThesis did not address all challenges: {sorted(missing_challenges)}"
        )
    extra_challenges = addressed_ids - expected_challenge_ids
    if extra_challenges:
        raise RoleValidationError(
            f"JudgeThesis referenced unknown challenge IDs: {sorted(extra_challenges)}"
        )

    if thesis.selected_forecast_id is not None:
        allowed_forecasts = set(role_input.allowed_forecast_ids)
        if thesis.selected_forecast_id not in allowed_forecasts:
            raise RoleValidationError(
                f"Unauthorized selected_forecast_id '{thesis.selected_forecast_id}'."
            )

    return thesis


def build_cro_response_json_schema(allowed_forecast_ids: list[str]) -> dict[str, any]:
    """Build JudgeThesis JSON schema constraining selected_forecast_id to authorized IDs or null."""
    schema = JudgeThesis.model_json_schema()
    props = schema.get("properties", {})
    if "selected_forecast_id" in props:
        if allowed_forecast_ids:
            props["selected_forecast_id"] = {
                "anyOf": [
                    {"type": "string", "enum": list(allowed_forecast_ids)},
                    {"type": "null"},
                ],
                "default": None,
            }
        else:
            props["selected_forecast_id"] = {"type": "null", "default": None}
    return schema


def _to_execution_result(
    role: CommitteeRole,
    output: T,
    call_result: ModelCallResult[T],
    prompt_version: str,
) -> RoleExecutionResult[T]:
    return RoleExecutionResult(
        role=role,
        output=output,
        model_id=call_result.model_id,
        model_mode=call_result.model_mode,
        prompt_version=prompt_version,
        latency_ms=call_result.latency_ms,
        attempts=call_result.attempts,
        input_tokens=call_result.input_tokens,
        output_tokens=call_result.output_tokens,
        total_tokens=call_result.total_tokens,
        provider_id=getattr(call_result, "provider_id", "unknown"),
        model_requested=getattr(call_result, "model_requested", call_result.model_id),
    )


def run_initial_analysis(
    role_input: RoleInput,
    adapter: ModelAdapter,
) -> RoleExecutionResult[AgentArgument]:
    """Run an isolated first-round analyst call and validate its AgentArgument."""
    if role_input.role == "cro":
        raise RoleValidationError("CRO cannot run first-round analyst analysis.")

    prompt = build_initial_analysis_prompt(role_input)
    system_instruction = get_role_system_instruction(role_input.role)
    call_result = adapter.generate_structured(
        prompt=prompt,
        schema_cls=AgentArgument,
        system_instruction=system_instruction,
        context={"role_input": role_input},
    )
    validated = validate_agent_argument(
        call_result.parsed,
        role_input,
        expected_phase="initial",
    )
    return _to_execution_result(
        role=role_input.role,
        output=validated,
        call_result=call_result,
        prompt_version=role_input.prompt_version or PROMPT_VERSION,
    )


def run_cross_examination(
    role_input: RoleInput,
    target_argument: AgentArgument,
    adapter: ModelAdapter,
) -> RoleExecutionResult[Challenge]:
    """Run a ring cross-examination Challenge call and validate its output."""
    if role_input.role == "cro":
        raise RoleValidationError("CRO cannot run ring cross-examination.")

    prompt = build_challenge_prompt(role_input, target_argument)
    system_instruction = get_role_system_instruction(role_input.role)
    call_result = adapter.generate_structured(
        prompt=prompt,
        schema_cls=Challenge,
        system_instruction=system_instruction,
        context={"role_input": role_input, "target_argument": target_argument},
    )
    validated = validate_challenge(call_result.parsed, role_input, target_argument)
    return _to_execution_result(
        role=role_input.role,
        output=validated,
        call_result=call_result,
        prompt_version=role_input.prompt_version or PROMPT_VERSION,
    )


def run_adjudication(
    role_input: RoleInput,
    prior_arguments: list[AgentArgument],
    challenges: list[Challenge],
    adapter: ModelAdapter,
) -> RoleExecutionResult[JudgeThesis]:
    """Run the Chief Research Officer JudgeThesis call and validate its output."""
    if role_input.role != "cro":
        raise RoleValidationError("Only the 'cro' role can run adjudication.")

    prompt = build_adjudication_prompt(role_input, prior_arguments, challenges)
    system_instruction = get_role_system_instruction("cro")
    cro_schema = build_cro_response_json_schema(role_input.allowed_forecast_ids)
    call_result = adapter.generate_structured(
        prompt=prompt,
        schema_cls=JudgeThesis,
        system_instruction=system_instruction,
        context={
            "role_input": role_input,
            "prior_arguments": prior_arguments,
            "challenges": challenges,
            "json_schema_override": cro_schema,
        },
    )
    validated = validate_judge_thesis(call_result.parsed, role_input, challenges)
    return _to_execution_result(
        role="cro",
        output=validated,
        call_result=call_result,
        prompt_version=role_input.prompt_version or PROMPT_VERSION,
    )
