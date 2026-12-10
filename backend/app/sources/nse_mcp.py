"""Official NSE MCP Streamable HTTP adapter (ephemeral in-memory normalization only)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from typing import Any

import httpx

from backend.app.quant.corporate_actions import (
    CORPORATE_ACTION_METHOD_VERSION,
    AdjustedPricePoint,
    apply_backward_adjustments,
    parse_corporate_action_events,
)
from backend.app.quant.returns import SPLIT_ADJUSTED_BASIS
from backend.app.sources.import_csv import ImportedPriceBar
from backend.app.sources.registry import SourceRightsRegister, get_default_register

NSE_MCP_ENDPOINT = "https://mcp.nseindia.in/bhavcopy/cm/mcp"
NSE_SOURCE_ID = "nse_mcp_bhavcopy"
_IST_CLOSE_OFFSET = timezone(timedelta(hours=5, minutes=30))


class NseMcpError(RuntimeError):
    """Sanitized error raised when NSE MCP retrieval or normalization fails."""


@dataclass(frozen=True)
class NseHistoryBundle:
    """Ephemeral normalized NSE equity + Nifty 50 price-return bars and CA audit log."""

    symbol: str
    benchmark_name: str
    equity_bars: list[ImportedPriceBar]
    benchmark_bars: list[ImportedPriceBar]
    unadjusted_latest_close_paise: int
    corporate_actions_count: int
    adjustment_method_version: str
    source_id: str = NSE_SOURCE_ID
    ephemeral_only: bool = True


def _post_mcp(
    client: httpx.Client,
    method: str,
    params: dict[str, Any],
    *,
    req_id: int,
    session_id: str | None = None,
) -> tuple[dict[str, Any], str | None]:
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    if session_id:
        headers["mcp-session-id"] = session_id
    resp = client.post(
        NSE_MCP_ENDPOINT,
        json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params},
        headers=headers,
    )
    if resp.status_code != 200:
        raise NseMcpError(f"NSE MCP HTTP {resp.status_code} on {method}")
    payload = resp.json()
    if "error" in payload:
        raise NseMcpError(f"NSE MCP JSON-RPC error on {method}")
    result = payload.get("result") or {}
    if result.get("isError"):
        raise NseMcpError(f"NSE MCP tool error on {method}")
    return result, resp.headers.get("mcp-session-id") or session_id


def _parse_tool_json(result: dict[str, Any]) -> dict[str, Any]:
    content = result.get("content") or []
    if not content or not isinstance(content[0], dict):
        raise NseMcpError("NSE MCP tool returned empty content")
    text = content[0].get("text")
    if not isinstance(text, str):
        raise NseMcpError("NSE MCP tool content missing text payload")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise NseMcpError("NSE MCP tool returned invalid JSON") from exc


def _eod_available_at(session_dt: date) -> datetime:
    """Return conservative post-market EOD availability in UTC (16:00 IST)."""
    return datetime.combine(session_dt, time(16, 0), tzinfo=_IST_CLOSE_OFFSET).astimezone(timezone.utc)


def fetch_nse_equity_and_benchmark(
    *,
    symbol: str = "ICICIBANK",
    benchmark_name: str = "Nifty 50",
    min_sessions: int = 260,
    max_stock_chunks: int = 5,
    end_date: str = "today",
    register: SourceRightsRegister | None = None,
    client: httpx.Client | None = None,
) -> NseHistoryBundle:
    """Fetch >= min_sessions of NSE equity + Nifty 50 EOD prices and CA events via official MCP."""
    reg = register or get_default_register()
    reg.require_operation_permitted(NSE_SOURCE_ID, "retrieval")

    own_client = client is None
    http = client or httpx.Client(timeout=20.0, follow_redirects=True)
    try:
        _, sid = _post_mcp(
            http,
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "veridesk-nse-adapter", "version": "0.1"},
            },
            req_id=1,
        )

        # 1. Stock history in 3-month chunks using next_end_date pagination
        stock_rows_by_date: dict[date, Decimal] = {}
        cursor = end_date
        req_id = 2
        for _ in range(max_stock_chunks):
            res, sid = _post_mcp(
                http,
                "tools/call",
                {"name": "get_stock_history", "arguments": {"symbol": symbol.upper(), "months": 3, "endDate": cursor}},
                req_id=req_id,
                session_id=sid,
            )
            req_id += 1
            data = _parse_tool_json(res)
            for row in data.get("data") or []:
                dt_raw = str(row.get("date") or "").strip()
                close_raw = row.get("close")
                if not dt_raw or close_raw is None:
                    continue
                try:
                    dt = date.fromisoformat(dt_raw)
                    close_val = Decimal(str(close_raw))
                except (ValueError, InvalidOperation):
                    continue
                if close_val.is_finite() and close_val > 0:
                    stock_rows_by_date[dt] = close_val
            next_end = data.get("next_end_date")
            if len(stock_rows_by_date) >= min_sessions or not next_end:
                break
            cursor = str(next_end)

        if not stock_rows_by_date:
            raise NseMcpError(f"No valid NSE stock observations returned for {symbol}")

        dates_sorted = sorted(stock_rows_by_date.keys())
        from_str = dates_sorted[0].isoformat()
        to_str = dates_sorted[-1].isoformat()

        # 2. Corporate actions covering the full retrieved window
        ca_res, sid = _post_mcp(
            http,
            "tools/call",
            {
                "name": "get_corporate_actions",
                "arguments": {"symbol": symbol.upper(), "fromDate": from_str, "toDate": to_str},
            },
            req_id=req_id,
            session_id=sid,
        )
        req_id += 1
        ca_data = _parse_tool_json(ca_res)
        ca_events = parse_corporate_action_events(symbol, ca_data.get("actions") or [])

        adjusted_points: list[AdjustedPricePoint] = apply_backward_adjustments(
            sorted(stock_rows_by_date.items(), key=lambda x: x[0]),
            ca_events,
        )

        # 3. Nifty 50 price-return index history (12 months + older chunk if needed)
        idx_rows_by_date: dict[date, Decimal] = {}
        idx_cursor = end_date
        for _ in range(2):
            idx_res, sid = _post_mcp(
                http,
                "tools/call",
                {
                    "name": "get_index_history",
                    "arguments": {"indexName": benchmark_name, "months": 12, "endDate": idx_cursor},
                },
                req_id=req_id,
                session_id=sid,
            )
            req_id += 1
            idx_data = _parse_tool_json(idx_res)
            for row in idx_data.get("data") or []:
                dt_raw = str(row.get("date") or "").strip()
                close_raw = row.get("close")
                if not dt_raw or close_raw is None:
                    continue
                try:
                    dt = date.fromisoformat(dt_raw)
                    close_val = Decimal(str(close_raw))
                except (ValueError, InvalidOperation):
                    continue
                if close_val.is_finite() and close_val > 0:
                    idx_rows_by_date[dt] = close_val
            next_idx = idx_data.get("next_end_date")
            if dates_sorted[0] >= min(idx_rows_by_date.keys(), default=dates_sorted[0]) or not next_idx:
                break
            idx_cursor = str(next_idx)

        now_utc = datetime.now(timezone.utc)
        equity_bars = [
            ImportedPriceBar(
                evidence_id=f"ev_nse_{symbol.lower()}_{pt.session_date.strftime('%Y%m%d')}",
                source_id=NSE_SOURCE_ID,
                instrument_id=symbol.upper(),
                session_date=pt.session_date,
                available_at=_eod_available_at(pt.session_date),
                retrieved_at=now_utc,
                close_paise=int((pt.unadjusted_close * Decimal("100")).to_integral_value()),
                adjusted_close_decimal=pt.adjusted_close,
                currency="INR",
                exchange="NSE",
                basis=SPLIT_ADJUSTED_BASIS,
                is_synthetic=False,
                canonical_locator=NSE_MCP_ENDPOINT,
                passage_locator=f"get_stock_history:{symbol.upper()}:{pt.session_date.isoformat()}",
                content_hash=hashlib.sha256(
                    f"{symbol.upper()}|{pt.session_date.isoformat()}|{pt.adjusted_close}".encode("utf-8")
                ).hexdigest(),
            )
            for pt in adjusted_points
        ]
        benchmark_id = "NIFTY50"
        benchmark_bars = [
            ImportedPriceBar(
                evidence_id=f"ev_nse_nifty50_{dt.strftime('%Y%m%d')}",
                source_id=NSE_SOURCE_ID,
                instrument_id=benchmark_id,
                session_date=dt,
                available_at=_eod_available_at(dt),
                retrieved_at=now_utc,
                close_paise=int((val * Decimal("100")).to_integral_value()),
                adjusted_close_decimal=val.quantize(Decimal("0.0001")),
                currency="INR",
                exchange="NSE",
                basis=SPLIT_ADJUSTED_BASIS,
                is_synthetic=False,
                canonical_locator=NSE_MCP_ENDPOINT,
                passage_locator=f"get_index_history:{benchmark_name}:{dt.isoformat()}",
                content_hash=hashlib.sha256(
                    f"NIFTY50|{dt.isoformat()}|{val}".encode("utf-8")
                ).hexdigest(),
            )
            for dt, val in sorted(idx_rows_by_date.items(), key=lambda x: x[0])
        ]
        latest_unadj_paise = int((adjusted_points[-1].unadjusted_close * Decimal("100")).to_integral_value())

        return NseHistoryBundle(
            symbol=symbol.upper(),
            benchmark_name=benchmark_name,
            equity_bars=equity_bars,
            benchmark_bars=benchmark_bars,
            unadjusted_latest_close_paise=latest_unadj_paise,
            corporate_actions_count=len(ca_events),
            adjustment_method_version=CORPORATE_ACTION_METHOD_VERSION,
        )
    finally:
        if own_client:
            http.close()
