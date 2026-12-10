"""Offline unit tests for real Indian market adapters, CA adjustments, and MS-01 (TASK 018D-E/019/020)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import json

import httpx
import pytest

from backend.app.quant.corporate_actions import (
    AmbiguousCorporateActionError,
    apply_backward_adjustments,
    parse_corporate_action_events,
)
from backend.app.sources.gdelt import fetch_gdelt_narrative_metadata
from backend.app.sources.nse_mcp import NseMcpError, fetch_nse_equity_and_benchmark
from backend.app.sources.rbi_policy import RbiVerificationError, verify_rbi_repo_hike_event
from backend.app.sources.real_pilot import evaluate_genuine_rbi_shock, run_icici_real_pilot
from backend.app.sources.registry import SourceRightsError, get_default_register
from backend.app.sources.sec_edgar import SecEdgarError, fetch_latest_20f_exposure


def test_source_rights_register_enforces_nse_and_rbi_boundaries() -> None:
    reg = get_default_register()
    assert reg.is_operation_permitted("nse_mcp_bhavcopy", "retrieval") is True
    assert reg.is_operation_permitted("nse_mcp_bhavcopy", "storage") is False
    assert reg.is_operation_permitted("nse_mcp_bhavcopy", "model_transfer") is False
    assert reg.is_operation_permitted("sec_edgar", "model_transfer") is True
    assert reg.is_operation_permitted("rbi_official", "retrieval") is True
    assert reg.is_operation_permitted("rbi_official", "storage") is False
    assert reg.is_operation_permitted("rbi_official", "model_transfer") is False
    assert reg.is_operation_permitted("yfinance", "retrieval") is False
    with pytest.raises(SourceRightsError):
        reg.require_operation_permitted("nse_mcp_bhavcopy", "model_transfer")


def test_corporate_actions_backward_split_and_ambiguous_rejection() -> None:
    events = parse_corporate_action_events(
        "ICICIBANK",
        [
            {"exDate": "2026-08-03", "actionType": "DIVIDEND", "purpose": "Dividend Rs 12", "adjustmentFactor": 1.0},
            {"exDate": "2026-06-01", "actionType": "SPLIT", "purpose": "Split 1:2", "adjustmentFactor": 0.5},
        ],
    )
    pts = apply_backward_adjustments(
        [(date(2026, 5, 29), Decimal("1000")), (date(2026, 6, 1), Decimal("500"))],
        events,
    )
    assert pts[0].unadjusted_close == Decimal("1000")
    assert pts[0].adjusted_close == Decimal("500.0000")
    assert pts[1].adjusted_close == Decimal("500.0000")

    with pytest.raises(AmbiguousCorporateActionError):
        parse_corporate_action_events(
            "ICICIBANK",
            [{"exDate": "2026-06-01", "actionType": "SPLIT", "purpose": "Stock Split", "adjustmentFactor": 1.0}],
        )


def test_nse_mcp_adapter_mocked_normalization_and_error_handling() -> None:
    from datetime import timedelta

    base_dt = date(2025, 11, 1)
    dates = [(base_dt + timedelta(days=i)).isoformat() for i in range(265)]
    stock_rows = [{"date": d, "close": 1400.0 + i * 0.5} for i, d in enumerate(dates)]
    idx_rows = [{"date": d, "close": 24000.0 + i * 2.0} for i, d in enumerate(dates)]

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        m = body["method"]
        if m == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {}}, headers={"mcp-session-id": "s1"})
        name = body["params"]["name"]
        if name == "get_stock_history":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"content": [{"type": "text", "text": json.dumps({"data": stock_rows})}]}})
        if name == "get_corporate_actions":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"content": [{"type": "text", "text": json.dumps({"actions": []})}]}})
        if name == "get_index_history":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"content": [{"type": "text", "text": json.dumps({"data": idx_rows})}]}})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        bundle = fetch_nse_equity_and_benchmark(symbol="ICICIBANK", min_sessions=260, client=client)
        assert len(bundle.equity_bars) == 265
        assert len(bundle.benchmark_bars) == 265
        assert bundle.ephemeral_only is True

        # SEC EDGAR + GDELT + RBI offline integration
        sec_transport = httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "filings": {
                        "recent": {
                            "form": ["20-F"],
                            "accessionNumber": ["0000950103-26-010820"],
                            "filingDate": ["2026-07-20"],
                            "primaryDocument": ["dp249803_20f.htm"],
                        }
                    }
                },
            )
            if "submissions" in str(req.url)
            else httpx.Response(
                200,
                text="<html><body>The Reserve Bank of India's Master Direction mandates banks to link floating rate loans to the Reserve Bank of India repo rate.</body></html>",
            )
        )
        with httpx.Client(transport=sec_transport) as sec_client:
            sec = fetch_latest_20f_exposure(symbol="ICICIBANK", client=sec_client)
            assert sec.accession_number == "0000950103-26-010820"

        gdelt_429 = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(429, text="rate limited")))
        gdelt = fetch_gdelt_narrative_metadata(client=gdelt_429)
        assert gdelt.status == "unavailable"
        assert gdelt.reason == "gdelt_rate_limited_429"

        pilot = run_icici_real_pilot(nse_bundle=bundle, sec_filing=sec, gdelt_summary=gdelt)
        assert pilot.aligned_sessions == 265
        assert pilot.historical_n == 13
        assert pilot.prospective_forecast_status == "abstained"
        assert pilot.export_payload["raw_prices_redacted"] is True
        assert len(pilot.model_transfer_allowed_claims) == 1

        rbi_client = httpx.Client(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    text="<html>RBI/2026-27/322 increase the policy repo rate by 50 basis points from 5.50 per cent to 6.00 per cent.</html>",
                )
            )
        )
        rbi_ev = verify_rbi_repo_hike_event(client=rbi_client)
        shock = evaluate_genuine_rbi_shock(sec_filing=sec, rbi_event=rbi_ev)
        assert shock.admitted_as_intervention is True
        assert shock.p_delta == Decimal("0")
        assert shock.financial_impact_status == "unavailable_no_validated_exposure_model"

    with pytest.raises(RbiVerificationError):
        verify_rbi_repo_hike_event(locator="https://evil.example.com/fake-rbi")

    with pytest.raises(SecEdgarError):
        fetch_latest_20f_exposure(symbol="UNKNOWN_TICKER")
