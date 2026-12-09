"""Offline unit tests for scripts/probe_model.py (TASK 003).

These tests use fakes/mocks and never consume live Gemini API quota.
"""

from types import SimpleNamespace

import pytest
from google.genai import errors as genai_errors

from backend.app.config import Settings
from scripts.probe_model import (
    FictionalResearchProbe,
    ProbeError,
    classify_api_error,
    probe_structured_output,
    probe_text_generation,
    require_api_key,
    select_candidate_model,
    validate_structured_response,
)


def test_validate_structured_response_success() -> None:
    """Valid JSON matching FictionalResearchProbe passes strict Pydantic validation."""
    raw = (
        '{"company_name": "ACME Synthetic Widgets Ltd", '
        '"stance": "mixed", '
        '"cited_fact_ids": ["F-001", "F-002"], '
        '"summary": "Fictional revenue grew while supplier risk remains."}'
    )
    parsed = validate_structured_response(raw)
    assert isinstance(parsed, FictionalResearchProbe)
    assert parsed.stance == "mixed"
    assert parsed.cited_fact_ids == ["F-001", "F-002"]


def test_validate_structured_response_rejects_malformed_and_extra_fields() -> None:
    """Malformed JSON or unknown extra fields are rejected."""
    with pytest.raises(ProbeError) as exc_bad_json:
        validate_structured_response("{not valid json")
    assert exc_bad_json.value.category == "validation_failure"

    with pytest.raises(ProbeError) as exc_extra:
        validate_structured_response(
            '{"company_name": "ACME", "stance": "support", '
            '"cited_fact_ids": ["F-001"], "summary": "Ok", "extra_field": 123}'
        )
    assert exc_extra.value.category == "validation_failure"


def test_require_api_key_missing_credentials() -> None:
    """Empty GEMINI_API_KEY raises sanitized missing_credentials ProbeError."""
    settings = Settings(_env_file=None, gemini_api_key="")
    with pytest.raises(ProbeError) as exc_info:
        require_api_key(settings)
    assert exc_info.value.category == "missing_credentials"
    assert exc_info.value.status_code is None


@pytest.mark.parametrize(
    ("code", "status", "expected_category"),
    [
        (401, "UNAUTHENTICATED", "auth_or_entitlement"),
        (403, "PERMISSION_DENIED", "auth_or_entitlement"),
        (404, "NOT_FOUND", "model_unavailable"),
        (429, "RESOURCE_EXHAUSTED", "quota_exhausted"),
        (503, "UNAVAILABLE", "transient_server_error"),
    ],
)
def test_classify_api_error_categories(code: int, status: str, expected_category: str) -> None:
    """HTTP 401/403/404/429/503 APIErrors map to expected sanitized categories."""
    err = genai_errors.APIError(
        code=code,
        response_json={"error": {"code": code, "status": status, "message": "sanitized"}},
    )
    classified = classify_api_error(err)
    assert classified.category == expected_category
    assert classified.status_code == code


def test_select_candidate_model_priority() -> None:
    """Candidate selection prefers gemini-3.5-flash-lite over fallbacks."""
    selected = select_candidate_model(["gemini-2.5-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"])
    assert selected == "gemini-3.5-flash-lite"


def test_offline_fake_client_probes() -> None:
    """Offline fake client exercises probe_text_generation and probe_structured_output."""
    fake_usage = SimpleNamespace(prompt_token_count=10, candidates_token_count=5, total_token_count=15)
    fake_candidate = SimpleNamespace(finish_reason="STOP")

    class FakeModels:
        def generate_content(self, *, model, contents, config):  # noqa: ANN001, ANN201
            if getattr(config, "response_mime_type", None) == "application/json":
                return SimpleNamespace(
                    text='{"company_name":"ACME","stance":"support","cited_fact_ids":["F-001"],"summary":"Ok"}',
                    usage_metadata=fake_usage,
                    candidates=[fake_candidate],
                )
            return SimpleNamespace(text="OK", usage_metadata=fake_usage, candidates=[fake_candidate])

    fake_client = SimpleNamespace(models=FakeModels())
    text_res = probe_text_generation(fake_client, "gemini-3.5-flash-lite")
    struct_res = probe_structured_output(fake_client, "gemini-3.5-flash-lite")
    assert text_res["status"] == "ok"
    assert struct_res["validation_passed"] is True


def test_bounded_structured_probe_retries_503_and_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bounded structured probe retries 503 once then falls back within 3 total calls."""
    import scripts.probe_model as pm

    calls: list[str] = []
    fake_usage = SimpleNamespace(prompt_token_count=10, candidates_token_count=5, total_token_count=15)
    fake_candidate = SimpleNamespace(finish_reason="STOP")

    class FakeModels:
        def list(self):  # noqa: ANN201
            return [
                SimpleNamespace(name="models/gemini-3.5-flash-lite", supported_actions=["generateContent"]),
                SimpleNamespace(name="models/gemini-3.1-flash-lite", supported_actions=["generateContent"]),
            ]

        def generate_content(self, *, model, contents, config):  # noqa: ANN001, ANN201
            calls.append(model)
            if model == "gemini-3.5-flash-lite":
                raise genai_errors.APIError(
                    code=503,
                    response_json={"error": {"code": 503, "status": "UNAVAILABLE", "message": "busy"}},
                )
            return SimpleNamespace(
                text='{"company_name":"ACME","stance":"mixed","cited_fact_ids":["F-001"],"summary":"Fallback ok"}',
                usage_metadata=fake_usage,
                candidates=[fake_candidate],
            )

    monkeypatch.setattr(pm.genai, "Client", lambda **kwargs: SimpleNamespace(models=FakeModels()))
    settings = Settings(_env_file=None, gemini_api_key="dummy-key")
    res = pm.run_structured_probe_bounded(settings=settings, sleep_fn=lambda _: None)
    assert res["selected_model"] == "gemini-3.1-flash-lite"
    assert calls == ["gemini-3.5-flash-lite", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
    assert len(calls) == 3

