"""Offline unit tests for backend/app/agents/adapter.py (TASK 009).

Consumes ZERO live Gemini API quota.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from google.genai import errors as genai_errors
from pydantic import Field

from backend.app.agents.adapter import (
    DEFAULT_GEMINI_MODEL,
    GeminiModelAdapter,
    MockModelAdapter,
    ModelAdapterError,
    TokenBudgetTracker,
    classify_api_error,
)
from backend.app.config import Settings
from backend.app.schemas.common import StrictModel


class _SampleOutput(StrictModel):
    label: str = Field(min_length=1)
    count: int = Field(ge=0)


def _fake_response(
    text: str,
    *,
    prompt_tokens: int = 100,
    cand_tokens: int = 40,
    thoughts_tokens: int = 10,
    finish_reason: str = "STOP",
) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        usage_metadata=SimpleNamespace(
            prompt_token_count=prompt_tokens,
            candidates_token_count=cand_tokens,
            thoughts_token_count=thoughts_tokens,
            total_token_count=prompt_tokens + cand_tokens + thoughts_tokens,
        ),
        candidates=[SimpleNamespace(finish_reason=finish_reason)],
    )


def test_T_NFR06_01_gemini_config_omits_deprecated_sampling_params() -> None:
    """GeminiModelAdapter uses gemini-3.5-flash-lite and omits temperature/top_p/top_k."""
    captured: dict[str, object] = {}

    class FakeModels:
        def generate_content(self, *, model, contents, config):  # noqa: ANN001, ANN201
            captured["model"] = model
            captured["contents"] = contents
            captured["config"] = config
            return _fake_response('{"label": "ok", "count": 2}')

    fake_client = SimpleNamespace(models=FakeModels())
    settings = Settings(_env_file=None, gemini_api_key="dummy-not-used", gemini_model="")
    adapter = GeminiModelAdapter(settings=settings, client=fake_client)

    result = adapter.generate_structured("Analyze synthetic input", _SampleOutput)
    assert result.model_id == DEFAULT_GEMINI_MODEL
    assert result.model_mode == "live"
    assert result.parsed == _SampleOutput(label="ok", count=2)
    assert result.input_tokens == 100
    assert result.output_tokens == 50  # 40 candidates + 10 thoughts
    assert result.total_tokens == 150
    assert result.attempts == 1

    cfg = captured["config"]
    assert captured["model"] == "gemini-3.5-flash-lite"
    assert getattr(cfg, "response_mime_type", None) == "application/json"
    assert getattr(cfg, "response_json_schema", None) == _SampleOutput.model_json_schema()
    assert getattr(cfg, "temperature", None) is None
    assert getattr(cfg, "top_p", None) is None
    assert getattr(cfg, "top_k", None) is None


def test_T_NFR06_02_client_construction_sets_http_retry_attempts_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real client construction configures HttpRetryOptions(attempts=1) and 20s timeout."""
    captured_client_kwargs: dict[str, object] = {}

    class FakeClient:
        def __init__(self, **kwargs):  # noqa: ANN003
            captured_client_kwargs.update(kwargs)
            self.models = SimpleNamespace(
                generate_content=lambda **_: _fake_response('{"label": "ok", "count": 1}')
            )

    monkeypatch.setattr("backend.app.agents.adapter.genai.Client", FakeClient)
    settings = Settings(_env_file=None, gemini_api_key="test-placeholder-key")
    adapter = GeminiModelAdapter(settings=settings)
    result = adapter.generate_structured("Prompt", _SampleOutput)

    assert result.parsed.label == "ok"
    http_opts = captured_client_kwargs["http_options"]
    assert http_opts.retry_options.attempts == 1
    assert 19_000 <= http_opts.timeout <= 20_000


def test_T_NFR06_03_missing_credentials_fails_closed() -> None:
    """Empty GEMINI_API_KEY raises sanitized missing_credentials without retries."""
    settings = Settings(_env_file=None, gemini_api_key="")
    adapter = GeminiModelAdapter(settings=settings)
    with pytest.raises(ModelAdapterError) as exc_info:
        adapter.generate_structured("Prompt", _SampleOutput)
    assert exc_info.value.category == "missing_credentials"
    assert exc_info.value.retryable is False


@pytest.mark.parametrize(
    ("code", "status", "expected_category", "expected_retryable"),
    [
        (401, "UNAUTHENTICATED", "auth_or_entitlement", False),
        (403, "PERMISSION_DENIED", "auth_or_entitlement", False),
        (404, "NOT_FOUND", "model_unavailable", False),
        (429, "RESOURCE_EXHAUSTED", "quota_exhausted", False),
        (503, "UNAVAILABLE", "transient_server_error", True),
    ],
)
def test_T_NFR06_04_error_classification_and_retry_policy(
    code: int,
    status: str,
    expected_category: str,
    expected_retryable: bool,
) -> None:
    """401/403/404/429 do not retry; 5xx retries at most once."""
    err = genai_errors.APIError(
        code=code,
        response_json={"error": {"code": code, "status": status, "message": "sanitized"}},
    )
    classified = classify_api_error(err)
    assert classified.category == expected_category
    assert classified.status_code == code
    assert classified.retryable is expected_retryable

    calls = 0

    class FailingModels:
        def generate_content(self, **kwargs):  # noqa: ANN003, ANN201
            nonlocal calls
            calls += 1
            raise err

    adapter = GeminiModelAdapter(
        settings=Settings(_env_file=None, gemini_api_key="dummy"),
        client=SimpleNamespace(models=FailingModels()),
        max_retries=1,
    )
    with pytest.raises(ModelAdapterError) as exc_info:
        adapter.generate_structured("Prompt", _SampleOutput)
    assert exc_info.value.category == expected_category
    expected_calls = 2 if expected_retryable else 1
    assert calls == expected_calls


def test_T_NFR06_05_bounded_retry_recovers_on_transient_or_schema_error() -> None:
    """A single transient 5xx or schema error retries once and succeeds on attempt 2."""
    attempts = 0

    class FlakySchemaModels:
        def generate_content(self, **kwargs):  # noqa: ANN003, ANN201
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return _fake_response('{"label": "bad", "extra": 999}')
            return _fake_response('{"label": "recovered", "count": 3}')

    adapter = GeminiModelAdapter(
        settings=Settings(_env_file=None, gemini_api_key="dummy"),
        client=SimpleNamespace(models=FlakySchemaModels()),
        max_retries=1,
    )
    result = adapter.generate_structured("Prompt", _SampleOutput)
    assert result.attempts == 2
    assert result.parsed == _SampleOutput(label="recovered", count=3)

    default_adapter = GeminiModelAdapter(settings=Settings(_env_file=None, gemini_api_key="dummy"))
    assert default_adapter.max_retries == 0


def test_T_NFR06_06_per_call_deadline_stops_retry() -> None:
    """Exceeding 20s per-call deadline aborts further retries with timeout."""
    times = iter([0.0, 0.5, 25.0])

    class Always503Models:
        def generate_content(self, **kwargs):  # noqa: ANN003, ANN201
            raise genai_errors.APIError(
                code=503,
                response_json={"error": {"code": 503, "status": "UNAVAILABLE", "message": "busy"}},
            )

    adapter = GeminiModelAdapter(
        settings=Settings(_env_file=None, gemini_api_key="dummy"),
        client=SimpleNamespace(models=Always503Models()),
        per_call_deadline_s=20.0,
        max_retries=1,
        clock=lambda: next(times),
    )
    with pytest.raises(ModelAdapterError) as exc_info:
        adapter.generate_structured("Prompt", _SampleOutput)
    assert exc_info.value.category == "timeout"


def test_T_NFR06_07_token_budget_enforcement() -> None:
    """TokenBudgetTracker blocks calls once input or output cap is exceeded."""
    budget = TokenBudgetTracker(max_input_tokens=300, max_output_tokens=150)
    mock_adapter = MockModelAdapter(
        budget=budget,
        simulated_input_tokens=200,
        simulated_output_tokens=100,
        response_factory=lambda cls, prompt, ctx: _SampleOutput(label="ok", count=1),
    )
    first = mock_adapter.generate_structured("p1", _SampleOutput)
    assert first.model_mode == "mock"
    assert budget.call_count == 1

    with pytest.raises(ModelAdapterError) as exc_info:
        mock_adapter.generate_structured("p2", _SampleOutput)
    assert exc_info.value.category == "budget_exceeded"
