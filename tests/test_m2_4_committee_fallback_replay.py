"""M2-4 acceptance tests: Gemini/Groq adapters, 7+1 committee fallback, genuine replay, CRO veto, and claims integration.

Consumes ZERO live external provider calls (uses httpx.MockTransport and offline M1 captures).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import time
from typing import Any

from fastapi.testclient import TestClient
import httpx
import pytest
from pydantic import Field

from backend.app.agents.adapter import (
    DEFAULT_GROQ_MODEL,
    GeminiModelAdapter,
    GroqModelAdapter,
    MockModelAdapter,
    ModelAdapterError,
    ModelCallResult,
    TokenBudgetTracker,
)
from backend.app.agents.prompts import PROMPT_VERSION
from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.orchestration.budget import ApplicationBudgetGate
from backend.app.orchestration.committee import (
    CommitteeLimits,
    CommitteeRequest,
    run_research_committee,
)
from backend.app.orchestration.replay import ClaimLiveSynthesis
from backend.app.records.db import connect, transaction
from backend.app.schemas.agents import AgentArgument, Challenge, JudgeThesis
from backend.app.schemas.common import StrictModel
from backend.app.schemas.evidence import ClaimRecord
from backend.app.sources.registry import SourceRightsRegister, get_default_register, get_v2_public_register

_REPO_ROOT = Path(__file__).resolve().parent.parent
_FIXTURES_DIR = _REPO_ROOT / "fixtures"
_MIGRATIONS_DIR = _REPO_ROOT / "backend" / "migrations"


class _SampleOut(StrictModel):
    label: str = Field(min_length=1)
    score: int = Field(ge=0)


def _poll_terminal(client: TestClient, run_id: str, timeout_s: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        res = client.get(f"/api/v1/runs/{run_id}")
        assert res.status_code == 200
        body = res.json()
        if body["status"] in ("completed", "partial", "failed"):
            return body
        time.sleep(0.05)
    raise AssertionError(f"Run {run_id} did not reach terminal state within {timeout_s}s")


def _sample_claims() -> list[ClaimRecord]:
    return [
        ClaimRecord(
            claim_id="CLM-001",
            entity_id="FICT_IND_01",
            claim_type="filing_fact",
            proposition="Synthetic revenue grew 12% YoY in FY26Q2.",
            value="12",
            unit="PERCENT",
            period="FY26Q2",
            basis="consolidated",
            support_status="verified",
        ),
        ClaimRecord(
            claim_id="CLM-002",
            entity_id="FICT_IND_01",
            claim_type="narrative_fact",
            proposition="Deduplicated coverage notes supplier concentration.",
            support_status="verified",
        ),
        ClaimRecord(
            claim_id="CLM-003",
            entity_id="FICT_IND_01",
            claim_type="calculation",
            proposition="20-session outperformance probability is 0.60 across 14 blocks.",
            value="0.60",
            unit="RATIO",
            period="2026-12-10",
            basis="split_adjusted_price_vs_benchmark",
            support_status="verified",
            formula_version="laplace_v1",
            operand_ids=["CLM-001"],
        ),
    ]


def _committee_request(*, limits: CommitteeLimits | None = None) -> CommitteeRequest:
    return CommitteeRequest(
        run_id="run_m24_test",
        company_id="FICT_IND_01",
        as_of=date(2026, 12, 10),
        snapshot_id="snap_m24_01",
        allowed_claims=_sample_claims(),
        allowed_calc_ids=["FCST-001"],
        allowed_forecast_ids=["FCST-001"],
        missing_categories=[],
        allowed_numeric_values=[Decimal("12"), Decimal("0.60"), 14, 20],
        prompt_version=PROMPT_VERSION,
        limits=limits or CommitteeLimits(),
    )


def _grounded_payload(schema_cls: type[Any], ctx: dict[str, Any] | None, *, provider_tag: str = "MOCK", cro_abstain: bool = False) -> Any:
    info = ctx or {}
    role_input = info.get("role_input")
    role = getattr(role_input, "role", "fundamental")
    if schema_cls is AgentArgument:
        if role == "fundamental":
            return AgentArgument(
                argument_id="arg-fundamental-1",
                role="fundamental",
                phase="initial",
                stance="support",
                supporting_claim_ids=["CLM-001"],
                opposing_claim_ids=[],
                calculation_ids=[],
                inference=f"[{provider_tag}:fundamental] Synthetic revenue grew 12% YoY in FY26Q2.",
                uncertainty=["Guidance beyond FY26Q2 withheld."],
                invalidation_conditions=["Consolidated restatement."],
                status="valid",
            )
        if role == "market":
            return AgentArgument(
                argument_id="arg-market-1",
                role="market",
                phase="initial",
                stance="mixed",
                supporting_claim_ids=["CLM-001"],
                opposing_claim_ids=["CLM-002"],
                calculation_ids=[],
                inference=f"[{provider_tag}:market] Supplier concentration flagged in deduplicated narrative.",
                uncertainty=["Single narrative cluster."],
                invalidation_conditions=["Supplier diversification."],
                status="valid",
            )
        return AgentArgument(
            argument_id="arg-quant-1",
            role="quantitative",
            phase="initial",
            stance="support",
            supporting_claim_ids=["CLM-003"],
            opposing_claim_ids=[],
            calculation_ids=["FCST-001"],
            inference=f"[{provider_tag}:quant] Laplace edge is 0.60 over 14 blocks.",
            uncertainty=["Finite sample estimation variance."],
            invalidation_conditions=["Series break."],
            status="valid",
        )
    if schema_cls is Challenge:
        target = info["target_argument"]
        claims = list(target.supporting_claim_ids) + list(target.opposing_claim_ids)
        return Challenge(
            challenge_id=f"chg-{role}-1",
            challenger_role=role,
            target_argument_id=target.argument_id,
            challenged_claim_ids=claims[:1] or ["CLM-001"],
            objection=f"[{provider_tag}:{role}] Challenges completeness of {target.argument_id}.",
            supporting_claim_ids=[c.claim_id for c in role_input.allowed_claims if c.claim_id not in claims][:1],
            response_to_objection_or_revision=f"[{provider_tag}:{role}] Notes residual concentration risk.",
            unresolved_issue="Concentration materiality open.",
        )
    if schema_cls is JudgeThesis:
        challenges = info.get("challenges") or []
        return JudgeThesis(
            run_id=role_input.run_id,
            conflict_resolutions=["Resolved revenue vs supplier concentration debate."],
            addressed_challenge_ids=[c.challenge_id for c in challenges],
            remaining_disagreement=["Residual concentration uncertainty."],
            thesis_inference=f"[{provider_tag}:cro] Grounded thesis citing 12% growth and 0.60 edge.",
            accepted_claim_ids=["CLM-001", "CLM-002", "CLM-003"],
            selected_forecast_id=None if cro_abstain else "FCST-001",
            abstain_reason="CRO abstained on risk." if cro_abstain else None,
            status="abstained" if cro_abstain else "valid",
        )
    raise AssertionError(f"Unexpected schema: {schema_cls}")


class _CallableLiveAdapter:
    """Offline test double emulating live Gemini/Groq adapters with max_retries=0."""

    model_mode = "live"
    max_retries = 0

    def __init__(self, *, provider_id: str, model_id: str, fn: Any, budget: TokenBudgetTracker | None = None) -> None:
        self.provider_id = provider_id
        self.model_id = model_id
        self.fn = fn
        self.budget = budget or TokenBudgetTracker()

    def generate_structured(
        self,
        prompt: str,
        schema_cls: type[Any],
        *,
        system_instruction: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> ModelCallResult[Any]:
        self.budget.check_available()
        return self.fn(self, prompt, schema_cls, system_instruction, context)


def test_groq_adapter_protocol_schema_and_error_classification() -> None:
    """GroqModelAdapter enforces max_retries=0, strict json_schema, HTTPS URL, and sanitized errors."""
    captured_requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        captured_requests.append({"url": str(request.url), "payload": payload})
        return httpx.Response(
            200,
            json={
                "model": DEFAULT_GROQ_MODEL,
                "choices": [
                    {
                        "message": {"content": '{"label": "synthetic-ok", "score": 7}'},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 35, "total_tokens": 155},
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    settings = Settings(_env_file=None, groq_api_key="gsk-test-placeholder", groq_model=DEFAULT_GROQ_MODEL)
    adapter = GroqModelAdapter(settings=settings, client=client)
    assert adapter.max_retries == 0
    assert adapter.provider_id == "groq"

    result = adapter.generate_structured("Test prompt", _SampleOut, system_instruction="Be strict")
    assert result.parsed == _SampleOut(label="synthetic-ok", score=7)
    assert result.provider_id == "groq"
    assert result.model_requested == DEFAULT_GROQ_MODEL
    assert result.model_id == DEFAULT_GROQ_MODEL
    assert result.input_tokens == 120
    assert result.output_tokens == 35
    assert result.total_tokens == 155

    sent = captured_requests[0]["payload"]
    assert sent["model"] == DEFAULT_GROQ_MODEL
    assert sent["stream"] is False
    assert sent["include_reasoning"] is False
    assert sent["reasoning_effort"] == "low"
    assert sent["response_format"]["type"] == "json_schema"
    assert sent["response_format"]["json_schema"]["strict"] is True
    assert sent["response_format"]["json_schema"]["schema"]["additionalProperties"] is False

    # Missing credentials fails closed cleanly
    unconfigured = GroqModelAdapter(settings=Settings(_env_file=None, groq_api_key=""))
    with pytest.raises(ModelAdapterError) as missing_exc:
        unconfigured.generate_structured("Prompt", _SampleOut)
    assert missing_exc.value.category == "missing_credentials"
    assert missing_exc.value.retryable is False

    # Non-HTTPS base_url fails closed
    with pytest.raises(ValueError, match="HTTPS"):
        GroqModelAdapter(settings=settings, base_url="http://api.groq.com/openai/v1")

    # 401/403/404/429/503 error mapping with zero internal retries
    for code, expected_cat, expected_retry in (
        (401, "auth_or_entitlement", False),
        (403, "auth_or_entitlement", False),
        (404, "model_unavailable", False),
        (429, "quota_exhausted", False),
        (503, "transient_server_error", True),
    ):
        err_calls = {"n": 0}

        def err_handler(req: httpx.Request, status_code: int = code) -> httpx.Response:
            del req
            err_calls["n"] += 1
            return httpx.Response(status_code, json={"error": {"message": f"err {status_code}"}})

        err_adapter = GroqModelAdapter(
            settings=settings,
            client=httpx.Client(transport=httpx.MockTransport(err_handler)),
        )
        with pytest.raises(ModelAdapterError) as exc_info:
            err_adapter.generate_structured("Prompt", _SampleOut)
        assert exc_info.value.category == expected_cat
        assert exc_info.value.retryable is expected_retry
        assert err_calls["n"] == 1


def test_committee_groq_fallback_shared_budgets_and_rights_denial() -> None:
    """7+1 committee switches once to Groq when allowed, blocks 2nd failure, shares 20k/7k caps, and honors rights."""
    gemini_calls = {"n": 0}
    groq_calls = {"n": 0}

    def gemini_fn(adp: Any, prompt: str, schema_cls: type[Any], sys_inst: str | None, ctx: dict[str, Any] | None):
        del prompt, sys_inst
        gemini_calls["n"] += 1
        if gemini_calls["n"] == 4:
            raise ModelAdapterError(category="quota_exhausted", status_code=429, message="Gemini 429 RPM", retryable=False)
        parsed = _grounded_payload(schema_cls, ctx, provider_tag="GEMINI")
        adp.budget.record(200, 80, 280)
        return ModelCallResult(
            parsed=parsed,
            model_id=adp.model_id,
            model_mode="live",
            latency_ms=12.0,
            attempts=1,
            input_tokens=200,
            output_tokens=80,
            total_tokens=280,
            provider_id="gemini",
            model_requested=adp.model_id,
        )

    def groq_fn(adp: Any, prompt: str, schema_cls: type[Any], sys_inst: str | None, ctx: dict[str, Any] | None):
        del prompt, sys_inst
        groq_calls["n"] += 1
        parsed = _grounded_payload(schema_cls, ctx, provider_tag="GROQ")
        adp.budget.record(220, 90, 310)
        return ModelCallResult(
            parsed=parsed,
            model_id=adp.model_id,
            model_mode="live",
            latency_ms=18.0,
            attempts=1,
            input_tokens=220,
            output_tokens=90,
            total_tokens=310,
            provider_id="groq",
            model_requested=adp.model_id,
        )

    primary = _CallableLiveAdapter(provider_id="gemini", model_id="gemini-3.5-flash-lite", fn=gemini_fn)
    fallback = _CallableLiveAdapter(provider_id="groq", model_id=DEFAULT_GROQ_MODEL, fn=groq_fn)
    result = run_research_committee(
        _committee_request(),
        primary,
        fallback_adapter=fallback,
        allow_provider_fallback=True,
        fallback_transfer_check=lambda: None,
    )
    assert result.outcome == "complete"
    assert result.normal_calls_completed == 7
    assert result.retries_used == 1
    assert result.total_calls_dispatched == 8
    assert gemini_calls["n"] == 7
    assert groq_calls["n"] == 1
    assert result.mixed_provider_execution is True
    fb_recs = [r for r in result.call_records if r.fallback_used]
    assert len(fb_recs) == 1
    assert fb_recs[0].provider_id == "groq"
    assert fb_recs[0].succeeded is True

    # Shared budget exhaustion prevents Groq fallback from exceeding 20k/7k cap
    tight_limits = CommitteeLimits(max_input_tokens=500, max_output_tokens=7000)
    tight_budget = TokenBudgetTracker(max_input_tokens=500, max_output_tokens=7000)
    p_tight = _CallableLiveAdapter(provider_id="gemini", model_id="gemini-3.5-flash-lite", fn=gemini_fn, budget=tight_budget)
    f_tight = _CallableLiveAdapter(provider_id="groq", model_id=DEFAULT_GROQ_MODEL, fn=groq_fn)
    groq_before = groq_calls["n"]
    res_budget = run_research_committee(
        _committee_request(limits=tight_limits),
        p_tight,
        fallback_adapter=f_tight,
        allow_provider_fallback=True,
    )
    assert res_budget.outcome == "partial"
    assert groq_calls["n"] == groq_before
    assert any(e.category == "budget_exceeded" for e in res_budget.errors)

    # Destination rights denial blocks fallback BEFORE calling Groq
    gemini_calls["n"] = 0
    groq_before2 = groq_calls["n"]

    def _deny_groq() -> None:
        raise PermissionError("groq_standard destination transfer revoked")

    res_denied = run_research_committee(
        _committee_request(),
        _CallableLiveAdapter(provider_id="gemini", model_id="gemini-3.5-flash-lite", fn=gemini_fn),
        fallback_adapter=_CallableLiveAdapter(provider_id="groq", model_id=DEFAULT_GROQ_MODEL, fn=groq_fn),
        allow_provider_fallback=True,
        fallback_transfer_check=_deny_groq,
    )
    assert res_denied.outcome == "partial"
    assert groq_calls["n"] == groq_before2
    assert any(e.category == "source_rights_denied" for e in res_denied.errors)


def test_api_live_fallback_provenance_no_silent_mock_and_replay_verification(tmp_path: Path) -> None:
    """End-to-end API checks: live Groq fallback provenance, failed live (actual_mode=null), replay & tamper 409/404/403."""
    def _build_fixture_live_app(db_name: str, *, primary_fn: Any, groq_handler: Any = None, register: SourceRightsRegister | None = None):
        settings = Settings(
            _env_file=None,
            data_mode="fixture",
            model_mode="live",
            gemini_api_key="test-gemini-placeholder",
            gemini_model="gemini-3.5-flash-lite",
            groq_api_key="test-groq-placeholder",
            groq_model=DEFAULT_GROQ_MODEL,
            database_path=str(tmp_path / db_name),
            demo_passcode="m24-secret-passcode",
            v2_session_secret="v2-m24-super-secret-0123456789abcdef",
        )
        p_adapter = _CallableLiveAdapter(provider_id="gemini", model_id="gemini-3.5-flash-lite", fn=primary_fn)
        f_adapter = (
            GroqModelAdapter(
                settings=settings,
                client=httpx.Client(transport=httpx.MockTransport(groq_handler)),
            )
            if groq_handler is not None
            else None
        )
        return create_app(
            settings=settings,
            db_path=tmp_path / db_name,
            fixtures_dir=_FIXTURES_DIR,
            migrations_dir=_MIGRATIONS_DIR,
            adapter_override=p_adapter,
            fallback_adapter_override=f_adapter,
            register=register,
        )

    # 1) Live run with Gemini transient 503 on call 4 -> Groq HTTP mock fallback succeeds -> provenance + replay!
    call_counter = {"g": 0, "groq": 0}

    def flaky_gemini_run(adp: Any, prompt: str, schema_cls: type[Any], sys_inst: str | None, ctx: dict[str, Any] | None):
        del prompt, sys_inst
        call_counter["g"] += 1
        if call_counter["g"] == 4:
            raise ModelAdapterError(category="transient_server_error", status_code=503, message="Gemini 503", retryable=True)
        # Build schema-valid output grounded in ctx role_input
        ri = (ctx or {}).get("role_input")
        claims = [c.claim_id for c in ri.allowed_claims] if ri is not None else ["CLM-001"]
        calcs = list(ri.allowed_calc_ids) if ri is not None else []
        fcs = list(ri.allowed_forecast_ids) if ri is not None else []
        if schema_cls is AgentArgument:
            parsed = AgentArgument(
                argument_id=f"arg-{ri.role}",
                role=ri.role,
                phase="initial",
                stance="support",
                supporting_claim_ids=claims[:1],
                opposing_claim_ids=[],
                calculation_ids=calcs[:1] if ri.role == "quantitative" else [],
                inference=f"[GEMINI:{ri.role}] Grounded fixture analysis referencing admitted claims.",
                uncertainty=["Fixture uncertainty"],
                invalidation_conditions=["Fixture restatement"],
                status="valid",
            )
        elif schema_cls is Challenge:
            tgt = ctx["target_argument"]
            ch_claims = list(tgt.supporting_claim_ids) or claims[:1]
            parsed = Challenge(
                challenge_id=f"chg-{ri.role}",
                challenger_role=ri.role,
                target_argument_id=tgt.argument_id,
                challenged_claim_ids=ch_claims[:1],
                objection=f"[GEMINI:{ri.role}] Challenges {tgt.argument_id}.",
                supporting_claim_ids=claims[:1],
                response_to_objection_or_revision=f"[GEMINI:{ri.role}] Addressed.",
                unresolved_issue="Open fixture concentration.",
            )
        else:
            parsed = JudgeThesis(
                run_id=ri.run_id,
                conflict_resolutions=["Resolved"],
                addressed_challenge_ids=[c.challenge_id for c in (ctx.get("challenges") or [])],
                remaining_disagreement=["Minor residual."],
                thesis_inference="[GEMINI:cro] Grounded synthetic adjudication.",
                accepted_claim_ids=claims[:1],
                selected_forecast_id=fcs[0] if fcs else None,
                abstain_reason=None if fcs else "No forecast.",
                status="valid" if fcs else "abstained",
            )
        adp.budget.record(250, 90, 340)
        return ModelCallResult(
            parsed=parsed,
            model_id=adp.model_id,
            model_mode="live",
            latency_ms=10.0,
            attempts=1,
            input_tokens=250,
            output_tokens=90,
            total_tokens=340,
            provider_id="gemini",
            model_requested=adp.model_id,
        )

    def groq_challenge_handler(request: httpx.Request) -> httpx.Response:
        call_counter["groq"] += 1
        body = json.loads(request.content.decode("utf-8"))
        user_msg = body["messages"][-1]["content"]
        # Parse challenger_role and target_argument_id cleanly from prompt text.
        tgt_marker = "Target Argument to Challenge:\n"
        tgt_start = user_msg.index(tgt_marker) + len(tgt_marker)
        tgt_end = user_msg.index("\n\nOUTPUT REQUIREMENTS:", tgt_start)
        target_obj = json.loads(user_msg[tgt_start:tgt_end])
        claims_marker = "Allowed Claims:\n"
        c_start = user_msg.index(claims_marker) + len(claims_marker)
        c_end = user_msg.index("\n\nTarget Argument to Challenge:", c_start)
        claims_list = json.loads(user_msg[c_start:c_end])
        allowed_c = [c["claim_id"] for c in claims_list] or ["CLM-001"]
        req_prefix = "Set challenger_role='"
        r_start = user_msg.index(req_prefix) + len(req_prefix)
        ch_role = user_msg[r_start : user_msg.index("'", r_start)]
        tgt_id = target_obj["argument_id"]
        tgt_claims = list(target_obj.get("supporting_claim_ids") or []) or allowed_c[:1]
        resp_obj = {
            "challenge_id": f"chg-groq-{ch_role}",
            "challenger_role": ch_role,
            "target_argument_id": tgt_id,
            "challenged_claim_ids": tgt_claims[:1],
            "objection": f"[GROQ:{ch_role}] Fallback challenge for {tgt_id}.",
            "supporting_claim_ids": allowed_c[:1],
            "response_to_objection_or_revision": "[GROQ] Bounded fallback review.",
            "unresolved_issue": "Concentration risk remains open.",
        }
        return httpx.Response(
            200,
            json={
                "model": DEFAULT_GROQ_MODEL,
                "choices": [{"message": {"content": json.dumps(resp_obj)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 300, "completion_tokens": 110, "total_tokens": 410},
            },
        )

    app1 = _build_fixture_live_app("live_fb.db", primary_fn=flaky_gemini_run, groq_handler=groq_challenge_handler)
    with TestClient(app1) as client_a:
        rd = client_a.get("/api/v1/readiness").json()
        assert rd["capabilities"]["ai"] is True
        assert rd["real_data_ai_transfer_enabled"] is False
        assert rd["fallback_provider_configured"] is True

        assert client_a.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"}).status_code == 201
        r_live = client_a.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-live-fb-1"},
            json={
                "company_ids": ["FICT_IND_01"],
                "data_mode": "fixture",
                "requested_execution_mode": "live",
                "allow_provider_fallback": True,
            },
        )
        assert r_live.status_code == 202
        live_run_id = r_live.json()["run_id"]
        done = _poll_terminal(client_a, live_run_id)
        assert done["status"] == "completed"
        assert done["requested_mode"] == "live"
        assert done["actual_mode"] == "live"
        assert done["provenance"]["mixed_provider_execution"] is True
        assert len(done["provenance"]["calls"]) == 8
        assert any(c["provider_id"] == "groq" and c["fallback_used"] is True and c["status"] == "succeeded" for c in done["provenance"]["calls"])
        assert call_counter["groq"] == 1

        # Genuine replay consumes 0 external tokens and isolates sessions
        g_before, groq_before = call_counter["g"], call_counter["groq"]
        r_rep = client_a.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-replay-ok-1"},
            json={
                "company_ids": ["FICT_IND_01"],
                "data_mode": "fixture",
                "requested_execution_mode": "replay",
                "replay_run_id": live_run_id,
            },
        )
        assert r_rep.status_code == 202
        rep_id = r_rep.json()["run_id"]
        rep_done = client_a.get(f"/api/v1/runs/{rep_id}").json()
        assert rep_done["status"] == "completed"
        assert rep_done["requested_mode"] == "replay"
        assert rep_done["actual_mode"] == "replay"
        assert rep_done["original_provider"] == "gemini"
        assert rep_done["original_model"] == "gemini-3.5-flash-lite"
        assert rep_done["original_usage"]["input_tokens"] > 0
        assert rep_done["current_usage"]["input_tokens"] == 0
        assert rep_done["current_usage"]["output_tokens"] == 0
        assert rep_done["current_usage"]["calls_dispatched"] == 0
        assert rep_done["provenance"]["calls"] == []
        assert call_counter["g"] == g_before
        assert call_counter["groq"] == groq_before

        # Cross-session replay isolation -> 404 REPLAY_NOT_FOUND
        client_b = TestClient(app1)
        assert client_b.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"}).status_code == 201
        r_cross = client_b.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-cross-rep"},
            json={
                "company_ids": ["FICT_IND_01"],
                "data_mode": "fixture",
                "requested_execution_mode": "replay",
                "replay_run_id": live_run_id,
            },
        )
        assert r_cross.status_code == 404
        assert r_cross.json()["detail"]["code"] == "REPLAY_NOT_FOUND"

        # Tampering replay_manifests output_hash -> 409 REPLAY_INTEGRITY_MISMATCH
        with connect(tmp_path / "live_fb.db") as conn, transaction(conn):
            conn.execute(
                "UPDATE replay_manifests SET output_hash = ? WHERE replay_id = ?;",
                ("f" * 64, live_run_id),
            )
        r_tamper = client_a.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-tamper-rep"},
            json={
                "company_ids": ["FICT_IND_01"],
                "data_mode": "fixture",
                "requested_execution_mode": "replay",
                "replay_run_id": live_run_id,
            },
        )
        assert r_tamper.status_code == 409
        assert r_tamper.json()["detail"]["code"] == "REPLAY_INTEGRITY_MISMATCH"

        # Revoking rights -> 403 SOURCE_RIGHTS_DENIED (and capabilities.ai reflects model_transfer)
        base_reg = get_v2_public_register()
        revoked_entry = base_reg.get("fictional_fixture").model_copy(
            update={
                "permissions": base_reg.get("fictional_fixture").permissions.model_copy(
                    update={"display": "denied", "model_transfer": "denied"}
                )
            }
        )
        app1.state.register = SourceRightsRegister(
            entries=[e if e.source_id != "fictional_fixture" else revoked_entry for e in base_reg.list_sources()],
        )
        assert client_a.get("/api/v1/readiness").json()["capabilities"]["ai"] is False
        r_revoked = client_a.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-revoked-rep"},
            json={
                "company_ids": ["FICT_IND_01"],
                "data_mode": "fixture",
                "requested_execution_mode": "replay",
                "replay_run_id": live_run_id,
            },
        )
        assert r_revoked.status_code == 403
        assert r_revoked.json()["detail"]["code"] == "SOURCE_RIGHTS_DENIED"

    # 2) Live run failure never substitutes mock -> actual_mode is None, status=failed
    def always_fail_live(adp: Any, prompt: str, schema_cls: type[Any], sys_inst: str | None, ctx: dict[str, Any] | None):
        del adp, prompt, schema_cls, sys_inst, ctx
        raise ModelAdapterError(category="auth_or_entitlement", status_code=401, message="Invalid Gemini key", retryable=False)

    app2 = _build_fixture_live_app("live_fail.db", primary_fn=always_fail_live)
    with TestClient(app2) as client_fail:
        assert client_fail.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"}).status_code == 201
        r_fail = client_fail.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-live-fail"},
            json={"company_ids": ["FICT_IND_01"], "data_mode": "fixture", "requested_execution_mode": "live"},
        )
        assert r_fail.status_code == 202
        fail_body = _poll_terminal(client_fail, r_fail.json()["run_id"])
        assert fail_body["status"] == "failed"
        assert fail_body["requested_mode"] == "live"
        assert fail_body["actual_mode"] is None
        assert fail_body["thesis"] is None


def test_claims_live_and_replay_on_permitted_synthetic_vs_real_denial(tmp_path: Path) -> None:
    """POST /api/v1/claims/verify live works on permitted synthetic fixtures, denies real data, and supports verified replay."""
    calls = {"g": 0, "groq": 0}

    def claim_gemini_fn(adp: Any, prompt: str, schema_cls: type[Any], sys_inst: str | None, ctx: dict[str, Any] | None):
        del prompt, sys_inst, ctx
        calls["g"] += 1
        assert schema_cls is ClaimLiveSynthesis
        if calls["g"] == 1:
            raise ModelAdapterError(category="transient_server_error", status_code=503, message="Temporary 503", retryable=True)
        adp.budget.record(150, 50, 200)
        return ModelCallResult(
            parsed=ClaimLiveSynthesis(
                summary_rationale="Synthetic revenue matches admitted FICT_IND_01 filing claim.",
                cited_claim_ids=[],
                additional_limitations=[],
            ),
            model_id=adp.model_id,
            model_mode="live",
            latency_ms=11.0,
            attempts=1,
            input_tokens=150,
            output_tokens=50,
            total_tokens=200,
            provider_id="gemini",
            model_requested=adp.model_id,
        )

    def groq_claim_handler(request: httpx.Request) -> httpx.Response:
        del request
        calls["groq"] += 1
        body = {
            "summary_rationale": "Groq fallback confirmed FICT_IND_01 grounded verification.",
            "cited_claim_ids": [],
            "additional_limitations": ["Synthesized with Groq fallback on synthetic fixture."],
        }
        return httpx.Response(
            200,
            json={
                "model": DEFAULT_GROQ_MODEL,
                "choices": [{"message": {"content": json.dumps(body)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 160, "completion_tokens": 45, "total_tokens": 205},
            },
        )

    settings = Settings(
        _env_file=None,
        data_mode="fixture",
        model_mode="live",
        gemini_api_key="test-gemini-placeholder",
        gemini_model="gemini-3.5-flash-lite",
        groq_api_key="test-groq-placeholder",
        groq_model=DEFAULT_GROQ_MODEL,
        database_path=str(tmp_path / "claims_live.db"),
        demo_passcode="m24-secret-passcode",
        v2_session_secret="v2-m24-super-secret-0123456789abcdef",
    )
    app = create_app(
        settings=settings,
        db_path=tmp_path / "claims_live.db",
        fixtures_dir=_FIXTURES_DIR,
        migrations_dir=_MIGRATIONS_DIR,
        adapter_override=_CallableLiveAdapter(provider_id="gemini", model_id="gemini-3.5-flash-lite", fn=claim_gemini_fn),
        fallback_adapter_override=GroqModelAdapter(
            settings=settings,
            client=httpx.Client(transport=httpx.MockTransport(groq_claim_handler)),
        ),
    )

    with TestClient(app) as client:
        assert client.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"}).status_code == 201

        # Real bank data MUST be blocked before any provider call (including HDFCBANK pre-cutoff & company_id=None text)
        for bad_idx, bad_body in enumerate(
            (
                {
                    "claim_text": "ICICI Bank FY2026 net profit was 542,077,028,000 INR",
                    "company_id": "ICICIBANK",
                    "execution_mode": "live",
                },
                {
                    "claim_text": "HDFC Bank FY2026 net profit was 704,793.4 million INR",
                    "company_id": "HDFCBANK",
                    "as_of": "2026-07-25",
                    "execution_mode": "live",
                },
                {
                    "claim_text": "ICICI Bank FY2026 shareholders equity was 3,630,604 million INR",
                    "execution_mode": "live",
                },
                {
                    "claim_text": "TCS FY2026 net profit was 50000 crore",
                    "execution_mode": "live",
                },
                {
                    "claim_text": "Arbitrary unregistered company revenue grew 15 percent",
                    "execution_mode": "live",
                },
            )
        ):
            r_real_bank = client.post(
                "/api/v1/claims/verify",
                headers={"Idempotency-Key": f"idem-clm-real-deny-{bad_idx}"},
                json=bad_body,
            )
            assert r_real_bank.status_code == 403
            assert r_real_bank.json()["detail"]["code"] == "SOURCE_RIGHTS_DENIED"
        assert calls["g"] == 0 and calls["groq"] == 0

        # Permitted synthetic claim in live mode falls back once to Groq -> 202 + replay works!
        claim_body = {
            "claim_text": "Vanguard Synthetic Engineering consolidated revenue in FY26Q2",
            "company_id": "FICT_IND_01",
            "execution_mode": "live",
            "allow_provider_fallback": True,
        }
        r_live = client.post(
            "/api/v1/claims/verify",
            headers={"Idempotency-Key": "idem-clm-live-1"},
            json=claim_body,
        )
        assert r_live.status_code == 202
        live_json = r_live.json()
        vid = live_json["verification_id"]
        assert live_json["requested_mode"] == "live"
        assert live_json["actual_mode"] == "live"
        assert live_json["provenance"]["mixed_provider_execution"] is True
        assert live_json["provenance"]["calls"][-1]["provider_id"] == "groq"
        assert calls["g"] == 1 and calls["groq"] == 1

        # Replay of live claim consumes 0 external tokens
        g_before, groq_before = calls["g"], calls["groq"]
        r_rep = client.post(
            "/api/v1/claims/verify",
            headers={"Idempotency-Key": "idem-clm-rep-1"},
            json={
                "claim_text": claim_body["claim_text"],
                "company_id": "FICT_IND_01",
                "execution_mode": "replay",
                "replay_verification_id": vid,
            },
        )
        assert r_rep.status_code == 200
        rep_json = r_rep.json()
        assert rep_json["requested_mode"] == "replay"
        assert rep_json["actual_mode"] == "replay"
        assert rep_json["original_provider"] == "groq"
        assert rep_json["current_usage"]["input_tokens"] == 0
        assert rep_json["usage"]["input_tokens"] == 0
        assert calls["g"] == g_before and calls["groq"] == groq_before

        # Chained replay of a replayed verification_id also works cleanly with 0 tokens
        r_rep2 = client.post(
            "/api/v1/claims/verify",
            headers={"Idempotency-Key": "idem-clm-rep-2"},
            json={
                "claim_text": claim_body["claim_text"],
                "company_id": "FICT_IND_01",
                "execution_mode": "replay",
                "replay_verification_id": rep_json["verification_id"],
            },
        )
        assert r_rep2.status_code == 200
        assert r_rep2.json()["actual_mode"] == "replay"
        assert calls["g"] == g_before and calls["groq"] == groq_before

        # Pre-cutoff synthetic claim can also be verified in offline mode and replayed (non-empty source lineage)
        r_pre_synth = client.post(
            "/api/v1/claims/verify",
            headers={"Idempotency-Key": "idem-clm-pre-synth"},
            json={
                "claim_text": "Vanguard Synthetic Engineering consolidated revenue",
                "company_id": "FICT_IND_01",
                "as_of": "2020-01-01",
                "execution_mode": "offline",
            },
        )
        assert r_pre_synth.status_code == 200
        pre_vid = r_pre_synth.json()["verification_id"]
        assert client.post(
            "/api/v1/claims/verify",
            headers={"Idempotency-Key": "idem-clm-pre-synth-rep"},
            json={
                "claim_text": "Vanguard Synthetic Engineering consolidated revenue",
                "company_id": "FICT_IND_01",
                "as_of": "2020-01-01",
                "execution_mode": "replay",
                "replay_verification_id": pre_vid,
            },
        ).status_code == 200

        # Tampering claim input against replay manifest -> 409 REPLAY_INTEGRITY_MISMATCH
        r_mismatch = client.post(
            "/api/v1/claims/verify",
            headers={"Idempotency-Key": "idem-clm-rep-bad"},
            json={
                "claim_text": "Altered claim text",
                "company_id": "FICT_IND_01",
                "execution_mode": "replay",
                "replay_verification_id": vid,
            },
        )
        assert r_mismatch.status_code == 409
        assert r_mismatch.json()["detail"]["code"] == "REPLAY_INTEGRITY_MISMATCH"


def test_deterministic_cro_risk_veto_and_m1_capture_hashes(tmp_path: Path) -> None:
    """Verify CRO abstention/partial risk veto yields zero exposure and M1-C1..C3 captures match invariants."""
    m1_c1_path = _REPO_ROOT / ".internal" / "M1-C1-probe-evidence.json"
    m1_c2_path = _REPO_ROOT / ".internal" / "M1-C2-replay-verification.json"
    if m1_c1_path.is_file() and m1_c2_path.is_file():
        m1_c1 = json.loads(m1_c1_path.read_text(encoding="utf-8"))
        m1_c2 = json.loads(m1_c2_path.read_text(encoding="utf-8"))
        assert m1_c2["status"] == "OFFLINE_CHECKS_PASSED"
        assert m1_c2["network_requests"] == 0
        assert all(check["matched"] is True for check in m1_c2["hash_checks"])
        assert len(m1_c1["hashes"]["input_sha256"]) == 64 if "hashes" in m1_c1 else len(m1_c1.get("source_evidence_sha256", m1_c2["source_evidence_sha256"])) == 64

    def abstaining_gemini(adp: Any, prompt: str, schema_cls: type[Any], sys_inst: str | None, ctx: dict[str, Any] | None):
        del prompt, sys_inst
        ri = (ctx or {}).get("role_input")
        claims = [c.claim_id for c in ri.allowed_claims] if ri is not None else ["CLM-001"]
        calcs = list(ri.allowed_calc_ids) if ri is not None else []
        if schema_cls is AgentArgument:
            parsed = AgentArgument(
                argument_id=f"arg-{ri.role}",
                role=ri.role,
                phase="initial",
                stance="support",
                supporting_claim_ids=claims[:1],
                opposing_claim_ids=[],
                calculation_ids=calcs[:1] if ri.role == "quantitative" else [],
                inference=f"[GEMINI:{ri.role}] Grounded fixture analysis.",
                uncertainty=["Uncertainty"],
                invalidation_conditions=["Restatement"],
                status="valid",
            )
        elif schema_cls is Challenge:
            tgt = ctx["target_argument"]
            ch_claims = list(tgt.supporting_claim_ids) or claims[:1]
            parsed = Challenge(
                challenge_id=f"chg-{ri.role}",
                challenger_role=ri.role,
                target_argument_id=tgt.argument_id,
                challenged_claim_ids=ch_claims[:1],
                objection=f"[GEMINI:{ri.role}] Challenges {tgt.argument_id}.",
                supporting_claim_ids=claims[:1],
                response_to_objection_or_revision=f"[GEMINI:{ri.role}] Reviewed.",
                unresolved_issue="Unresolved concentration.",
            )
        else:
            parsed = JudgeThesis(
                run_id=ri.run_id,
                conflict_resolutions=["Unresolved risk warrants abstention."],
                addressed_challenge_ids=[c.challenge_id for c in (ctx.get("challenges") or [])],
                remaining_disagreement=["High uncertainty."],
                thesis_inference="[GEMINI:cro] Deterministically vetoed via CRO abstention.",
                accepted_claim_ids=claims[:1],
                selected_forecast_id=None,
                abstain_reason="Deterministic CRO risk veto abstention.",
                status="abstained",
            )
        adp.budget.record(200, 70, 270)
        return ModelCallResult(
            parsed=parsed,
            model_id=adp.model_id,
            model_mode="live",
            latency_ms=9.0,
            attempts=1,
            input_tokens=200,
            output_tokens=70,
            total_tokens=270,
            provider_id="gemini",
            model_requested=adp.model_id,
        )

    settings = Settings(
        _env_file=None,
        data_mode="fixture",
        model_mode="live",
        gemini_api_key="test-gemini-placeholder",
        gemini_model="gemini-3.5-flash-lite",
        database_path=str(tmp_path / "veto.db"),
        demo_passcode="m24-secret-passcode",
        v2_session_secret="v2-m24-super-secret-0123456789abcdef",
    )
    app = create_app(
        settings=settings,
        db_path=tmp_path / "veto.db",
        fixtures_dir=_FIXTURES_DIR,
        migrations_dir=_MIGRATIONS_DIR,
        adapter_override=_CallableLiveAdapter(provider_id="gemini", model_id="gemini-3.5-flash-lite", fn=abstaining_gemini),
    )
    with TestClient(app) as client:
        assert client.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"}).status_code == 201
        r = client.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-cro-veto-1"},
            json={"company_ids": ["FICT_IND_01"], "data_mode": "fixture", "requested_execution_mode": "live"},
        )
        assert r.status_code == 202
        done = _poll_terminal(client, r.json()["run_id"])
        assert done["status"] == "completed"
        assert done["thesis"]["status"] == "abstained"
        assert done["portfolio"]["positions"] == []
        assert done["portfolio"]["cash_paise"] == done["portfolio"]["nav_paise"]


def _extract_prompt_json(text: str, start_marker: str, end_marker: str) -> Any:
    start = text.index(start_marker) + len(start_marker)
    end = text.index(end_marker, start)
    return json.loads(text[start:end])


def _extract_prompt_line(text: str, prefix: str) -> str:
    start = text.index(prefix) + len(prefix)
    end = text.index("\n", start)
    return text[start:end].strip()


def _offline_committee_reply_from_prompt(prompt: str, *, provider_tag: str) -> dict[str, Any]:
    if prompt.startswith("TASK: First-round independent analysis ("):
        role = prompt.split("TASK: First-round independent analysis (", 1)[1].split(").", 1)[0]
        claims = _extract_prompt_json(prompt, "Allowed Claims:\n", "\n\nOUTPUT REQUIREMENTS:")
        calc_ids = json.loads(_extract_prompt_line(prompt, "Allowed Calculation IDs: "))
        claim_ids = [c["claim_id"] for c in claims]
        return {
            "argument_id": f"arg-{provider_tag.lower()}-{role}",
            "role": role,
            "phase": "initial",
            "stance": "support" if role != "market" else "mixed",
            "supporting_claim_ids": claim_ids[:1],
            "opposing_claim_ids": claim_ids[1:2] if role == "market" and len(claim_ids) > 1 else [],
            "calculation_ids": calc_ids[:1] if role == "quantitative" else [],
            "inference": f"[{provider_tag}:{role}] Grounded FICT_IND_01 synthetic analysis.",
            "uncertainty": ["Synthetic fixture sample window limited."],
            "invalidation_conditions": ["Synthetic filing restatement."],
            "status": "valid",
        }
    if prompt.startswith("TASK: Ring cross-examination challenge ("):
        claims = _extract_prompt_json(prompt, "Allowed Claims:\n", "\n\nTarget Argument to Challenge:")
        target = _extract_prompt_json(prompt, "Target Argument to Challenge:\n", "\n\nOUTPUT REQUIREMENTS:")
        req_prefix = "Set challenger_role='"
        r_start = prompt.index(req_prefix) + len(req_prefix)
        ch_role = prompt[r_start : prompt.index("'", r_start)]
        claim_ids = [c["claim_id"] for c in claims]
        tgt_claims = list(target.get("supporting_claim_ids") or []) or claim_ids[:1]
        return {
            "challenge_id": f"chg-{provider_tag.lower()}-{ch_role}",
            "challenger_role": ch_role,
            "target_argument_id": target["argument_id"],
            "challenged_claim_ids": tgt_claims[:1],
            "objection": f"[{provider_tag}:{ch_role}] Challenges completeness of {target['argument_id']}.",
            "supporting_claim_ids": claim_ids[:1],
            "response_to_objection_or_revision": f"[{provider_tag}:{ch_role}] Bounded cross-examination position.",
            "unresolved_issue": "Residual synthetic concentration risk remains open.",
        }
    if prompt.startswith("TASK: Chief Research Officer adjudication."):
        run_id = _extract_prompt_line(prompt, "Run ID: ")
        allowed_claim_ids = json.loads(_extract_prompt_line(prompt, "Allowed Claim IDs: "))
        fc_marker = "Allowed Forecast IDs (ONLY these IDs are valid for selected_forecast_id): "
        allowed_fc_ids = json.loads(_extract_prompt_line(prompt, fc_marker))
        challenges = _extract_prompt_json(prompt, "Validated Ring Challenges:\n", "\n\nOUTPUT REQUIREMENTS:")
        return {
            "run_id": run_id,
            "conflict_resolutions": ["Resolved analyst debate on FICT_IND_01."],
            "addressed_challenge_ids": [c["challenge_id"] for c in challenges],
            "remaining_disagreement": ["Residual synthetic sample variance."],
            "thesis_inference": f"[{provider_tag}:cro] Grounded synthetic adjudication on FICT_IND_01.",
            "accepted_claim_ids": allowed_claim_ids[:2] or allowed_claim_ids,
            "selected_forecast_id": allowed_fc_ids[0] if allowed_fc_ids else None,
            "abstain_reason": None if allowed_fc_ids else "No committed forecast ID available.",
            "status": "valid" if allowed_fc_ids else "abstained",
        }
    raise AssertionError(f"Unexpected committee prompt: {prompt[:80]}")


def test_chained_replay_of_replay_and_tamper_on_replay1_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Zero-network 7+1 committee capture + run -> replay_1 -> replay_2 -> replay_3 + tamper-on-replay1 409."""
    import socket
    from google import genai
    from google.genai import types

    counts = {"gemini": 0, "groq": 0}

    def gemini_http_handler(request: httpx.Request) -> httpx.Response:
        counts["gemini"] += 1
        if counts["gemini"] == 4:
            return httpx.Response(
                503,
                json={"error": {"code": 503, "message": "Simulated Gemini 503", "status": "UNAVAILABLE"}},
            )
        body = json.loads(request.content.decode("utf-8"))
        prompt_text = body["contents"][0]["parts"][0]["text"]
        reply = _offline_committee_reply_from_prompt(prompt_text, provider_tag="GEMINI")
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"parts": [{"text": json.dumps(reply)}], "role": "model"},
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 240,
                    "candidatesTokenCount": 85,
                    "totalTokenCount": 325,
                },
                "modelVersion": "gemini-3.5-flash-lite",
            },
        )

    def groq_http_handler(request: httpx.Request) -> httpx.Response:
        counts["groq"] += 1
        body = json.loads(request.content.decode("utf-8"))
        prompt_text = body["messages"][-1]["content"]
        reply = _offline_committee_reply_from_prompt(prompt_text, provider_tag="GROQ")
        return httpx.Response(
            200,
            json={
                "model": DEFAULT_GROQ_MODEL,
                "choices": [{"message": {"content": json.dumps(reply)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 260, "completion_tokens": 95, "total_tokens": 355},
            },
        )

    db_path = tmp_path / "chained_replay.db"
    settings = Settings(
        _env_file=None,
        data_mode="fixture",
        model_mode="live",
        gemini_api_key="test-gemini-placeholder",
        gemini_model="gemini-3.5-flash-lite",
        groq_api_key="test-groq-placeholder",
        groq_model=DEFAULT_GROQ_MODEL,
        database_path=str(db_path),
        demo_passcode="m3-secret-passcode",
        v2_session_secret="v2-m3-super-secret-0123456789abcdef",
    )
    gemini_client = genai.Client(
        api_key="test-gemini-placeholder",
        http_options=types.HttpOptions(
            retry_options=types.HttpRetryOptions(attempts=1),
            httpx_client=httpx.Client(transport=httpx.MockTransport(gemini_http_handler)),
        ),
    )
    app = create_app(
        settings=settings,
        db_path=db_path,
        fixtures_dir=_FIXTURES_DIR,
        migrations_dir=_MIGRATIONS_DIR,
        adapter_override=GeminiModelAdapter(settings=settings, client=gemini_client),
        fallback_adapter_override=GroqModelAdapter(
            settings=settings,
            client=httpx.Client(transport=httpx.MockTransport(groq_http_handler)),
        ),
    )

    with TestClient(app) as client_a:
        assert client_a.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"}).status_code == 201
        r_live = client_a.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-m3-live-capture"},
            json={
                "company_ids": ["FICT_IND_01"],
                "data_mode": "fixture",
                "requested_execution_mode": "live",
                "allow_provider_fallback": True,
            },
        )
        assert r_live.status_code == 202
        live_run_id = r_live.json()["run_id"]
        live_body = _poll_terminal(client_a, live_run_id)
        assert live_body["status"] == "completed"
        assert live_body["provenance"]["mixed_provider_execution"] is True
        assert len(live_body["provenance"]["calls"]) == 8
        assert counts == {"gemini": 7, "groq": 1}

        with connect(db_path) as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM replay_manifests WHERE replay_id = ? AND record_kind = 'run';",
                (live_run_id,),
            ).fetchone()[0] == 1
            assert conn.execute(
                "SELECT COUNT(*) FROM replay_inputs WHERE run_id = ?;",
                (live_run_id,),
            ).fetchone()[0] == 1

        # Block all runtime socket & httpx transport paths during chained replays.
        blocked_attempts: list[str] = []

        def _forbid_network(label: str):
            def _raiser(*args: Any, **kwargs: Any) -> Any:
                del args, kwargs
                blocked_attempts.append(label)
                raise AssertionError(f"Unexpected network attempt during replay: {label}")

            return _raiser

        monkeypatch.setattr(socket, "create_connection", _forbid_network("socket.create_connection"))
        monkeypatch.setattr(httpx.Client, "send", _forbid_network("httpx.Client.send"))
        monkeypatch.setattr(httpx.AsyncClient, "send", _forbid_network("httpx.AsyncClient.send"))
        monkeypatch.setattr(httpx.Client, "stream", _forbid_network("httpx.Client.stream"))

        chain_ids = [live_run_id]
        chain_bodies = [live_body]
        for step in (1, 2, 3):
            r_rep = client_a.post(
                "/api/v1/runs",
                headers={"Idempotency-Key": f"idem-m3-chain-{step}"},
                json={
                    "company_ids": ["FICT_IND_01"],
                    "data_mode": "fixture",
                    "requested_execution_mode": "replay",
                    "replay_run_id": chain_ids[-1],
                },
            )
            assert r_rep.status_code == 202, r_rep.text
            rep_id = r_rep.json()["run_id"]
            rep_body = client_a.get(f"/api/v1/runs/{rep_id}").json()
            assert rep_body["status"] == "completed"
            assert rep_body["requested_mode"] == "replay"
            assert rep_body["actual_mode"] == "replay"
            assert rep_body["original_provider"] == "gemini"
            assert rep_body["original_model"] == "gemini-3.5-flash-lite"
            assert rep_body["original_executed_at"]
            assert rep_body["original_usage"] == live_body["usage"]
            assert rep_body["provenance"] == {"mixed_provider_execution": False, "calls": []}
            assert rep_body["current_usage"]["input_tokens"] == 0
            assert rep_body["current_usage"]["output_tokens"] == 0
            assert rep_body["current_usage"]["total_tokens"] == 0
            assert rep_body["current_usage"]["calls_dispatched"] == 0
            assert rep_body["manifest"]["allowed_calc_ids"] == live_body["manifest"]["allowed_calc_ids"]
            assert rep_body["thesis"]["thesis_inference"] == live_body["thesis"]["thesis_inference"]
            assert [a["inference"] for a in rep_body["arguments"]] == [a["inference"] for a in live_body["arguments"]]
            assert [f["p"] for f in rep_body["forecasts"]] == [f["p"] for f in live_body["forecasts"]]
            chain_ids.append(rep_id)
            chain_bodies.append(rep_body)

        assert counts == {"gemini": 7, "groq": 1}
        assert blocked_attempts == []

        replay_1_id = chain_ids[1]

        # Cross-session isolation on replay_1 -> 404 REPLAY_NOT_FOUND
        with TestClient(app) as client_b:
            assert client_b.post("/api/v1/sessions", json={"guest": True, "mode": "fixture"}).status_code == 201
            r_cross = client_b.post(
                "/api/v1/runs",
                headers={"Idempotency-Key": "idem-m3-cross-rep1"},
                json={
                    "company_ids": ["FICT_IND_01"],
                    "data_mode": "fixture",
                    "requested_execution_mode": "replay",
                    "replay_run_id": replay_1_id,
                },
            )
            assert r_cross.status_code == 404
            assert r_cross.json()["detail"]["code"] == "REPLAY_NOT_FOUND"

        # Tampering replay_1 manifest original_provider in runs.manifest_json -> 409 REPLAY_INTEGRITY_MISMATCH
        with connect(db_path) as conn:
            orig_manifest_json = conn.execute(
                "SELECT manifest_json FROM runs WHERE run_id = ?;",
                (replay_1_id,),
            ).fetchone()["manifest_json"]
            tampered_manifest = json.loads(orig_manifest_json)
            tampered_manifest["original_provider"] = "tampered_provider"
            with transaction(conn):
                conn.execute(
                    "UPDATE runs SET manifest_json = ? WHERE run_id = ?;",
                    (json.dumps(tampered_manifest), replay_1_id),
                )

        r_tamper_meta = client_a.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-m3-tamper-rep1-meta"},
            json={
                "company_ids": ["FICT_IND_01"],
                "data_mode": "fixture",
                "requested_execution_mode": "replay",
                "replay_run_id": replay_1_id,
            },
        )
        assert r_tamper_meta.status_code == 409
        assert r_tamper_meta.json()["detail"]["code"] == "REPLAY_INTEGRITY_MISMATCH"

        # Restore runs.manifest_json, then tamper replay_1 replay_manifests.output_hash -> 409 REPLAY_INTEGRITY_MISMATCH
        with connect(db_path) as conn, transaction(conn):
            conn.execute(
                "UPDATE runs SET manifest_json = ? WHERE run_id = ?;",
                (orig_manifest_json, replay_1_id),
            )
            conn.execute(
                "UPDATE replay_manifests SET output_hash = ? WHERE replay_id = ?;",
                ("e" * 64, replay_1_id),
            )

        r_tamper_hash = client_a.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-m3-tamper-rep1-hash"},
            json={
                "company_ids": ["FICT_IND_01"],
                "data_mode": "fixture",
                "requested_execution_mode": "replay",
                "replay_run_id": replay_1_id,
            },
        )
        assert r_tamper_hash.status_code == 409
        assert r_tamper_hash.json()["detail"]["code"] == "REPLAY_INTEGRITY_MISMATCH"
