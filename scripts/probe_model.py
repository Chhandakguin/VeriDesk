"""Runtime Gemini Developer API model discovery and structured-output probe (TASK 003).

Loads GEMINI_API_KEY exclusively via backend.app.config.get_settings() and never
prints, logs, or returns secret values.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Literal

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, ConfigDict, Field, ValidationError

# Ensure repository root is importable when invoked as `python scripts/probe_model.py`.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.app.config import Settings, get_settings  # noqa: E402

PREFERRED_CANDIDATES: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
    "gemini-2.0-flash-lite",
    "gemini-2.0-flash",
)

EXCLUDED_MODEL_MARKERS: tuple[str, ...] = (
    "embedding",
    "imagen",
    "veo",
    "tts",
    "audio",
    "image",
    "live",
    "robotics",
    "computer-use",
    "deep-research",
)


class FictionalResearchProbe(BaseModel):
    """Strict Pydantic contract for synthetic structured-output probe."""

    model_config = ConfigDict(extra="forbid")

    company_name: str = Field(min_length=1, max_length=100)
    stance: Literal["support", "oppose", "mixed", "insufficient"]
    cited_fact_ids: list[str] = Field(min_length=1, max_length=5)
    summary: str = Field(min_length=1, max_length=300)


class ProbeError(RuntimeError):
    """Sanitized error with classified failure category."""

    def __init__(self, category: str, status_code: int | None, message: str) -> None:
        super().__init__(message)
        self.category = category
        self.status_code = status_code
        self.message = message

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "status_code": self.status_code,
            "message": self.message,
        }


def require_api_key(settings: Settings) -> str:
    """Return non-empty API key or raise a sanitized missing-credentials ProbeError."""
    api_key = settings.gemini_api_key.get_secret_value().strip()
    if not api_key:
        raise ProbeError(
            category="missing_credentials",
            status_code=None,
            message="GEMINI_API_KEY is not configured in environment or .env.",
        )
    return api_key


def classify_api_error(exc: Exception) -> ProbeError:
    """Map SDK/network exceptions into sanitized ProbeError categories."""
    if isinstance(exc, ProbeError):
        return exc

    status_code: int | None = getattr(exc, "code", None)
    if status_code is None:
        status_code = getattr(exc, "status_code", None)
    status_str = str(getattr(exc, "status", "") or "").upper()
    raw_msg = str(exc)

    if status_code in (401, 403) or "PERMISSION_DENIED" in status_str or "UNAUTHENTICATED" in status_str:
        return ProbeError("auth_or_entitlement", status_code, "Authentication or entitlement rejected by Gemini API.")
    if status_code == 404 or "NOT_FOUND" in status_str:
        return ProbeError("model_unavailable", status_code, "Requested Gemini model is unavailable.")
    if status_code == 429 or "RESOURCE_EXHAUSTED" in status_str:
        return ProbeError("quota_exhausted", status_code, "Gemini API quota or rate limit exceeded (429).")
    if status_code is not None and 500 <= status_code < 600:
        return ProbeError("transient_server_error", status_code, f"Gemini API server error ({status_code}).")
    if isinstance(exc, genai_errors.APIError):
        detail = str(getattr(exc, "message", "") or "").strip()[:200]
        return ProbeError("api_error", status_code, f"Gemini API error ({status_code or status_str or 'unknown'}): {detail}")
    return ProbeError("unexpected_error", status_code, f"{type(exc).__name__}: {raw_msg[:160]}")


def normalize_model_id(name: str) -> str:
    """Strip leading 'models/' prefix if present."""
    return name.removeprefix("models/").strip()


def is_eligible_text_model(model: Any) -> bool:
    """Return True if model supports generateContent and is a general text model."""
    model_id = normalize_model_id(getattr(model, "name", "") or "")
    if not model_id.startswith("gemini-"):
        return False
    lowered = model_id.lower()
    if any(marker in lowered for marker in EXCLUDED_MODEL_MARKERS):
        return False
    actions = getattr(model, "supported_actions", None) or []
    if actions and "generateContent" not in actions:
        return False
    return True


def list_text_models(client: Any) -> list[str]:
    """Query Gemini API for eligible text-generation model IDs."""
    models = client.models.list()
    discovered: list[str] = []
    for model in models:
        if is_eligible_text_model(model):
            discovered.append(normalize_model_id(model.name))
    return discovered


def select_candidate_model(
    available_models: list[str],
    preferred: tuple[str, ...] = PREFERRED_CANDIDATES,
) -> str:
    """Select highest-priority available candidate model."""
    available_set = set(available_models)
    for candidate in preferred:
        if candidate in available_set:
            return candidate
    for model_id in available_models:
        if "flash-lite" in model_id:
            return model_id
    for model_id in available_models:
        if "flash" in model_id:
            return model_id
    raise ProbeError(
        category="model_unavailable",
        status_code=404,
        message="No eligible Gemini Flash-Lite or Flash text-generation model found.",
    )


def extract_usage(response: Any) -> dict[str, int | None]:
    """Extract token counts from GenerateContentResponse without exposing prompts."""
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return {"prompt_token_count": None, "candidates_token_count": None, "total_token_count": None}
    return {
        "prompt_token_count": getattr(usage, "prompt_token_count", None),
        "candidates_token_count": getattr(usage, "candidates_token_count", None),
        "total_token_count": getattr(usage, "total_token_count", None),
    }


def extract_finish_reason(response: Any) -> str | None:
    """Extract first candidate finish reason as string."""
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return None
    reason = getattr(candidates[0], "finish_reason", None)
    return str(reason) if reason is not None else None


def validate_structured_response(raw_text: str | None) -> FictionalResearchProbe:
    """Parse and strictly validate JSON response against FictionalResearchProbe."""
    if not raw_text or not raw_text.strip():
        raise ProbeError("validation_failure", None, "Model returned empty structured output.")
    try:
        return FictionalResearchProbe.model_validate_json(raw_text)
    except ValidationError as exc:
        raise ProbeError("validation_failure", None, f"Structured output failed Pydantic validation: {exc.errors()[0]['msg']}") from exc


def probe_text_generation(client: Any, model_id: str) -> dict[str, Any]:
    """Execute one minimal text-generation probe."""
    started = time.perf_counter()
    try:
        response = client.models.generate_content(
            model=model_id,
            contents="Reply with exactly: OK",
            config=types.GenerateContentConfig(
                temperature=0.0,
                max_output_tokens=64,
            ),
        )
    except Exception as exc:
        raise classify_api_error(exc) from exc

    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    text = (getattr(response, "text", None) or "").strip()
    return {
        "status": "ok" if text else "empty",
        "latency_ms": latency_ms,
        "finish_reason": extract_finish_reason(response),
        "usage": extract_usage(response),
        "text_length": len(text),
    }


def probe_structured_output(client: Any, model_id: str) -> dict[str, Any]:
    """Execute one structured-output probe on fictional synthetic data."""
    prompt = (
        "Using ONLY the following fictional evidence, return a JSON assessment.\n"
        "Company: ACME Synthetic Widgets Ltd\n"
        "Fact F-001: Fictional Q4 widget revenue rose 12% YoY to 450 crore INR.\n"
        "Fact F-002: Fictional supplier concentration risk noted in Note 9.\n"
        "Cite only provided fact IDs (F-001, F-002)."
    )
    started = time.perf_counter()
    try:
        response = client.models.generate_content(
            model=model_id,
            contents=prompt,
            config=types.GenerateContentConfig(
                max_output_tokens=256,
                response_mime_type="application/json",
                response_json_schema=FictionalResearchProbe.model_json_schema(),
            ),
        )
    except Exception as exc:
        raise classify_api_error(exc) from exc

    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    raw_text = getattr(response, "text", None) or ""
    parsed = validate_structured_response(raw_text)
    return {
        "status": "ok",
        "validation_passed": True,
        "latency_ms": latency_ms,
        "finish_reason": extract_finish_reason(response),
        "usage": extract_usage(response),
        "parsed": parsed.model_dump(),
    }


def run_probe(settings: Settings | None = None) -> dict[str, Any]:
    """Run model discovery + 2 live generation probes and return redacted report."""
    resolved_settings = settings or get_settings()
    api_key = require_api_key(resolved_settings)
    client = genai.Client(api_key=api_key)

    try:
        available = list_text_models(client)
    except Exception as exc:
        raise classify_api_error(exc) from exc

    selected = select_candidate_model(available)
    text_result = probe_text_generation(client, selected)
    structured_result = probe_structured_output(client, selected)
    return {
        "available_text_models": available,
        "selected_model": selected,
        "text_probe": text_result,
        "structured_probe": structured_result,
    }


def run_structured_probe_bounded(
    settings: Settings | None = None,
    sleep_fn: Any = time.sleep,
) -> dict[str, Any]:
    """Run structured-output probe with <= 3 total generation requests."""
    resolved_settings = settings or get_settings()
    api_key = require_api_key(resolved_settings)
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1)),
    )

    try:
        available = list_text_models(client)
    except Exception as exc:
        raise classify_api_error(exc) from exc

    available_set = set(available)
    attempts: list[dict[str, Any]] = []

    def _try_model(model_id: str) -> dict[str, Any] | None:
        try:
            res = probe_structured_output(client, model_id)
            attempts.append({"model": model_id, "status": "ok"})
            return {
                "selected_model": model_id,
                "attempts": attempts,
                "structured_probe": res,
            }
        except ProbeError as exc:
            attempts.append({"model": model_id, "status": "error", "error": exc.to_dict()})
            return None

    # Attempt 1: gemini-3.5-flash-lite
    if "gemini-3.5-flash-lite" in available_set:
        res = _try_model("gemini-3.5-flash-lite")
        if res is not None:
            return res
        # Attempt 2: bounded backoff retry on 503
        if attempts[-1]["error"]["status_code"] == 503:
            sleep_fn(2.0)
            res = _try_model("gemini-3.5-flash-lite")
            if res is not None:
                return res

    # Attempt 3: fallback to gemini-3.1-flash-lite or gemini-2.5-flash-lite
    for fallback in ("gemini-3.1-flash-lite", "gemini-2.5-flash-lite"):
        if len(attempts) >= 3:
            break
        if fallback in available_set:
            res = _try_model(fallback)
            if res is not None:
                return res
            break

    last_err = attempts[-1]["error"] if attempts else {"category": "model_unavailable", "status_code": 404, "message": "No candidate model available."}
    raise ProbeError(last_err["category"], last_err["status_code"], f"All {len(attempts)} attempts failed; last: {last_err['message']}")


def main() -> int:
    """CLI entrypoint printing only sanitized JSON output."""
    structured_only = "--structured-only" in sys.argv[1:]
    try:
        report = run_structured_probe_bounded() if structured_only else run_probe()
    except ProbeError as exc:
        print(json.dumps({"ok": False, "error": exc.to_dict()}, indent=2))
        return 1
    print(json.dumps({"ok": True, **report}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
