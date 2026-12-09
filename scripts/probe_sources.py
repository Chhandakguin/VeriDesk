"""Read-only bounded probe of documented market data candidates (TASK 004).

Probes only an explicit allowlist of documented candidate URLs with a 10s
timeout, no arbitrary URLs, no redirect-following to unknown hosts, and no
storage of unauthorized market data.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.app.sources import get_default_register  # noqa: E402

DEFAULT_TIMEOUT_SECONDS = 10.0
USER_AGENT = "PromptWaves-SourceProbe/0.1 (read-only feasibility check)"

SAFE_RESPONSE_HEADERS: tuple[str, ...] = (
    "server",
    "content-type",
    "cache-control",
    "retry-after",
    "location",
    "www-authenticate",
    "mcp-session-id",
)


class ProbeTarget(BaseModel):
    """Allowlisted read-only probe target."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str
    url: str
    probe_kind: Literal["mcp_initialize", "http_get"]
    notes: str


ALLOWED_PROBE_TARGETS: tuple[ProbeTarget, ...] = (
    ProbeTarget(
        source_id="nse_mcp_cmmkt",
        url="https://mcp.nseindia.in/cmmkt/mcp",
        probe_kind="mcp_initialize",
        notes="Official NSE cash market MCP candidate",
    ),
    ProbeTarget(
        source_id="nse_mcp_bhavcopy",
        url="https://mcp.nseindia.in/bhavcopy/cm/mcp",
        probe_kind="mcp_initialize",
        notes="Official NSE bhavcopy MCP candidate",
    ),
    ProbeTarget(
        source_id="nse_mcp_docs",
        url="https://www.nseindia.in/nse-mcp",
        probe_kind="http_get",
        notes="Official NSE MCP documentation page",
    ),
    ProbeTarget(
        source_id="rbi_releases",
        url="https://www.rbi.org.in/",
        probe_kind="http_get",
        notes="Official RBI website / press releases candidate",
    ),
    ProbeTarget(
        source_id="rbi_dbie",
        url="https://dbie.rbi.org.in/",
        probe_kind="http_get",
        notes="Official RBI DBIE macro portal candidate",
    ),
    ProbeTarget(
        source_id="sebi_releases",
        url="https://www.sebi.gov.in/",
        probe_kind="http_get",
        notes="Official SEBI regulatory releases candidate",
    ),
    ProbeTarget(
        source_id="gdelt_doc_2",
        url=(
            "https://api.gdeltproject.org/api/v2/doc/doc"
            "?query=RBI&mode=ArtList&maxrecords=1&format=json"
        ),
        probe_kind="http_get",
        notes="GDELT DOC 2.0 discovery-only endpoint (1 req/10s throttle)",
    ),
)

ALLOWED_URL_SET: frozenset[str] = frozenset(t.url for t in ALLOWED_PROBE_TARGETS)


class ProbeResult(BaseModel):
    """Sanitized, redacted probe outcome for a single candidate."""

    model_config = ConfigDict(extra="forbid")

    source_id: str
    url: str
    probe_kind: str
    checked_at: str
    http_status: int | None = None
    content_type: str | None = None
    latency_ms: int = Field(ge=0)
    headers_summary: dict[str, str] = Field(default_factory=dict)
    mcp_initialized: bool | None = None
    mcp_tool_names: list[str] = Field(default_factory=list)
    discovery_keys: list[str] = Field(default_factory=list)
    error_category: str | None = None
    error_message: str | None = None


def _extract_safe_headers(headers: httpx.Headers) -> dict[str, str]:
    summary: dict[str, str] = {}
    for name in SAFE_RESPONSE_HEADERS:
        val = headers.get(name)
        if val is not None:
            summary[name] = val[:200]
    return summary


def _parse_mcp_json_or_sse(response: httpx.Response) -> dict[str, Any] | None:
    content_type = (response.headers.get("content-type") or "").lower()
    text = response.text
    if "application/json" in content_type:
        try:
            data = response.json()
            return data if isinstance(data, dict) else None
        except ValueError:
            return None
    if "text/event-stream" in content_type:
        for line in text.splitlines():
            if line.startswith("data:"):
                raw = line[5:].strip()
                if not raw:
                    continue
                try:
                    data = json.loads(raw)
                    if isinstance(data, dict):
                        return data
                except ValueError:
                    continue
    return None


def probe_single_target(
    client: httpx.Client,
    target: ProbeTarget,
) -> ProbeResult:
    """Execute one bounded read-only probe against an allowlisted URL."""
    if target.url not in ALLOWED_URL_SET:
        raise ValueError(f"Refusing to probe non-allowlisted URL: {target.url}")

    checked_at = datetime.now(timezone.utc).isoformat()
    start = time.monotonic()

    try:
        if target.probe_kind == "mcp_initialize":
            init_payload = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "promptwaves-probe", "version": "0.1.0"},
                },
            }
            resp = client.post(
                target.url,
                json=init_payload,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                },
            )
            latency_ms = int((time.monotonic() - start) * 1000)
            headers_summary = _extract_safe_headers(resp.headers)
            content_type = resp.headers.get("content-type")

            mcp_initialized = False
            tool_names: list[str] = []
            if resp.status_code == 200:
                parsed = _parse_mcp_json_or_sse(resp)
                if parsed and "result" in parsed:
                    mcp_initialized = True
                    list_headers = {
                        "User-Agent": USER_AGENT,
                        "Accept": "application/json, text/event-stream",
                        "Content-Type": "application/json",
                    }
                    session_id = resp.headers.get("mcp-session-id")
                    if session_id:
                        list_headers["mcp-session-id"] = session_id
                    tools_resp = client.post(
                        target.url,
                        json={
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "tools/list",
                            "params": {},
                        },
                        headers=list_headers,
                    )
                    if tools_resp.status_code == 200:
                        tools_parsed = _parse_mcp_json_or_sse(tools_resp)
                        if tools_parsed and isinstance(tools_parsed.get("result"), dict):
                            tools = tools_parsed["result"].get("tools", [])
                            if isinstance(tools, list):
                                tool_names = [
                                    str(t.get("name"))
                                    for t in tools
                                    if isinstance(t, dict) and t.get("name")
                                ]

            return ProbeResult(
                source_id=target.source_id,
                url=target.url,
                probe_kind=target.probe_kind,
                checked_at=checked_at,
                http_status=resp.status_code,
                content_type=content_type,
                latency_ms=latency_ms,
                headers_summary=headers_summary,
                mcp_initialized=mcp_initialized,
                mcp_tool_names=tool_names,
            )

        resp = client.get(
            target.url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
            },
        )
        latency_ms = int((time.monotonic() - start) * 1000)
        headers_summary = _extract_safe_headers(resp.headers)
        content_type = resp.headers.get("content-type")

        discovery_keys: list[str] = []
        if resp.status_code == 200 and content_type and "json" in content_type.lower():
            try:
                body = resp.json()
                if isinstance(body, dict):
                    discovery_keys = sorted(str(k) for k in body.keys())[:20]
            except ValueError:
                pass

        return ProbeResult(
            source_id=target.source_id,
            url=target.url,
            probe_kind=target.probe_kind,
            checked_at=checked_at,
            http_status=resp.status_code,
            content_type=content_type,
            latency_ms=latency_ms,
            headers_summary=headers_summary,
            discovery_keys=discovery_keys,
        )

    except httpx.TimeoutException as exc:
        latency_ms = int((time.monotonic() - start) * 1000)
        return ProbeResult(
            source_id=target.source_id,
            url=target.url,
            probe_kind=target.probe_kind,
            checked_at=checked_at,
            latency_ms=latency_ms,
            error_category="timeout",
            error_message=f"Request timed out after {DEFAULT_TIMEOUT_SECONDS}s: {type(exc).__name__}",
        )
    except httpx.HTTPError as exc:
        latency_ms = int((time.monotonic() - start) * 1000)
        return ProbeResult(
            source_id=target.source_id,
            url=target.url,
            probe_kind=target.probe_kind,
            checked_at=checked_at,
            latency_ms=latency_ms,
            error_category="http_error",
            error_message=f"{type(exc).__name__}: {str(exc)[:200]}",
        )


def check_csv_fallback_feasibility() -> dict[str, Any]:
    """Verify local stdlib CSV + Decimal + SourceRightsRegister readiness."""
    register = get_default_register()
    csv_entry = register.get("authorized_csv")
    fixture_entry = register.get("fictional_fixture")
    return {
        "csv_module_available": hasattr(csv, "DictReader"),
        "decimal_available": Decimal("100.00") == Decimal("100"),
        "authorized_csv_registered": csv_entry is not None,
        "authorized_csv_default_retrieval": (
            csv_entry.permissions.retrieval if csv_entry else None
        ),
        "fictional_fixture_registered": fixture_entry is not None,
        "register_rights_hash": register.rights_hash(),
    }


def run_probes(timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS) -> dict[str, Any]:
    """Run all allowlisted read-only probes and return structured report."""
    timeout = httpx.Timeout(timeout_seconds)
    results: list[dict[str, Any]] = []
    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        for target in ALLOWED_PROBE_TARGETS:
            result = probe_single_target(client, target)
            results.append(result.model_dump(mode="json"))

    return {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "timeout_seconds": timeout_seconds,
        "csv_fallback_feasibility": check_csv_fallback_feasibility(),
        "probes": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only bounded probe of documented market data sources."
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="HTTP timeout in seconds (default: 10.0).",
    )
    args = parser.parse_args(argv)
    report = run_probes(timeout_seconds=args.timeout)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
