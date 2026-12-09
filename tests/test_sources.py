"""Offline unit tests for default-deny source rights register and probe logic (TASK 004)."""

from __future__ import annotations

import httpx
import pytest
from pydantic import ValidationError

from backend.app.sources import (
    ALL_PERMISSION_OPERATIONS,
    SourcePermissions,
    SourceRightsEntry,
    SourceRightsError,
    SourceRightsRegister,
    get_default_register,
)
from scripts.probe_sources import (
    ProbeTarget,
    check_csv_fallback_feasibility,
    probe_single_target,
)


def test_T_DC01_01_permissions_default_to_unknown_and_forbid_extra() -> None:
    perms = SourcePermissions()
    for op in ALL_PERMISSION_OPERATIONS:
        assert getattr(perms, op) == "unknown"

    with pytest.raises(ValidationError):
        SourcePermissions(unknown_flag="allowed")  # type: ignore[call-arg]

    with pytest.raises(ValidationError):
        SourceRightsEntry(
            source_id="valid_id",
            provider="Valid Provider",
            unexpected_field="nope",  # type: ignore[call-arg]
        )


def test_T_DC01_02_unregistered_and_unknown_rights_fail_closed() -> None:
    register = SourceRightsRegister()
    for op in ALL_PERMISSION_OPERATIONS:
        assert register.is_operation_permitted("missing_source", op) is False
        with pytest.raises(SourceRightsError) as exc_info:
            register.require_operation_permitted("missing_source", op)
        assert exc_info.value.state == "unknown"

    entry = SourceRightsEntry(
        source_id="partial_source",
        provider="Partial Provider",
        permissions=SourcePermissions(retrieval="allowed", model_transfer="denied"),
    )
    register.register(entry)

    assert register.is_operation_permitted("partial_source", "retrieval") is True
    assert register.is_operation_permitted("partial_source", "storage") is False
    assert register.is_operation_permitted("partial_source", "model_transfer") is False

    with pytest.raises(SourceRightsError) as exc_storage:
        register.require_operation_permitted("partial_source", "storage")
    assert exc_storage.value.state == "unknown"

    with pytest.raises(SourceRightsError) as exc_transfer:
        register.require_operation_permitted("partial_source", "model_transfer")
    assert exc_transfer.value.state == "denied"


def test_T_DC01_03_require_operations_and_ttl_enforcement() -> None:
    register = SourceRightsRegister(
        [
            SourceRightsEntry(
                source_id="bounded_cache",
                provider="Bounded Cache Provider",
                storage_ttl_seconds=3600,
                permissions=SourcePermissions(
                    retrieval="allowed",
                    storage="allowed",
                    model_transfer="unknown",
                ),
            ),
            SourceRightsEntry(
                source_id="no_persist",
                provider="Zero TTL Provider",
                storage_ttl_seconds=0,
                permissions=SourcePermissions(retrieval="allowed", storage="allowed"),
            ),
        ]
    )

    with pytest.raises(SourceRightsError):
        register.require_operations_permitted("bounded_cache", [])

    with pytest.raises(SourceRightsError):
        register.require_operations_permitted(
            "bounded_cache", ["retrieval", "model_transfer"]
        )

    entry = register.require_storage_within_ttl("bounded_cache", requested_ttl_seconds=1800)
    assert entry.source_id == "bounded_cache"

    with pytest.raises(SourceRightsError):
        register.require_storage_within_ttl("bounded_cache", requested_ttl_seconds=7200)

    with pytest.raises(SourceRightsError):
        register.require_storage_within_ttl("no_persist", requested_ttl_seconds=60)

    zero_entry = register.require_storage_within_ttl("no_persist", requested_ttl_seconds=0)
    assert zero_entry.source_id == "no_persist"


def test_T_DC01_04_excluded_sources_cannot_allow_operations() -> None:
    with pytest.raises(ValidationError):
        SourceRightsEntry(
            source_id="bad_excluded",
            provider="Bad Excluded",
            excluded=True,
            exclusion_reason=None,
        )

    with pytest.raises(ValidationError):
        SourceRightsEntry(
            source_id="bad_excluded_allow",
            provider="Bad Excluded",
            excluded=True,
            exclusion_reason="Excluded",
            permissions=SourcePermissions(retrieval="allowed"),
        )


def test_T_DC01_05_default_register_candidates_and_hash_determinism() -> None:
    reg1 = get_default_register()
    reg2 = get_default_register()
    assert reg1.rights_hash() == reg2.rights_hash()

    for excluded_id in ("yfinance", "upstox", "unofficial_nse_wrappers"):
        entry = reg1.get(excluded_id)
        assert entry is not None
        assert entry.excluded is True
        for op in ALL_PERMISSION_OPERATIONS:
            assert reg1.is_operation_permitted(excluded_id, op) is False

    gdelt = reg1.get("gdelt_doc_2")
    assert gdelt is not None
    assert reg1.is_operation_permitted("gdelt_doc_2", "model_transfer") is False
    assert reg1.is_operation_permitted("gdelt_doc_2", "excerpts") is False
    assert reg1.is_operation_permitted("gdelt_doc_2", "display_export") is False

    csv_entry = reg1.get("authorized_csv")
    assert csv_entry is not None
    assert reg1.is_operation_permitted("authorized_csv", "retrieval") is False
    assert reg1.is_operation_permitted("authorized_csv", "model_transfer") is False

    fixture = reg1.get("fictional_fixture")
    assert fixture is not None
    assert reg1.is_operation_permitted("fictional_fixture", "retrieval") is True
    assert reg1.is_operation_permitted("fictional_fixture", "model_transfer") is True


def test_T_E05_01_csv_fallback_metadata() -> None:
    meta = check_csv_fallback_feasibility()
    assert meta["csv_module_available"] is True
    assert meta["decimal_available"] is True
    assert meta["authorized_csv_registered"] is True
    assert meta["authorized_csv_default_retrieval"] == "unknown"
    assert meta["fictional_fixture_registered"] is True
    assert isinstance(meta["register_rights_hash"], str)
    assert len(meta["register_rights_hash"]) == 64


def test_T_E05_02_probe_rejects_non_allowlisted_url() -> None:
    target = ProbeTarget(
        source_id="arbitrary",
        url="https://example.com/not-allowlisted",
        probe_kind="http_get",
        notes="Should be rejected",
    )
    with httpx.Client() as client:
        with pytest.raises(ValueError, match="non-allowlisted"):
            probe_single_target(client, target)


def test_T_E05_03_probe_mcp_initialize_and_tools_list_mocked() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = request.read().decode("utf-8")
        if '"initialize"' in body:
            return httpx.Response(
                200,
                headers={
                    "content-type": "application/json",
                    "mcp-session-id": "sess-123",
                },
                json={"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2024-11-05"}},
            )
        if '"tools/list"' in body:
            assert request.headers.get("mcp-session-id") == "sess-123"
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "result": {"tools": [{"name": "get_quote"}, {"name": "get_bhavcopy"}]},
                },
            )
        return httpx.Response(400)

    target = ProbeTarget(
        source_id="nse_mcp_cmmkt",
        url="https://mcp.nseindia.in/cmmkt/mcp",
        probe_kind="mcp_initialize",
        notes="Mocked MCP test",
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = probe_single_target(client, target)

    assert result.http_status == 200
    assert result.mcp_initialized is True
    assert result.mcp_tool_names == ["get_quote", "get_bhavcopy"]
    assert result.error_category is None


def test_T_E05_04_probe_handles_rate_limit_timeout_and_connect_error() -> None:
    def rate_limit_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            headers={"retry-after": "10", "content-type": "application/json"},
            json={"error": "rate_limited"},
        )

    gdelt_target = ProbeTarget(
        source_id="gdelt_doc_2",
        url=(
            "https://api.gdeltproject.org/api/v2/doc/doc"
            "?query=RBI&mode=ArtList&maxrecords=1&format=json"
        ),
        probe_kind="http_get",
        notes="Mocked 429",
    )
    with httpx.Client(transport=httpx.MockTransport(rate_limit_handler)) as client:
        res_429 = probe_single_target(client, gdelt_target)
    assert res_429.http_status == 429
    assert res_429.headers_summary.get("retry-after") == "10"

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with httpx.Client(transport=httpx.MockTransport(timeout_handler)) as client:
        res_timeout = probe_single_target(client, gdelt_target)
    assert res_timeout.http_status is None
    assert res_timeout.error_category == "timeout"

    def connect_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns failed", request=request)

    with httpx.Client(transport=httpx.MockTransport(connect_handler)) as client:
        res_connect = probe_single_target(client, gdelt_target)
    assert res_connect.http_status is None
    assert res_connect.error_category == "http_error"
    assert "ConnectError" in (res_connect.error_message or "")
