"""Reusable Gemini 3.5 Flash-Lite runtime adapter and explicit mock adapter (TASK 009).

Enforces:
- Server-only credential loading via backend.app.config.get_settings()
- Structured JSON output via response_json_schema
- Omission of deprecated temperature/top_p/top_k for Gemini 3.5 Flash-Lite
- HttpRetryOptions(attempts=1) with bounded app-level retry (max 1 retry on
  transient 5xx/network/schema errors within 20s per-call deadline; no retry on
  401/403/404/429 or missing credentials)
- Token budget tracking and sanitized error classification
- Explicit MockModelAdapter (model_mode="mock") that never silently substitutes
  for live AI
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import time
from typing import Any, Callable, Generic, Literal, Protocol, TypeVar
from urllib.parse import urlparse

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
import httpx
from pydantic import BaseModel, ValidationError

from backend.app.config import Settings, get_settings
from backend.app.schemas.risk import ModelMode

T = TypeVar("T", bound=BaseModel)

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-20b"
DEFAULT_GROQ_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_PER_CALL_DEADLINE_S = 20.0
DEFAULT_MAX_INPUT_TOKENS = 20_000
DEFAULT_MAX_OUTPUT_TOKENS = 7_000
DEFAULT_MAX_OUTPUT_TOKENS_PER_CALL = 1_500

ErrorCategory = Literal[
    "missing_credentials",
    "auth_or_entitlement",
    "model_unavailable",
    "quota_exhausted",
    "transient_server_error",
    "validation_failure",
    "timeout",
    "budget_exceeded",
    "source_rights_denied",
    "api_error",
    "unexpected_error",
]

NON_RETRYABLE_CATEGORIES: frozenset[ErrorCategory] = frozenset(
    {
        "missing_credentials",
        "auth_or_entitlement",
        "model_unavailable",
        "quota_exhausted",
        "budget_exceeded",
        "source_rights_denied",
    }
)

RETRYABLE_CATEGORIES: frozenset[ErrorCategory] = frozenset(
    {
        "transient_server_error",
        "validation_failure",
        "timeout",
    }
)


class ModelAdapterError(RuntimeError):
    """Sanitized model adapter error with classified failure category."""

    def __init__(
        self,
        category: ErrorCategory,
        message: str,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.category: ErrorCategory = category
        self.status_code: int | None = status_code
        self.message: str = message
        self.retryable: bool = retryable

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "status_code": self.status_code,
            "message": self.message,
            "retryable": self.retryable,
        }


@dataclass
class TokenBudgetTracker:
    """Tracks cumulative token usage against P0/P1 per-company caps."""

    max_input_tokens: int = DEFAULT_MAX_INPUT_TOKENS
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    call_count: int = 0

    def check_available(self) -> None:
        """Raise ModelAdapterError if token budget is already exhausted."""
        if self.input_tokens >= self.max_input_tokens:
            raise ModelAdapterError(
                category="budget_exceeded",
                message=(
                    f"Input token budget exhausted "
                    f"({self.input_tokens}/{self.max_input_tokens})."
                ),
                retryable=False,
            )
        if self.output_tokens >= self.max_output_tokens:
            raise ModelAdapterError(
                category="budget_exceeded",
                message=(
                    f"Output token budget exhausted "
                    f"({self.output_tokens}/{self.max_output_tokens})."
                ),
                retryable=False,
            )

    def record(self, input_tokens: int, output_tokens: int, total_tokens: int) -> None:
        """Record token usage from a single model call and enforce caps."""
        self.input_tokens += max(0, input_tokens)
        self.output_tokens += max(0, output_tokens)
        self.total_tokens += max(0, total_tokens)
        self.call_count += 1
        if self.input_tokens > self.max_input_tokens:
            raise ModelAdapterError(
                category="budget_exceeded",
                message=(
                    f"Input token budget exceeded "
                    f"({self.input_tokens}/{self.max_input_tokens})."
                ),
                retryable=False,
            )
        if self.output_tokens > self.max_output_tokens:
            raise ModelAdapterError(
                category="budget_exceeded",
                message=(
                    f"Output token budget exceeded "
                    f"({self.output_tokens}/{self.max_output_tokens})."
                ),
                retryable=False,
            )

    def snapshot(self) -> dict[str, int]:
        """Return a serializable usage summary."""
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "call_count": self.call_count,
            "max_input_tokens": self.max_input_tokens,
            "max_output_tokens": self.max_output_tokens,
        }


@dataclass(frozen=True)
class ModelCallResult(Generic[T]):
    """Validated structured output and execution metadata from a model call."""

    parsed: T
    model_id: str
    model_mode: ModelMode
    latency_ms: float
    attempts: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    finish_reason: str | None = None
    provider_id: str = "unknown"
    model_requested: str | None = None


class ModelAdapter(Protocol):
    """Protocol shared by GeminiModelAdapter, GroqModelAdapter, and MockModelAdapter."""

    model_mode: ModelMode
    model_id: str
    budget: TokenBudgetTracker

    def generate_structured(
        self,
        prompt: str,
        schema_cls: type[T],
        *,
        system_instruction: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> ModelCallResult[T]:
        """Generate and strictly validate a structured Pydantic output."""
        ...


def classify_api_error(exc: Exception) -> ModelAdapterError:
    """Map SDK/network/timeout exceptions into sanitized ModelAdapterError."""
    if isinstance(exc, ModelAdapterError):
        return exc

    if isinstance(exc, TimeoutError):
        return ModelAdapterError(
            category="timeout",
            status_code=None,
            message="Model call exceeded per-call deadline.",
            retryable=True,
        )

    status_code: int | None = getattr(exc, "code", None)
    if status_code is None:
        status_code = getattr(exc, "status_code", None)
    status_str = str(getattr(exc, "status", "") or "").upper()
    raw_msg = str(exc)

    if (
        status_code in (401, 403)
        or "PERMISSION_DENIED" in status_str
        or "UNAUTHENTICATED" in status_str
    ):
        return ModelAdapterError(
            category="auth_or_entitlement",
            status_code=status_code,
            message="Authentication or entitlement rejected by Gemini API.",
            retryable=False,
        )
    if status_code == 404 or "NOT_FOUND" in status_str:
        return ModelAdapterError(
            category="model_unavailable",
            status_code=status_code,
            message="Requested Gemini model is unavailable.",
            retryable=False,
        )
    if status_code == 429 or "RESOURCE_EXHAUSTED" in status_str:
        return ModelAdapterError(
            category="quota_exhausted",
            status_code=status_code,
            message="Gemini API quota or rate limit exceeded (429).",
            retryable=False,
        )
    if status_code is not None and 500 <= status_code < 600:
        return ModelAdapterError(
            category="transient_server_error",
            status_code=status_code,
            message=f"Gemini API server error ({status_code}).",
            retryable=True,
        )
    if "timed out" in raw_msg.lower() or "timeout" in raw_msg.lower():
        return ModelAdapterError(
            category="timeout",
            status_code=status_code,
            message="Gemini API request timed out.",
            retryable=True,
        )
    if isinstance(exc, genai_errors.APIError):
        detail = str(getattr(exc, "message", "") or "").strip()[:160]
        return ModelAdapterError(
            category="api_error",
            status_code=status_code,
            message=f"Gemini API error ({status_code or status_str or 'unknown'}): {detail}",
            retryable=False,
        )
    return ModelAdapterError(
        category="unexpected_error",
        status_code=status_code,
        message=f"{type(exc).__name__}: {raw_msg[:160]}",
        retryable=False,
    )


def _extract_usage(response: Any) -> tuple[int, int, int]:
    """Extract (input_tokens, billable_output_tokens, total_tokens) safely."""
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return 0, 0, 0
    prompt_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
    cand_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
    thoughts_tokens = int(getattr(usage, "thoughts_token_count", 0) or 0)
    total_tokens = int(getattr(usage, "total_token_count", 0) or 0)
    output_tokens = cand_tokens + thoughts_tokens
    if total_tokens == 0:
        total_tokens = prompt_tokens + output_tokens
    return prompt_tokens, output_tokens, total_tokens


def _extract_finish_reason(response: Any) -> str | None:
    """Extract first candidate finish reason as string."""
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return None
    reason = getattr(candidates[0], "finish_reason", None)
    return str(reason) if reason is not None else None


def _validate_json_output(raw_text: str | None, schema_cls: type[T]) -> T:
    """Parse and strictly validate JSON output against schema_cls."""
    if not raw_text or not raw_text.strip():
        raise ModelAdapterError(
            category="validation_failure",
            message="Model returned empty structured output.",
            retryable=True,
        )
    try:
        return schema_cls.model_validate_json(raw_text)
    except ValidationError as exc:
        first_err = exc.errors()[0]
        loc = ".".join(str(part) for part in first_err.get("loc", ()))
        msg = first_err.get("msg", "validation error")
        detail = f"{loc}: {msg}" if loc else msg
        raise ModelAdapterError(
            category="validation_failure",
            message=f"Structured output failed Pydantic validation ({detail}).",
            retryable=True,
        ) from exc


class GeminiModelAdapter:
    """Live Gemini Developer API adapter using google-genai with zero hidden retries."""

    provider_id: str = "gemini"
    model_mode: ModelMode = "live"

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        model_id: str | None = None,
        client: Any | None = None,
        per_call_deadline_s: float = DEFAULT_PER_CALL_DEADLINE_S,
        max_retries: int = 0,
        max_output_tokens_per_call: int = DEFAULT_MAX_OUTPUT_TOKENS_PER_CALL,
        budget: TokenBudgetTracker | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings or get_settings()
        configured_model = (model_id or self._settings.gemini_model or "").strip()
        self.model_id = configured_model or DEFAULT_GEMINI_MODEL
        self.per_call_deadline_s = per_call_deadline_s
        self.max_retries = max(0, min(max_retries, 1))
        self.max_output_tokens_per_call = max_output_tokens_per_call
        self.budget = budget or TokenBudgetTracker()
        self._clock = clock
        self._client = client

    def _get_client(self, timeout_ms: int) -> Any:
        """Return injected client or construct a configured google.genai.Client."""
        if self._client is not None:
            return self._client
        api_key = self._settings.gemini_api_key.get_secret_value().strip()
        if not api_key:
            raise ModelAdapterError(
                category="missing_credentials",
                message="GEMINI_API_KEY is not configured in environment or .env.",
                retryable=False,
            )
        return genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                retry_options=types.HttpRetryOptions(attempts=1),
                timeout=max(1000, timeout_ms),
            ),
        )

    def _build_config(
        self,
        schema_cls: type[BaseModel],
        system_instruction: str | None,
        json_schema_override: dict[str, Any] | None = None,
    ) -> types.GenerateContentConfig:
        """Build GenerateContentConfig omitting deprecated temperature/top_p/top_k."""
        kwargs: dict[str, Any] = {
            "max_output_tokens": self.max_output_tokens_per_call,
            "response_mime_type": "application/json",
            "response_json_schema": json_schema_override or schema_cls.model_json_schema(),
        }
        if system_instruction:
            kwargs["system_instruction"] = system_instruction
        return types.GenerateContentConfig(**kwargs)

    def generate_structured(
        self,
        prompt: str,
        schema_cls: type[T],
        *,
        system_instruction: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> ModelCallResult[T]:
        """Execute a structured-output call with at most 1 app-level retry."""
        json_schema_override = (context or {}).get("json_schema_override")
        del context  # Live adapter never uses mock context shortcuts.
        self.budget.check_available()

        started = self._clock()
        deadline = started + self.per_call_deadline_s
        config = self._build_config(schema_cls, system_instruction, json_schema_override=json_schema_override)
        last_error: ModelAdapterError | None = None
        attempts = 0

        for attempt_idx in range(1 + self.max_retries):
            remaining_s = deadline - self._clock()
            if remaining_s <= 0:
                last_error = ModelAdapterError(
                    category="timeout",
                    message="Per-call deadline exceeded before model attempt.",
                    retryable=False,
                )
                break

            attempts = attempt_idx + 1
            client = self._get_client(timeout_ms=int(remaining_s * 1000))

            try:
                response = client.models.generate_content(
                    model=self.model_id,
                    contents=prompt,
                    config=config,
                )
            except Exception as exc:
                classified = classify_api_error(exc)
                last_error = classified
                if classified.category in NON_RETRYABLE_CATEGORIES or not classified.retryable:
                    raise classified from exc
                continue

            in_tok, out_tok, tot_tok = _extract_usage(response)
            self.budget.record(in_tok, out_tok, tot_tok)

            try:
                raw_text = getattr(response, "text", None)
                parsed = _validate_json_output(raw_text, schema_cls)
            except ModelAdapterError as exc:
                last_error = exc
                continue

            latency_ms = round((self._clock() - started) * 1000, 2)
            return ModelCallResult(
                parsed=parsed,
                model_id=self.model_id,
                model_mode=self.model_mode,
                latency_ms=latency_ms,
                attempts=attempts,
                input_tokens=in_tok,
                output_tokens=out_tok,
                total_tokens=tot_tok,
                finish_reason=_extract_finish_reason(response),
                provider_id=self.provider_id,
                model_requested=self.model_id,
            )

        assert last_error is not None
        raise last_error


MockResponseFactory = Callable[[type[BaseModel], str, dict[str, Any] | None], BaseModel | str]


def _strict_openai_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Normalize Pydantic JSON schema into OpenAI/Groq strict json_schema format."""

    def _walk(node: Any) -> Any:
        if isinstance(node, list):
            return [_walk(item) for item in node]
        if not isinstance(node, dict):
            return node
        out = {k: _walk(v) for k, v in node.items() if k not in {"default", "title"}}
        if out.get("type") == "object" or "properties" in out:
            out.setdefault("type", "object")
            out["additionalProperties"] = False
            props = out.get("properties")
            if isinstance(props, dict):
                out["required"] = list(props.keys())
        return out

    return _walk(schema)


def classify_groq_http_error(
    status_code: int | None,
    *,
    message: str = "",
    exc: Exception | None = None,
) -> ModelAdapterError:
    """Map Groq HTTP / httpx failures into sanitized ModelAdapterError."""
    if exc is not None:
        if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
            return ModelAdapterError(
                category="timeout",
                status_code=status_code,
                message="Groq API request timed out.",
                retryable=True,
            )
        if isinstance(exc, httpx.HTTPError):
            return ModelAdapterError(
                category="transient_server_error",
                status_code=status_code,
                message=f"Groq network transport error ({type(exc).__name__}).",
                retryable=True,
            )

    clean_msg = message.strip()[:160] or "Groq API error"
    if status_code in (401, 403):
        return ModelAdapterError(
            category="auth_or_entitlement",
            status_code=status_code,
            message=f"Groq authentication/entitlement rejected ({status_code}).",
            retryable=False,
        )
    if status_code == 404:
        return ModelAdapterError(
            category="model_unavailable",
            status_code=status_code,
            message=f"Groq model unavailable ({status_code}): {clean_msg}",
            retryable=False,
        )
    if status_code == 429:
        return ModelAdapterError(
            category="quota_exhausted",
            status_code=status_code,
            message=f"Groq quota/rate ceiling exceeded ({status_code}): {clean_msg}",
            retryable=False,
        )
    if status_code is not None and 500 <= status_code < 600:
        return ModelAdapterError(
            category="transient_server_error",
            status_code=status_code,
            message=f"Groq transient upstream failure ({status_code}): {clean_msg}",
            retryable=True,
        )
    return ModelAdapterError(
        category="api_error",
        status_code=status_code,
        message=f"Groq API error ({status_code or 'unknown'}): {clean_msg}",
        retryable=False,
    )


class GroqModelAdapter:
    """Alternative live OpenAI-compatible Groq adapter with max_retries=0."""

    provider_id: str = "groq"
    model_mode: ModelMode = "live"
    max_retries: int = 0

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        model_id: str | None = None,
        base_url: str | None = None,
        client: httpx.Client | None = None,
        per_call_deadline_s: float = DEFAULT_PER_CALL_DEADLINE_S,
        max_output_tokens_per_call: int = DEFAULT_MAX_OUTPUT_TOKENS_PER_CALL,
        budget: TokenBudgetTracker | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings or get_settings()
        configured_model = (model_id or self._settings.groq_model or "").strip()
        self.model_id = configured_model or DEFAULT_GROQ_MODEL
        raw_base = (base_url or getattr(self._settings, "groq_base_url", "") or DEFAULT_GROQ_BASE_URL).strip()
        parsed_base = urlparse(raw_base)
        if parsed_base.scheme.lower() != "https" or not parsed_base.netloc:
            raise ValueError("Groq base URL must be a valid HTTPS endpoint.")
        self.base_url = raw_base.rstrip("/")
        self.per_call_deadline_s = per_call_deadline_s
        self.max_output_tokens_per_call = max_output_tokens_per_call
        self.budget = budget or TokenBudgetTracker()
        self._clock = clock
        self._client = client

    def _build_client(self, timeout_s: float) -> tuple[httpx.Client, bool]:
        if self._client is not None:
            return self._client, False
        api_key = self._settings.groq_api_key.get_secret_value().strip()
        if not api_key:
            raise ModelAdapterError(
                category="missing_credentials",
                message="GROQ_API_KEY is not configured in environment or .env.",
                retryable=False,
            )
        client = httpx.Client(
            transport=httpx.HTTPTransport(retries=0),
            timeout=httpx.Timeout(max(1.0, timeout_s)),
            follow_redirects=False,
            trust_env=False,
        )
        return client, True

    def generate_structured(
        self,
        prompt: str,
        schema_cls: type[T],
        *,
        system_instruction: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> ModelCallResult[T]:
        """Execute one zero-retry Groq chat completion request enforcing JSON schema."""
        json_schema_override = (context or {}).get("json_schema_override")
        del context
        self.budget.check_available()

        api_key = self._settings.groq_api_key.get_secret_value().strip()
        if self._client is None and not api_key:
            raise ModelAdapterError(
                category="missing_credentials",
                message="GROQ_API_KEY is not configured in environment or .env.",
                retryable=False,
            )

        started = self._clock()
        remaining_s = (started + self.per_call_deadline_s) - self._clock()
        if remaining_s <= 0:
            raise ModelAdapterError(
                category="timeout",
                message="Per-call deadline exceeded before Groq attempt.",
                retryable=False,
            )

        messages: list[dict[str, str]] = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": prompt})

        raw_schema = json_schema_override or schema_cls.model_json_schema()
        payload = {
            "model": self.model_id,
            "messages": messages,
            "max_completion_tokens": min(
                self.max_output_tokens_per_call,
                max(1, self.budget.max_output_tokens - self.budget.output_tokens),
            ),
            "reasoning_effort": "low",
            "include_reasoning": False,
            "stream": False,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_cls.__name__,
                    "strict": True,
                    "schema": _strict_openai_json_schema(raw_schema),
                },
            },
        }
        headers = {
            "Authorization": f"Bearer {api_key or 'injected-test-key'}",
            "Content-Type": "application/json",
        }
        client, should_close = self._build_client(remaining_s)
        try:
            resp = client.post(
                f"{self.base_url}/chat/completions",
                headers=headers,
                json=payload,
                timeout=max(1.0, remaining_s),
            )
        except Exception as exc:
            raise classify_groq_http_error(None, exc=exc) from exc
        finally:
            if should_close:
                client.close()

        if (self._clock() - started) > self.per_call_deadline_s:
            raise ModelAdapterError(
                category="timeout",
                status_code=resp.status_code,
                message="Groq response exceeded per-call deadline.",
                retryable=True,
            )

        if resp.status_code >= 400:
            err_msg = ""
            try:
                err_body = resp.json()
                err_msg = str((err_body.get("error") or {}).get("message") or "")
            except Exception:
                err_msg = resp.text[:160]
            raise classify_groq_http_error(resp.status_code, message=err_msg)

        try:
            body = resp.json()
        except Exception as exc:
            raise ModelAdapterError(
                category="validation_failure",
                status_code=resp.status_code,
                message="Groq response was not valid JSON.",
                retryable=True,
            ) from exc

        usage = body.get("usage") or {}
        in_tok = int(usage.get("prompt_tokens") or 0)
        out_tok = int(usage.get("completion_tokens") or 0)
        tot_tok = int(usage.get("total_tokens") or (in_tok + out_tok))
        self.budget.record(in_tok, out_tok, tot_tok)

        choices = body.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            raise ModelAdapterError(
                category="validation_failure",
                status_code=resp.status_code,
                message="Groq response contained no choices.",
                retryable=True,
            )
        first_choice = choices[0]
        raw_content = ((first_choice.get("message") or {}).get("content"))
        parsed = _validate_json_output(raw_content, schema_cls)
        model_returned = str(body.get("model") or self.model_id)
        finish_reason = first_choice.get("finish_reason")
        latency_ms = round((self._clock() - started) * 1000, 2)
        return ModelCallResult(
            parsed=parsed,
            model_id=model_returned,
            model_mode=self.model_mode,
            latency_ms=latency_ms,
            attempts=1,
            input_tokens=in_tok,
            output_tokens=out_tok,
            total_tokens=tot_tok,
            finish_reason=str(finish_reason) if finish_reason is not None else None,
            provider_id=self.provider_id,
            model_requested=self.model_id,
        )


@dataclass
class MockModelAdapter:
    """Explicitly labeled deterministic mock adapter for offline tests only."""

    model_id: str = "mock-deterministic-v1"
    model_mode: ModelMode = "mock"
    provider_id: str = "mock"
    budget: TokenBudgetTracker = field(default_factory=TokenBudgetTracker)
    response_factory: MockResponseFactory | None = None
    simulated_input_tokens: int = 250
    simulated_output_tokens: int = 120

    def generate_structured(
        self,
        prompt: str,
        schema_cls: type[T],
        *,
        system_instruction: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> ModelCallResult[T]:
        """Return deterministic, explicitly mock-labeled structured output."""
        del system_instruction
        self.budget.check_available()
        started = time.monotonic()

        if self.response_factory is not None:
            produced = self.response_factory(schema_cls, prompt, context)
            if isinstance(produced, str):
                parsed = _validate_json_output(produced, schema_cls)
            else:
                parsed = schema_cls.model_validate(produced.model_dump(mode="python"))
        else:
            parsed = _default_mock_payload(schema_cls, context)

        total_tokens = self.simulated_input_tokens + self.simulated_output_tokens
        self.budget.record(
            self.simulated_input_tokens,
            self.simulated_output_tokens,
            total_tokens,
        )
        latency_ms = round((time.monotonic() - started) * 1000, 2)
        return ModelCallResult(
            parsed=parsed,
            model_id=self.model_id,
            model_mode=self.model_mode,
            latency_ms=latency_ms,
            attempts=1,
            input_tokens=self.simulated_input_tokens,
            output_tokens=self.simulated_output_tokens,
            total_tokens=total_tokens,
            finish_reason="MOCK_STOP",
            provider_id=self.provider_id,
            model_requested=self.model_id,
        )


def _default_mock_payload(schema_cls: type[T], context: dict[str, Any] | None) -> T:
    """Build a deterministic valid instance for known agent schemas."""
    ctx = context or {}
    name = schema_cls.__name__

    if name == "AgentArgument":
        role_input = ctx.get("role_input")
        role = getattr(role_input, "role", "fundamental")
        claim_ids = [c.claim_id for c in getattr(role_input, "allowed_claims", [])]
        calc_ids = list(getattr(role_input, "allowed_calc_ids", []))
        supporting = claim_ids[:1]
        opposing = claim_ids[1:2]
        used_calcs = calc_ids[:1] if role == "quantitative" else []
        stance = "insufficient" if not claim_ids else ("mixed" if opposing else "support")
        status = "abstained" if not claim_ids else "valid"
        payload = {
            "argument_id": f"arg-{role}-mock-001",
            "role": role,
            "phase": "initial",
            "stance": stance,
            "supporting_claim_ids": supporting,
            "opposing_claim_ids": opposing,
            "calculation_ids": used_calcs,
            "inference": (
                f"[MOCK:{role}] Deterministic offline assessment citing "
                "admitted supporting and opposing claims."
            ),
            "uncertainty": ["Mock deterministic output; not live AI analysis."],
            "invalidation_conditions": ["New verified evidence contradicting cited claims."],
            "status": status,
        }
        return schema_cls.model_validate(payload)

    if name == "Challenge":
        role_input = ctx.get("role_input")
        target = ctx.get("target_argument")
        challenger_role = getattr(role_input, "role", "fundamental")
        target_id = getattr(target, "argument_id", "arg-target-mock-001")
        target_claims = list(getattr(target, "supporting_claim_ids", [])) + list(
            getattr(target, "opposing_claim_ids", [])
        )
        allowed_ids = [c.claim_id for c in getattr(role_input, "allowed_claims", [])]
        challenged = target_claims[:1] or allowed_ids[:1] or ["claim-mock-001"]
        supporting = [cid for cid in allowed_ids if cid not in challenged][:1]
        payload = {
            "challenge_id": f"chg-{challenger_role}-mock-001",
            "challenger_role": challenger_role,
            "target_argument_id": target_id,
            "challenged_claim_ids": challenged,
            "objection": (
                f"[MOCK:{challenger_role}] Questions scope and completeness of "
                f"argument {target_id}."
            ),
            "supporting_claim_ids": supporting,
            "response_to_objection_or_revision": (
                f"[MOCK:{challenger_role}] Maintains bounded uncertainty pending "
                "cross-role corroboration."
            ),
            "unresolved_issue": "Materiality and sample coverage remain open.",
        }
        return schema_cls.model_validate(payload)

    if name == "JudgeThesis":
        role_input = ctx.get("role_input")
        challenges = ctx.get("challenges") or []
        run_id = getattr(role_input, "run_id", "run-mock-001")
        allowed_ids = [c.claim_id for c in getattr(role_input, "allowed_claims", [])]
        forecast_ids = list(getattr(role_input, "allowed_forecast_ids", []))
        challenge_ids = [getattr(ch, "challenge_id", "") for ch in challenges if getattr(ch, "challenge_id", "")]
        selected_forecast_id = forecast_ids[0] if forecast_ids else None
        abstain_reason = None if selected_forecast_id else "No validated forecast candidate available."
        payload = {
            "run_id": run_id,
            "conflict_resolutions": [
                "Reviewed all ring challenges against admitted claims."
            ],
            "addressed_challenge_ids": challenge_ids,
            "remaining_disagreement": ["Mock adjudication preserves residual uncertainty."],
            "thesis_inference": (
                f"[MOCK:cro] Deterministic adjudication for run {run_id}."
            ),
            "accepted_claim_ids": allowed_ids[:2],
            "selected_forecast_id": selected_forecast_id,
            "abstain_reason": abstain_reason,
            "status": "valid" if selected_forecast_id else "abstained",
        }
        return schema_cls.model_validate(payload)

    raise ModelAdapterError(
        category="validation_failure",
        message=f"MockModelAdapter has no default generator for schema {name}.",
        retryable=False,
    )
