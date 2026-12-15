"""Fail-closed zero-network replay verification and pinned manifest builders (M2-4)."""

from __future__ import annotations

from datetime import datetime, timezone
import hmac
import json
from typing import Any, Literal

from pydantic import Field, ValidationError

from backend.app.agents.prompts import PROMPT_VERSION, ROLE_SYSTEM_INSTRUCTIONS
from backend.app.compliance.validator import (
    validate_agent_argument as compliance_validate_argument,
    validate_judge_thesis as compliance_validate_thesis,
)
from backend.app.config import Settings
from backend.app.policy import InstitutionalPolicy
from backend.app.records.hashing import canonical_hash
from backend.app.records.repository import (
    MissingSourceLineageError,
    RecordNotFoundError,
    ResearchRepository,
    SessionIsolationError,
)
from backend.app.schemas.agents import AgentArgument, Challenge, JudgeThesis
from backend.app.schemas.common import StrictModel
from backend.app.schemas.evidence import ClaimRecord
from backend.app.schemas.forecast import Forecast
from backend.app.schemas.risk import PortfolioSnapshot
from backend.app.sources.registry import SourceRightsError, SourceRightsRegister

CLAIM_AI_PROMPT_VERSION = "claim_v1"
CLAIM_AI_SYSTEM_INSTRUCTION = (
    "ROLE: Bounded Financial Claim Synthesizer.\n"
    "MANDATE: Summarize ONLY the deterministically grounded evidence_refs and verdict "
    "for cleared synthetic/fixture inputs. Never override deterministic verdicts, "
    "never infer contradiction from missing evidence, never include URLs, and return valid JSON."
)


class ClaimLiveSynthesis(StrictModel):
    """Strict structured output schema for optional live claim synthesis."""

    summary_rationale: str = Field(min_length=5, max_length=1200)
    cited_claim_ids: list[str] = Field(default_factory=list)
    additional_limitations: list[str] = Field(default_factory=list)


class ReplayIntegrityError(Exception):
    """Fail-closed replay verification error mapping directly to 403/404/409 codes."""

    def __init__(
        self,
        *,
        status_code: int,
        code: Literal["REPLAY_NOT_FOUND", "REPLAY_INTEGRITY_MISMATCH", "SOURCE_RIGHTS_DENIED"],
        message: str,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _digest_match(expected: str, actual: str) -> bool:
    if not expected or not actual:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), actual.encode("utf-8"))


def compute_committee_schema_hash() -> str:
    """Compute canonical SHA-256 over the strict committee, forecast, and portfolio schemas."""
    return canonical_hash(
        {
            "AgentArgument": AgentArgument.model_json_schema(),
            "Challenge": Challenge.model_json_schema(),
            "JudgeThesis": JudgeThesis.model_json_schema(),
            "Forecast": Forecast.model_json_schema(),
            "PortfolioSnapshot": PortfolioSnapshot.model_json_schema(),
        },
        exclude_keys=frozenset(),
    )


def compute_committee_prompt_hash(prompt_version: str) -> str:
    """Compute canonical SHA-256 binding prompt_version and immutable role system instructions."""
    return canonical_hash(
        {
            "prompt_version": prompt_version,
            "roles": dict(sorted(ROLE_SYSTEM_INSTRUCTIONS.items())),
        },
        exclude_keys=frozenset(),
    )


def compute_claim_schema_hash() -> str:
    """Compute canonical SHA-256 over the claim synthesis schema and output structure."""
    return canonical_hash(
        {
            "ClaimLiveSynthesis": ClaimLiveSynthesis.model_json_schema(),
            "verdicts": ["verified", "unverified", "contradicted", "suspicious"],
        },
        exclude_keys=frozenset(),
    )


def compute_claim_prompt_hash(prompt_version: str = CLAIM_AI_PROMPT_VERSION) -> str:
    """Compute canonical SHA-256 binding claim AI prompt version and system instructions."""
    return canonical_hash(
        {
            "prompt_version": prompt_version,
            "instruction": CLAIM_AI_SYSTEM_INSTRUCTION,
        },
        exclude_keys=frozenset(),
    )


def compute_settings_hash(
    settings: Settings,
    *,
    data_mode: str,
    execution_mode: str,
) -> str:
    """Hash non-secret execution settings that affect model, destination, and rights behavior."""
    return canonical_hash(
        {
            "data_mode": data_mode,
            "execution_mode": execution_mode,
            "gemini_model": settings.gemini_model.strip(),
            "groq_model": settings.groq_model.strip(),
            "gemini_destination": settings.gemini_destination,
            "groq_destination": settings.groq_destination,
            "enable_real_ai_transfer": bool(settings.enable_real_ai_transfer),
            "allow_real_mode": bool(settings.allow_real_mode),
        },
        exclude_keys=frozenset(),
    )


def compute_run_input_hash(
    *,
    company_id: str,
    data_mode: str,
    replay_inputs: dict[str, Any],
    snapshot_hash: str,
    feature_hash: str,
    portfolio_input_hash: str,
) -> str:
    """Hash frozen run inputs and verified data snapshot hashes."""
    return canonical_hash(
        {
            "company_id": company_id,
            "data_mode": data_mode,
            "as_of": replay_inputs.get("as_of"),
            "bundle": replay_inputs.get("bundle"),
            "risk_input": replay_inputs.get("risk_input"),
            "snapshot_hash": snapshot_hash,
            "feature_hash": feature_hash,
            "portfolio_input_hash": portfolio_input_hash,
        },
        exclude_keys=frozenset(),
    )


def compute_run_output_hash(
    *,
    arguments: list[AgentArgument],
    challenges: list[dict[str, Any]],
    thesis: JudgeThesis | None,
    forecasts: list[Forecast],
    portfolio: PortfolioSnapshot | None,
) -> str:
    """Hash serialized validated run artifacts to detect silent DB or manifest tampering."""
    return canonical_hash(
        {
            "arguments": [a.model_dump(mode="json") for a in arguments],
            "challenges": challenges,
            "thesis": thesis.model_dump(mode="json") if thesis is not None else None,
            "forecasts": [f.model_dump(mode="json") for f in forecasts],
            "portfolio": portfolio.model_dump(mode="json") if portfolio is not None else None,
        },
        exclude_keys=frozenset(),
    )


def compute_claim_input_hash(
    *,
    claim_text: str,
    company_id: str | None,
    as_of: str | None,
    source_url: str | None,
    data_mode: str,
) -> str:
    """Hash bounded claim verification request inputs."""
    return canonical_hash(
        {
            "claim_text": claim_text.strip(),
            "company_id": company_id,
            "as_of": as_of,
            "source_url": source_url,
            "data_mode": data_mode,
        },
        exclude_keys=frozenset(),
    )


def compute_claim_output_hash(payload: dict[str, Any]) -> str:
    """Hash core claim verification output fields for tamper detection."""
    stable = {
        "verdict": payload.get("verdict"),
        "normalized_proposition": payload.get("normalized_proposition"),
        "reasons": payload.get("reasons"),
        "sub_claims": payload.get("sub_claims"),
        "evidence_refs": payload.get("evidence_refs"),
        "limitations": payload.get("limitations"),
        "provenance": payload.get("provenance"),
    }
    return canonical_hash(stable, exclude_keys=frozenset())


def _enforce_replay_source_rights(
    *,
    source_ids: list[str],
    register: SourceRightsRegister,
) -> None:
    if not source_ids:
        raise ReplayIntegrityError(
            status_code=403,
            code="SOURCE_RIGHTS_DENIED",
            message="Replay source lineage is missing or empty.",
        )
    for sid in sorted(set(source_ids)):
        entry = register.get(sid)
        if entry is None or entry.excluded or entry.storage_ttl_seconds == 0:
            raise ReplayIntegrityError(
                status_code=403,
                code="SOURCE_RIGHTS_DENIED",
                message=f"Access denied by current source rights policy for '{sid}'.",
            )
        ops = ("display", "derived_output") if sid == "nse_mcp_bhavcopy" else ("storage", "display", "derived_output")
        for op in ops:
            try:
                register.require_operation_permitted(sid, op)
            except SourceRightsError as exc:
                raise ReplayIntegrityError(
                    status_code=403,
                    code="SOURCE_RIGHTS_DENIED",
                    message=f"Access denied by current source rights policy for '{sid}' ({exc.operation}={exc.state}).",
                ) from exc


def build_run_replay_manifest_record(
    *,
    run_id: str,
    session_id: str,
    company_id: str,
    data_mode: str,
    execution_mode: str,
    source_ids: list[str],
    replay_inputs: dict[str, Any],
    snapshot_hash: str,
    feature_hash: str,
    portfolio_input_hash: str,
    prompt_version: str,
    model_id: str,
    provider_id: str,
    settings: Settings,
    policy: InstitutionalPolicy,
    executed_at: datetime,
    usage: dict[str, Any],
    arguments: list[AgentArgument],
    challenges: list[dict[str, Any]],
    thesis: JudgeThesis | None,
    forecasts: list[Forecast],
    portfolio: PortfolioSnapshot | None,
    public_bundled_replay: bool = False,
) -> dict[str, Any]:
    """Build an independently pinned replay_manifests record during atomic commit."""
    input_hash = compute_run_input_hash(
        company_id=company_id,
        data_mode=data_mode,
        replay_inputs=replay_inputs,
        snapshot_hash=snapshot_hash,
        feature_hash=feature_hash,
        portfolio_input_hash=portfolio_input_hash,
    )
    output_hash = compute_run_output_hash(
        arguments=arguments,
        challenges=challenges,
        thesis=thesis,
        forecasts=forecasts,
        portfolio=portfolio,
    )
    pinned_payload = {
        "arguments": [a.model_dump(mode="json") for a in arguments],
        "challenges": challenges,
        "thesis": thesis.model_dump(mode="json") if thesis is not None else None,
        "forecasts": [f.model_dump(mode="json") for f in forecasts],
        "portfolio": portfolio.model_dump(mode="json") if portfolio is not None else None,
    }
    return {
        "replay_id": run_id,
        "record_kind": "run",
        "session_id": session_id,
        "public_bundled_replay": public_bundled_replay,
        "data_mode": data_mode,
        "execution_mode": execution_mode,
        "source_ids": sorted(set(source_ids)),
        "input_hash": input_hash,
        "schema_hash": compute_committee_schema_hash(),
        "prompt_version": prompt_version,
        "prompt_hash": compute_committee_prompt_hash(prompt_version),
        "model_id": model_id,
        "provider_id": provider_id,
        "settings_hash": compute_settings_hash(
            settings,
            data_mode=data_mode,
            execution_mode=execution_mode,
        ),
        "policy_hash": policy.policy_hash,
        "output_hash": output_hash,
        "original_executed_at": executed_at.astimezone(timezone.utc).isoformat(),
        "original_usage": dict(usage),
        "pinned_payload": pinned_payload,
    }


def verify_and_prepare_run_replay(
    repo: ResearchRepository,
    *,
    replay_run_id: str,
    session_id: str,
    settings: Settings,
    register: SourceRightsRegister,
    policy: InstitutionalPolicy,
) -> dict[str, Any]:
    """Re-verify replay manifest hashes, DB artifacts, schemas, compliance, and current rights."""
    repo.purge_expired_or_revoked_evidence(register)
    manifest_row = repo.get_replay_manifest(
        replay_run_id,
        record_kind="run",
        session_id=session_id,
    )
    if manifest_row is None:
        raise ReplayIntegrityError(
            status_code=404,
            code="REPLAY_NOT_FOUND",
            message="Replay source run was not found or is not accessible in this session.",
        )

    owner_session_id = str(manifest_row["session_id"])
    source_ids = list(manifest_row["source_ids"])
    _enforce_replay_source_rights(source_ids=source_ids, register=register)

    try:
        repo.enforce_run_rights(
            replay_run_id,
            session_id=owner_session_id,
            operations=("display", "derived_output"),
            register=register,
            check_derived=True,
        )
        parent_bundle = repo.get_run_bundle(replay_run_id, session_id=owner_session_id)
        frozen = repo.get_replay_inputs(replay_run_id, session_id=owner_session_id)
    except (RecordNotFoundError, SessionIsolationError) as exc:
        raise ReplayIntegrityError(
            status_code=404,
            code="REPLAY_NOT_FOUND",
            message="Replay source run bundle is no longer available.",
        ) from exc
    except MissingSourceLineageError as exc:
        raise ReplayIntegrityError(
            status_code=403,
            code="SOURCE_RIGHTS_DENIED",
            message="Source lineage missing for replay run.",
        ) from exc
    except SourceRightsError as exc:
        raise ReplayIntegrityError(
            status_code=403,
            code="SOURCE_RIGHTS_DENIED",
            message=f"Access denied by current source rights policy for '{exc.source_id}' ({exc.operation}={exc.state}).",
        ) from exc

    parent_run = parent_bundle["run"]
    parent_manifest = parent_bundle.get("manifest") or {}
    if parent_run.status != "completed" or frozen is None:
        raise ReplayIntegrityError(
            status_code=409,
            code="REPLAY_INTEGRITY_MISMATCH",
            message="Only completed runs with frozen inputs are eligible for genuine replay.",
        )

    # Verify policy, prompt, schema, and settings hashes.
    expected_prompt_version = str(manifest_row["prompt_version"])
    if expected_prompt_version != parent_run.prompt_version or expected_prompt_version not in {"v1", PROMPT_VERSION}:
        raise ReplayIntegrityError(
            status_code=409,
            code="REPLAY_INTEGRITY_MISMATCH",
            message="Replay prompt version does not match runtime version.",
        )
    if not manifest_row["model_id"] or manifest_row["model_id"] != parent_run.model_id:
        raise ReplayIntegrityError(
            status_code=409,
            code="REPLAY_INTEGRITY_MISMATCH",
            message="Replay model_id does not match parent run record.",
        )
    if not manifest_row["provider_id"]:
        raise ReplayIntegrityError(
            status_code=409,
            code="REPLAY_INTEGRITY_MISMATCH",
            message="Replay provider_id is missing.",
        )
    parent_usage = parent_bundle.get("usage") or {}
    if parent_usage.get("model_id") and parent_usage.get("model_id") != manifest_row["model_id"]:
        raise ReplayIntegrityError(
            status_code=409,
            code="REPLAY_INTEGRITY_MISMATCH",
            message="Replay usage model_id does not match manifest.",
        )
    if parent_usage.get("provider_id") == "replay":
        original_usage = parent_manifest.get("original_usage")
        if (
            parent_manifest.get("requested_mode") != "replay"
            or parent_manifest.get("actual_mode") != "replay"
            or parent_manifest.get("original_provider") != manifest_row["provider_id"]
            or not isinstance(original_usage, dict)
            or original_usage.get("provider_id") != manifest_row["provider_id"]
            or (original_usage.get("model_id") and original_usage.get("model_id") != manifest_row["model_id"])
            or (parent_manifest.get("original_model") and parent_manifest.get("original_model") != manifest_row["model_id"])
        ):
            raise ReplayIntegrityError(
                status_code=409,
                code="REPLAY_INTEGRITY_MISMATCH",
                message="Chained replay provenance/original_usage metadata does not match manifest.",
            )
    elif parent_usage.get("provider_id") and parent_usage.get("provider_id") != manifest_row["provider_id"]:
        raise ReplayIntegrityError(
            status_code=409,
            code="REPLAY_INTEGRITY_MISMATCH",
            message="Replay usage provider_id does not match manifest.",
        )
    if not _digest_match(policy.policy_hash, str(manifest_row["policy_hash"])):
        raise ReplayIntegrityError(
            status_code=409,
            code="REPLAY_INTEGRITY_MISMATCH",
            message="Replay policy hash mismatch.",
        )
    if not _digest_match(compute_committee_schema_hash(), str(manifest_row["schema_hash"])):
        raise ReplayIntegrityError(
            status_code=409,
            code="REPLAY_INTEGRITY_MISMATCH",
            message="Replay schema hash mismatch.",
        )
    if not _digest_match(compute_committee_prompt_hash(expected_prompt_version), str(manifest_row["prompt_hash"])):
        raise ReplayIntegrityError(
            status_code=409,
            code="REPLAY_INTEGRITY_MISMATCH",
            message="Replay prompt hash mismatch.",
        )
    expected_settings_hash = compute_settings_hash(
        settings,
        data_mode=str(manifest_row["data_mode"]),
        execution_mode=str(manifest_row["execution_mode"]),
    )
    if not _digest_match(expected_settings_hash, str(manifest_row["settings_hash"])):
        raise ReplayIntegrityError(
            status_code=409,
            code="REPLAY_INTEGRITY_MISMATCH",
            message="Replay settings hash mismatch.",
        )

    expected_input_hash = compute_run_input_hash(
        company_id=parent_run.company_ids[0],
        data_mode=parent_run.data_mode,
        replay_inputs=frozen,
        snapshot_hash=parent_run.snapshot_hash,
        feature_hash=parent_run.feature_hash,
        portfolio_input_hash=parent_run.portfolio_input_hash,
    )
    if not _digest_match(expected_input_hash, str(manifest_row["input_hash"])):
        raise ReplayIntegrityError(
            status_code=409,
            code="REPLAY_INTEGRITY_MISMATCH",
            message="Replay frozen input hash mismatch (inputs tampered or altered).",
        )

    pinned_payload = manifest_row["pinned_payload"]
    try:
        pinned_args = [AgentArgument.model_validate(a) for a in pinned_payload.get("arguments", [])]
        pinned_challenges = [Challenge.model_validate(c) for c in pinned_payload.get("challenges", [])]
        pinned_thesis = (
            JudgeThesis.model_validate(pinned_payload["thesis"])
            if pinned_payload.get("thesis") is not None
            else None
        )
        pinned_forecasts = [Forecast.model_validate(f) for f in pinned_payload.get("forecasts", [])]
        pinned_portfolio = (
            PortfolioSnapshot.model_validate(pinned_payload["portfolio"])
            if pinned_payload.get("portfolio") is not None
            else None
        )
    except ValidationError as exc:
        raise ReplayIntegrityError(
            status_code=409,
            code="REPLAY_INTEGRITY_MISMATCH",
            message="Stored replay outputs failed schema revalidation.",
        ) from exc

    db_output_hash = compute_run_output_hash(
        arguments=parent_bundle["arguments"],
        challenges=list(parent_manifest.get("challenges") or []),
        thesis=parent_bundle["thesis"],
        forecasts=parent_bundle["forecasts"],
        portfolio=parent_bundle["portfolio"],
    )
    pinned_output_hash = compute_run_output_hash(
        arguments=pinned_args,
        challenges=[c.model_dump(mode="json") for c in pinned_challenges],
        thesis=pinned_thesis,
        forecasts=pinned_forecasts,
        portfolio=pinned_portfolio,
    )
    recorded_output_hash = str(manifest_row["output_hash"])
    if not _digest_match(recorded_output_hash, db_output_hash) or not _digest_match(recorded_output_hash, pinned_output_hash):
        raise ReplayIntegrityError(
            status_code=409,
            code="REPLAY_INTEGRITY_MISMATCH",
            message="Replay output integrity verification failed.",
        )

    # Compliance revalidation on stored arguments and thesis using admitted run claims.
    admitted_claim_ids = {
        str(rc["claim_id"])
        for rc in parent_bundle.get("run_claims", [])
        if rc.get("claim_id") and rc.get("admission_status") == "admitted"
    }
    # Revalidate allowed claims from frozen bundle when available.
    frozen_claims: list[ClaimRecord] = []
    if parent_run.data_mode == "fixture" and isinstance(frozen.get("bundle"), dict):
        bundle_dict = frozen["bundle"]
        claims_container = bundle_dict.get("claim_records") or bundle_dict.get("claims") or []
        raw_claims = (
            claims_container.get("claims") or []
            if isinstance(claims_container, dict)
            else claims_container
            if isinstance(claims_container, list)
            else []
        )
        for raw_c in raw_claims:
            try:
                parsed_c = ClaimRecord.model_validate(raw_c)
                if parsed_c.claim_id in admitted_claim_ids and parsed_c.support_status == "verified":
                    frozen_claims.append(parsed_c)
            except ValidationError:
                continue
    if frozen_claims and parent_run.data_mode == "fixture":
        allowed_fc = {f.forecast_id for f in pinned_forecasts if f.status == "committed"}
        allowed_calc = {
            str(c.get("claim_id")) for c in (parent_bundle.get("run_claims") or []) if c.get("claim_id")
        } | {str(cid) for cid in (parent_manifest.get("allowed_calc_ids") or []) if cid}
        for arg in pinned_args:
            comp = compliance_validate_argument(
                arg,
                frozen_claims,
                allowed_calc_ids=allowed_calc,
                expected_entity_id=parent_run.company_ids[0],
            )
            if not comp.valid:
                raise ReplayIntegrityError(
                    status_code=409,
                    code="REPLAY_INTEGRITY_MISMATCH",
                    message="Replay stored analyst argument failed compliance revalidation.",
                )
        if pinned_thesis is not None:
            req_challenges = {c.challenge_id for c in pinned_challenges}
            comp_t = compliance_validate_thesis(
                pinned_thesis,
                frozen_claims,
                required_challenge_ids=req_challenges,
                allowed_forecast_ids=allowed_fc,
                expected_entity_id=parent_run.company_ids[0],
            )
            if not comp_t.valid:
                raise ReplayIntegrityError(
                    status_code=409,
                    code="REPLAY_INTEGRITY_MISMATCH",
                    message="Replay stored CRO thesis failed compliance revalidation.",
                )

    return {
        "manifest_row": manifest_row,
        "parent_bundle": parent_bundle,
        "frozen": frozen,
        "arguments": pinned_args,
        "challenges": [c.model_dump(mode="json") for c in pinned_challenges],
        "thesis": pinned_thesis,
        "forecasts": pinned_forecasts,
        "portfolio": pinned_portfolio,
    }


def build_claim_replay_manifest_record(
    *,
    verification_id: str,
    session_id: str,
    data_mode: str,
    execution_mode: str,
    source_ids: list[str],
    claim_text: str,
    company_id: str | None,
    as_of: str | None,
    source_url: str | None,
    model_id: str,
    provider_id: str,
    settings: Settings,
    policy: InstitutionalPolicy,
    executed_at: datetime,
    usage: dict[str, Any],
    response_payload: dict[str, Any],
    prompt_version: str = CLAIM_AI_PROMPT_VERSION,
    public_bundled_replay: bool = False,
) -> dict[str, Any]:
    """Build pinned replay manifest for a completed claim verification record."""
    return {
        "replay_id": verification_id,
        "record_kind": "claim_verification",
        "session_id": session_id,
        "public_bundled_replay": public_bundled_replay,
        "data_mode": data_mode,
        "execution_mode": execution_mode,
        "source_ids": sorted(set(source_ids)),
        "input_hash": compute_claim_input_hash(
            claim_text=claim_text,
            company_id=company_id,
            as_of=as_of,
            source_url=source_url,
            data_mode=data_mode,
        ),
        "schema_hash": compute_claim_schema_hash(),
        "prompt_version": prompt_version,
        "prompt_hash": compute_claim_prompt_hash(prompt_version),
        "model_id": model_id,
        "provider_id": provider_id,
        "settings_hash": compute_settings_hash(
            settings,
            data_mode=data_mode,
            execution_mode=execution_mode,
        ),
        "policy_hash": policy.policy_hash,
        "output_hash": compute_claim_output_hash(response_payload),
        "original_executed_at": executed_at.astimezone(timezone.utc).isoformat(),
        "original_usage": dict(usage),
        "pinned_payload": dict(response_payload),
    }


def verify_and_prepare_claim_replay(
    repo: ResearchRepository,
    *,
    replay_verification_id: str,
    session_id: str,
    claim_text: str,
    company_id: str | None,
    as_of: str | None,
    source_url: str | None,
    settings: Settings,
    register: SourceRightsRegister,
    policy: InstitutionalPolicy,
) -> dict[str, Any]:
    """Re-verify pinned claim manifest, inputs, output integrity, and source rights."""
    repo.purge_expired_or_revoked_evidence(register)
    manifest_row = repo.get_replay_manifest(
        replay_verification_id,
        record_kind="claim_verification",
        session_id=session_id,
    )
    if manifest_row is None:
        raise ReplayIntegrityError(
            status_code=404,
            code="REPLAY_NOT_FOUND",
            message="Replay claim verification record was not found or is not accessible in this session.",
        )

    owner_session_id = str(manifest_row["session_id"])
    _enforce_replay_source_rights(source_ids=list(manifest_row["source_ids"]), register=register)

    try:
        stored_cv = repo.get_claim_verification(replay_verification_id, session_id=owner_session_id)
    except (RecordNotFoundError, SessionIsolationError) as exc:
        raise ReplayIntegrityError(
            status_code=404,
            code="REPLAY_NOT_FOUND",
            message="Replay claim verification record is no longer available.",
        ) from exc

    if stored_cv["status"] != "completed" or stored_cv["verdict"] not in {"verified", "unverified", "contradicted", "suspicious"}:
        raise ReplayIntegrityError(
            status_code=409,
            code="REPLAY_INTEGRITY_MISMATCH",
            message="Only completed claim verifications can be replayed.",
        )

    if not _digest_match(policy.policy_hash, str(manifest_row["policy_hash"])):
        raise ReplayIntegrityError(status_code=409, code="REPLAY_INTEGRITY_MISMATCH", message="Replay policy hash mismatch.")
    if not _digest_match(compute_claim_schema_hash(), str(manifest_row["schema_hash"])):
        raise ReplayIntegrityError(status_code=409, code="REPLAY_INTEGRITY_MISMATCH", message="Replay claim schema hash mismatch.")
    if not _digest_match(
        compute_claim_prompt_hash(str(manifest_row["prompt_version"])),
        str(manifest_row["prompt_hash"]),
    ):
        raise ReplayIntegrityError(status_code=409, code="REPLAY_INTEGRITY_MISMATCH", message="Replay claim prompt hash mismatch.")

    expected_settings = compute_settings_hash(
        settings,
        data_mode=str(manifest_row["data_mode"]),
        execution_mode=str(manifest_row["execution_mode"]),
    )
    if not _digest_match(expected_settings, str(manifest_row["settings_hash"])):
        raise ReplayIntegrityError(status_code=409, code="REPLAY_INTEGRITY_MISMATCH", message="Replay claim settings hash mismatch.")

    expected_input = compute_claim_input_hash(
        claim_text=claim_text,
        company_id=company_id,
        as_of=as_of,
        source_url=source_url,
        data_mode=str(manifest_row["data_mode"]),
    )
    if not _digest_match(expected_input, str(manifest_row["input_hash"])):
        raise ReplayIntegrityError(
            status_code=409,
            code="REPLAY_INTEGRITY_MISMATCH",
            message="Replay claim input hash mismatch.",
        )

    pinned_response = manifest_row["pinned_payload"]
    db_output_hash = compute_claim_output_hash(stored_cv["response"])
    pinned_output_hash = compute_claim_output_hash(pinned_response)
    recorded_output_hash = str(manifest_row["output_hash"])
    if not _digest_match(recorded_output_hash, db_output_hash) or not _digest_match(recorded_output_hash, pinned_output_hash):
        raise ReplayIntegrityError(
            status_code=409,
            code="REPLAY_INTEGRITY_MISMATCH",
            message="Replay claim output integrity mismatch.",
        )

    return {
        "manifest_row": manifest_row,
        "stored_cv": stored_cv,
        "pinned_response": pinned_response,
    }
