"""M2-1 Acceptance & Security Regression Tests: rights propagation, TTL deletion, and EDGAR FY2026 ingestion."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import time

from fastapi.testclient import TestClient
import httpx
import pytest

from backend.app.agents.adapter import MockModelAdapter
from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.records.db import connect, run_migrations, transaction
from backend.app.records.repository import MissingSourceLineageError, ResearchRepository
from backend.app.schemas.evidence import EvidenceFlags, EvidenceRecord
from backend.app.sources.registry import (
    SourcePermissions,
    SourceRightsEntry,
    SourceRightsError,
    SourceRightsRegister,
    get_default_register,
    get_v2_public_register,
)
from backend.app.sources.sec_edgar import (
    MAX_SEC_RESPONSE_BYTES,
    SecEdgarError,
    SecRateLimiter,
    _bounded_sec_get,
    fetch_latest_20f_exposure,
    ingest_edgar_snapshot,
    validate_sec_user_agent,
)

_REPO_ROOT = Path(__file__).resolve().parent.parent
_FIXTURES_DIR = _REPO_ROOT / "fixtures"
_MIGRATIONS_DIR = _REPO_ROOT / "backend" / "migrations"


def _setup_client(
    tmp_path: Path,
    *,
    register: SourceRightsRegister | None = None,
) -> TestClient:
    db_path = tmp_path / "m2_1.db"
    settings = Settings(
        _env_file=None,
        database_path=str(db_path),
        data_mode="fixture",
        model_mode="mock",
        demo_passcode="m21-pass",
        session_secret="m21-secret-12345",
        allow_real_mode=False,
    )
    app = create_app(
        settings=settings,
        db_path=db_path,
        fixtures_dir=_FIXTURES_DIR,
        migrations_dir=_MIGRATIONS_DIR,
        adapter_override=MockModelAdapter(),
        register=register,
    )
    return TestClient(app)


def _create_fixture_run(client: TestClient, idem: str = "idem-m21-1") -> str:
    sess = client.post("/api/v1/sessions", json={"passcode": "m21-pass", "mode": "fixture"})
    assert sess.status_code == 201
    res = client.post(
        "/api/v1/runs",
        headers={"Idempotency-Key": idem},
        json={"company_ids": ["FICT_IND_01"], "data_mode": "fixture", "model_mode": "mock"},
    )
    assert res.status_code == 202
    run_id = res.json()["run_id"]
    for _ in range(80):
        poll = client.get(f"/api/v1/runs/{run_id}")
        if poll.status_code == 200 and poll.json()["status"] in ("completed", "partial", "failed"):
            assert poll.json()["status"] == "completed"
            return run_id
        time.sleep(0.05)
    raise AssertionError("Fixture run did not complete in time")


def _register_with_fixture_perms(**updates: str) -> SourceRightsRegister:
    base = get_default_register()
    new_entries = []
    for entry in base.list_sources():
        if entry.source_id == "fictional_fixture":
            new_entries.append(
                entry.model_copy(update={"permissions": entry.permissions.model_copy(update=updates)})
            )
        else:
            new_entries.append(entry)
    return SourceRightsRegister(new_entries)


def test_legacy_display_export_cannot_grant_display_or_export() -> None:
    reg = SourceRightsRegister(
        [
            SourceRightsEntry(
                source_id="legacy_only",
                provider="Legacy Test",
                permissions=SourcePermissions(
                    retrieval="allowed",
                    storage="allowed",
                    display_export="allowed",
                    # display and export remain "unknown"
                ),
            )
        ]
    )
    assert reg.is_operation_permitted("legacy_only", "display") is False
    assert reg.is_operation_permitted("legacy_only", "export") is False
    assert reg.is_operation_permitted("legacy_only", "display_export") is False
    with pytest.raises(SourceRightsError) as exc_d:
        reg.require_operation_permitted("legacy_only", "display")
    assert exc_d.value.state == "unknown"


def test_independent_display_export_and_derived_denial_on_read_paths(tmp_path: Path) -> None:
    with _setup_client(tmp_path) as client:
        run_id = _create_fixture_run(client, idem="idem-split-1")
        ev_list = client.get(f"/api/v1/runs/{run_id}/evidence").json()
        ev_id = ev_list["decisions"][0]["evidence_id"]

        # 1. Revoke export ONLY (display stays allowed) -> display succeeds, export returns 403
        client.app.state.register = _register_with_fixture_perms(export="denied")
        assert client.get(f"/api/v1/runs/{run_id}").status_code == 200
        assert client.get(f"/api/v1/runs/{run_id}/evidence").status_code == 200
        assert client.get(f"/api/v1/runs/{run_id}/evidence/{ev_id}").status_code == 200
        exp_denied = client.get(f"/api/v1/runs/{run_id}/export")
        assert exp_denied.status_code == 403
        assert exp_denied.json()["detail"]["code"] == "source_export_denied"

        # 2. Revoke display ONLY (export stays allowed) -> display fails 403, export succeeds 200
        client.app.state.register = _register_with_fixture_perms(display="denied", export="allowed")
        assert client.get(f"/api/v1/runs/{run_id}").status_code == 403
        assert client.get(f"/api/v1/runs/{run_id}/evidence").status_code == 403
        assert client.get(f"/api/v1/runs/{run_id}/evidence/{ev_id}").status_code == 403
        assert client.get(f"/api/v1/runs/{run_id}/export").status_code == 200

        # 3. Unknown derived_output -> blocks derived outputs on both display & export
        client.app.state.register = _register_with_fixture_perms(
            display="allowed", export="allowed", derived_output="unknown"
        )
        r_run = client.get(f"/api/v1/runs/{run_id}")
        r_exp = client.get(f"/api/v1/runs/{run_id}/export")
        assert r_run.status_code == 403
        assert r_exp.status_code == 403
        assert r_exp.json()["detail"]["code"] == "source_derived_output_denied"

        # 4. Excerpts denied while display allowed -> 200 with permitted_excerpt redacted
        client.app.state.register = _register_with_fixture_perms(
            display="allowed", export="allowed", derived_output="allowed", excerpts="denied"
        )
        ev_detail = client.get(f"/api/v1/runs/{run_id}/evidence/{ev_id}")
        assert ev_detail.status_code == 200
        assert ev_detail.json()["permitted_excerpt"] is None
        assert ev_detail.json()["excerpts_redacted"] is True


def test_registry_propagates_to_worker_and_readiness(tmp_path: Path) -> None:
    with _setup_client(tmp_path) as client:
        rd = client.get("/api/v1/readiness").json()
        assert rd["real_mode_available"] is False
        assert rd["capabilities"]["filings"] is True
        assert rd["capabilities"]["ai"] is False
        assert rd["capabilities"]["forecasts"] is True
        assert rd["capabilities"]["backtests"] is True

        # Mutate app.state.register after app creation -> worker must see revocation immediately
        client.app.state.register = _register_with_fixture_perms(storage="denied")
        sess = client.post("/api/v1/sessions", json={"passcode": "m21-pass", "mode": "fixture"})
        assert sess.status_code == 201
        res = client.post(
            "/api/v1/runs",
            headers={"Idempotency-Key": "idem-prop-1"},
            json={"company_ids": ["FICT_IND_01"], "data_mode": "fixture", "model_mode": "mock"},
        )
        assert res.status_code == 202
        rid = res.json()["run_id"]
        for _ in range(80):
            poll = client.get(f"/api/v1/runs/{rid}")
            if poll.status_code == 200 and poll.json()["status"] in ("completed", "partial", "failed"):
                assert poll.json()["status"] == "failed"
                return
            time.sleep(0.05)
        raise AssertionError("Worker did not pick up propagated register revocation")


def test_zero_ttl_non_persistence_and_expired_revoked_deletion(tmp_path: Path) -> None:
    db_path = tmp_path / "ttl.db"
    run_migrations(db_path, _MIGRATIONS_DIR)
    repo = ResearchRepository(db_path)
    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)

    reg = SourceRightsRegister(
        [
            SourceRightsEntry(
                source_id="zero_ttl_src",
                provider="Zero TTL",
                storage_ttl_seconds=0,
                permissions=SourcePermissions(
                    retrieval="allowed", storage="allowed", display="allowed", export="allowed"
                ),
            ),
            SourceRightsEntry(
                source_id="short_ttl_src",
                provider="Short TTL",
                storage_ttl_seconds=60,
                # deletion deliberately left "unknown" to prove deletion is never blocked
                permissions=SourcePermissions(
                    retrieval="allowed",
                    storage="allowed",
                    excerpts="allowed",
                    display="allowed",
                    export="allowed",
                    deletion="unknown",
                ),
            ),
        ]
    )
    for sid in ("zero_ttl_src", "short_ttl_src"):
        repo.upsert_source(source_id=sid, provider=sid, terms_version="v1", rights={}, health="ok", checked_at=now)

    zero_ev = EvidenceRecord(
        evidence_id="ev_zero_1",
        source_id="zero_ttl_src",
        canonical_locator="https://www.sec.gov/zero",
        passage_locator="p1",
        permitted_excerpt="restricted raw text",
        origin_cluster="c1",
        content_hash="a" * 64,
        observed_at=now,
        available_at=now,
        retrieved_at=now,
        rights_version="v1",
        status="verified",
        reason="test",
        flags=EvidenceFlags(authentic=True, supported=True, relevant=True, injection_detected=False, rights_storage="allowed"),
    )
    with pytest.raises(SourceRightsError):
        repo.save_evidence(zero_ev, register=reg)

    short_ev = zero_ev.model_copy(update={"evidence_id": "ev_short_1", "source_id": "short_ttl_src"})
    repo.save_evidence(short_ev, register=reg)

    # Not yet expired at +30s
    res_before = repo.purge_expired_or_revoked_evidence(reg, now=now + timedelta(seconds=30))
    assert res_before["deleted_evidence"] == 0

    # Expired at +61s -> actually deleted from SQLite despite deletion="unknown"
    res_after = repo.purge_expired_or_revoked_evidence(reg, now=now + timedelta(seconds=61))
    assert res_after["deleted_evidence"] == 1
    with connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0] == 0

    # Revoked storage test
    repo.save_evidence(short_ev, register=reg)
    revoked_reg = SourceRightsRegister(
        [
            e.model_copy(update={"permissions": e.permissions.model_copy(update={"storage": "denied"})})
            if e.source_id == "short_ttl_src"
            else e
            for e in reg.list_sources()
        ]
    )
    res_rev = repo.purge_expired_or_revoked_evidence(revoked_reg, now=now + timedelta(seconds=5))
    assert res_rev["deleted_evidence"] == 1


def test_offline_fy2026_edgar_extraction_for_icici_and_hdfc() -> None:
    strict_reg = get_v2_public_register()

    icici = ingest_edgar_snapshot("ICICIBANK", register=strict_reg)
    assert icici.issuer.cik == "0001103838"
    assert icici.issuer.ads_ticker == "IBN"
    assert icici.issuer.domestic_ticker == "ICICIBANK"
    assert icici.issuer.isin == "INE090A01021"
    assert icici.issuer.accounting_basis == "Indian GAAP"
    icici_facts = {f.metric_id: f for f in icici.facts}
    assert icici_facts["interest_income"].normalized_value == Decimal("1952184591000")
    assert icici_facts["net_interest_income"].normalized_value == Decimal("1061899000000")
    assert icici_facts["net_profit"].normalized_value == Decimal("542077028000")
    assert icici_facts["net_profit"].table_index == 408
    assert icici_facts["eps_basic"].normalized_value == Decimal("75.89")
    assert icici_facts["eps_basic"].unit == "INR/share"
    assert icici_facts["total_assets"].normalized_value == Decimal("29144979720000")
    assert icici_facts["total_deposits"].normalized_value == Decimal("18300201210000")
    assert icici_facts["total_assets"].period_type == "instant"
    assert icici_facts["interest_income"].period_start == "2025-04-01"
    assert icici_facts["interest_income"].period_end == "2026-03-31"
    assert all(ev.flags.rights_model_transfer == "denied" for ev in icici.evidence_records)
    assert all(claim.support_status == "verified" for claim in icici.claims)
    assert "shareholders_equity" not in icici_facts
    assert "shareholders_equity" in icici.unverified_metrics
    assert icici.unverified_claims and icici.unverified_claims[0].support_status == "unverified"

    hdfc = ingest_edgar_snapshot("HDFCBANK", register=strict_reg)
    assert hdfc.issuer.cik == "0001144967"
    assert hdfc.issuer.ads_ticker == "HDB"
    assert hdfc.issuer.domestic_ticker == "HDFCBANK"
    assert hdfc.issuer.isin == "INE040A01034"
    assert hdfc.issuer.accounting_basis == "U.S. GAAP"
    hdfc_facts = {f.metric_id: f for f in hdfc.facts}
    assert hdfc_facts["interest_income"].normalized_value == Decimal("3360265000000.0")
    assert hdfc_facts["net_interest_income"].normalized_value == Decimal("1499769500000.0")
    assert hdfc_facts["net_profit"].normalized_value == Decimal("704793400000.0")
    assert hdfc_facts["eps_basic"].normalized_value == Decimal("45.89")
    assert hdfc_facts["eps_basic"].unit == "INR/share"
    # Must match spot balance sheet (As of March 31, 2026), NOT period average
    assert hdfc_facts["total_assets"].normalized_value == Decimal("52621193200000.0")
    assert hdfc_facts["total_deposits"].normalized_value == Decimal("31001717700000.0")
    assert hdfc_facts["total_assets"].period_type == "instant"


def test_edgar_point_in_time_no_future_leakage_and_tamper_rejection(tmp_path: Path) -> None:
    strict_reg = get_v2_public_register()
    # ICICI accepted 2026-07-20T10:30:35Z -> unavailable on 2026-07-19 or 10:00Z same day, available after acceptance
    with pytest.raises(SecEdgarError, match="unavailable_for_as_of_cutoff"):
        ingest_edgar_snapshot("ICICIBANK", as_of=date(2026, 7, 19), register=strict_reg)
    with pytest.raises(SecEdgarError, match="unavailable_for_as_of_cutoff"):
        ingest_edgar_snapshot("ICICIBANK", as_of=datetime(2026, 7, 20, 10, 0, tzinfo=timezone.utc), register=strict_reg)
    assert ingest_edgar_snapshot("ICICIBANK", as_of=datetime(2026, 7, 20, 10, 31, tzinfo=timezone.utc), register=strict_reg).accession_number == "0000950103-26-010820"
    assert ingest_edgar_snapshot("ICICIBANK", as_of=date(2026, 7, 21), register=strict_reg).accession_number == "0000950103-26-010820"

    # HDFC accepted 2026-07-29T10:06:24Z -> unavailable on 2026-07-25 or 10:00Z same day, available after acceptance
    with pytest.raises(SecEdgarError, match="unavailable_for_as_of_cutoff"):
        ingest_edgar_snapshot("HDFCBANK", as_of=date(2026, 7, 25), register=strict_reg)
    with pytest.raises(SecEdgarError, match="unavailable_for_as_of_cutoff"):
        ingest_edgar_snapshot("HDFCBANK", as_of=datetime(2026, 7, 29, 10, 0, tzinfo=timezone.utc), register=strict_reg)
    assert ingest_edgar_snapshot("HDFCBANK", as_of=datetime(2026, 7, 29, 10, 7, tzinfo=timezone.utc), register=strict_reg).accession_number == "0001193125-26-322004"
    assert ingest_edgar_snapshot("HDFCBANK", as_of=date(2026, 7, 30), register=strict_reg).accession_number == "0001193125-26-322004"

    # Tampered snapshot hash fails closed
    tampered_dir = tmp_path / "edgar_tampered"
    tampered_dir.mkdir()
    for fn in ("manifest.json", "icicibank_2026_20f_snapshot.json", "hdfcbank_2026_20f_snapshot.json"):
        (tampered_dir / fn).write_bytes((_FIXTURES_DIR / "edgar" / fn).read_bytes())
    (tampered_dir / "icicibank_2026_20f_snapshot.json").write_text('{"tampered": true}', encoding="utf-8")
    with pytest.raises(SecEdgarError, match="SHA-256 mismatch"):
        ingest_edgar_snapshot("ICICIBANK", snapshots_dir=tampered_dir, register=strict_reg)


def test_sec_user_agent_rate_limit_bounded_transport_and_strict_v2_defaults() -> None:
    with pytest.raises(SecEdgarError):
        validate_sec_user_agent("", require_real_contact=True)
    with pytest.raises(SecEdgarError):
        validate_sec_user_agent("VeriDesk demo@example.com", require_real_contact=True)
    assert validate_sec_user_agent("VeriDeskResearch team@veridesk.org", require_real_contact=True) == "VeriDeskResearch team@veridesk.org"

    # Live call without real User-Agent fails closed before network
    with pytest.raises(SecEdgarError, match="real contact"):
        fetch_latest_20f_exposure(symbol="ICICIBANK", user_agent="VeriDesk dev@example.com")

    # Rate limiter enforces >= 1.05s between requests
    sleeps: list[float] = []
    clock_vals = iter([10.0, 10.2, 11.25])
    limiter = SecRateLimiter(min_interval_s=1.05)
    assert limiter.wait_for_slot(sleep_fn=sleeps.append, clock_fn=lambda: next(clock_vals)) == 0.0
    waited = limiter.wait_for_slot(sleep_fn=sleeps.append, clock_fn=lambda: next(clock_vals))
    assert pytest.approx(waited, abs=1e-6) == 0.85
    assert len(sleeps) == 1

    # Bounded transport rejects non-SEC URLs, redirects, and oversized payloads
    with pytest.raises(SecEdgarError, match="non-SEC"):
        _bounded_sec_get(httpx.Client(), "https://evil.example.com/filing.htm", {})

    redir_client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(302, headers={"Location": "https://evil.example.com"})))
    with pytest.raises(SecEdgarError, match="redirect"):
        _bounded_sec_get(redir_client, "https://www.sec.gov/Archives/test.htm", {}, rate_limiter=SecRateLimiter(0.0))

    big_client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b"x" * (MAX_SEC_RESPONSE_BYTES + 1))))
    with pytest.raises(SecEdgarError, match="size cap"):
        _bounded_sec_get(big_client, "https://www.sec.gov/Archives/test.htm", {}, rate_limiter=SecRateLimiter(0.0))

    # Strict V2 register & Settings keep real AI transfer, URL fetch, market data, RBI/GDELT/FRED disabled
    v2_reg = get_v2_public_register()
    assert v2_reg.is_operation_permitted("sec_edgar", "model_transfer") is False
    assert v2_reg.is_destination_transfer_permitted("sec_edgar", "gemini_paid", real_ai_transfer_enabled=False) is False
    assert v2_reg.is_operation_permitted("nse_mcp_bhavcopy", "retrieval") is False
    assert v2_reg.is_operation_permitted("rbi_official", "retrieval") is False
    assert v2_reg.is_operation_permitted("gdelt_metadata", "retrieval") is False
    s = Settings(_env_file=None)
    assert s.enable_real_ai_transfer is False
    assert s.enable_url_fetch is False
    assert s.enable_real_market_data is False


def test_retention_removes_cached_outputs_and_invalidates_run(tmp_path: Path) -> None:
    with _setup_client(tmp_path) as client:
        rid = _create_fixture_run(client, "idem-m21-retention")
        client.app.state.register = _register_with_fixture_perms(storage="denied")
        assert client.get(f"/api/v1/runs/{rid}").status_code == 404
        assert client.get(f"/api/v1/runs/{rid}/export").status_code == 404
        with connect(client.app.state.db_path) as conn:
            for table in ("evidence", "claims", "arguments", "theses", "forecasts", "portfolios", "replay_inputs", "runs"):
                assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_manifest_metadata_and_coordinated_snapshot_tampering_fail_closed(tmp_path: Path) -> None:
    import hashlib

    base = _FIXTURES_DIR / "edgar"
    for filename in ("manifest.json", "icicibank_2026_20f_snapshot.json", "hdfcbank_2026_20f_snapshot.json"):
        (tmp_path / filename).write_bytes((base / filename).read_bytes())
    manifest_path = tmp_path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["filings"]["ICICIBANK"]["available_at"] = "2020-01-01T00:00:00+00:00"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(SecEdgarError, match="manifest SHA-256 mismatch"):
        ingest_edgar_snapshot("ICICIBANK", snapshots_dir=tmp_path, as_of=date(2020, 1, 2))
    snapshot = tmp_path / "icicibank_2026_20f_snapshot.json"
    snapshot.write_bytes(snapshot.read_bytes() + b"\n")
    manifest["filings"]["ICICIBANK"]["snapshot_sha256"] = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(SecEdgarError, match="manifest SHA-256 mismatch"):
        ingest_edgar_snapshot("ICICIBANK", snapshots_dir=tmp_path)


def test_default_repository_rejects_unregistered_storage(tmp_path: Path) -> None:
    run_migrations(tmp_path / "deny.db", _MIGRATIONS_DIR)
    repo = ResearchRepository(tmp_path / "deny.db")
    ev = EvidenceRecord(
        evidence_id="ev_unknown", source_id="unregistered", canonical_locator="fixture://unknown",
        passage_locator="p1", origin_cluster="c1", content_hash="a" * 64,
        observed_at=datetime.now(timezone.utc), available_at=datetime.now(timezone.utc),
        retrieved_at=datetime.now(timezone.utc), rights_version="v1", status="verified",
        reason="test", flags=EvidenceFlags(authentic=True, supported=True, relevant=True,
                                            injection_detected=False, rights_storage="allowed"),
    )
    with pytest.raises(SourceRightsError):
        repo.save_evidence(ev)


def test_readiness_requires_validated_snapshots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _setup_client(tmp_path) as client:
        assert client.get("/api/v1/readiness").json()["capabilities"]["filings"] is True
        import backend.app.api.routes as route_module
        monkeypatch.setattr(route_module, "ingest_edgar_snapshot", lambda *a, **kw: (_ for _ in ()).throw(SecEdgarError("missing")))
        assert client.get("/api/v1/readiness").json()["capabilities"]["filings"] is False


def test_display_only_policy_can_complete_run(tmp_path: Path) -> None:
    register = _register_with_fixture_perms(export="denied")
    with _setup_client(tmp_path, register=register) as client:
        rid = _create_fixture_run(client, "idem-display-only")
        assert client.get(f"/api/v1/runs/{rid}").status_code == 200
        assert client.get(f"/api/v1/runs/{rid}/export").status_code == 403


def test_stream_limit_stops_before_later_chunks_and_deadline_expires() -> None:
    class CountedStream(httpx.SyncByteStream):
        def __init__(self) -> None:
            self.reads = 0

        def __iter__(self):
            self.reads += 1
            yield b"a" * (MAX_SEC_RESPONSE_BYTES + 1)
            self.reads += 1
            yield b"later"

    stream = CountedStream()
    client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=stream)))
    with pytest.raises(SecEdgarError, match="size cap"):
        _bounded_sec_get(client, "https://www.sec.gov/Archives/test.htm", {},
                         rate_limiter=SecRateLimiter(0.0))
    assert stream.reads == 1
    with pytest.raises(SecEdgarError, match="deadline"):
        _bounded_sec_get(client, "https://www.sec.gov/Archives/test.htm", {},
                         rate_limiter=SecRateLimiter(0.0), deadline=time.monotonic() - 1.0)


def test_default_public_policy_rejects_real_session_before_dispatch(tmp_path: Path) -> None:
    class ZeroCallAdapter(MockModelAdapter):
        calls = 0

        def generate_structured(self, *args, **kwargs):
            self.calls += 1
            raise AssertionError("unauthorized provider dispatch")

    spy = ZeroCallAdapter()
    db_path = tmp_path / "public.db"
    app = create_app(settings=Settings(_env_file=None, database_path=str(db_path),
                                      demo_passcode="m21-pass", session_secret="m21-secret"),
                     db_path=db_path, fixtures_dir=_FIXTURES_DIR,
                     migrations_dir=_MIGRATIONS_DIR, adapter_override=spy)
    with TestClient(app) as client:
        assert client.get("/api/v1/readiness").json()["real_mode_available"] is False
        assert client.post("/api/v1/sessions", json={"passcode": "m21-pass", "mode": "real"}).status_code == 403
        assert spy.calls == 0


def test_targeted_purge_preserves_unrelated_runs(tmp_path: Path) -> None:
    base = get_default_register()
    reg = SourceRightsRegister(
        list(base.list_sources())
        + [
            SourceRightsEntry(
                source_id="short_ttl_src",
                provider="Short TTL Source",
                storage_ttl_seconds=60,
                permissions=SourcePermissions(
                    retrieval="allowed",
                    storage="allowed",
                    excerpts="allowed",
                    derived_output="allowed",
                    display="allowed",
                    export="allowed",
                ),
            )
        ]
    )
    with _setup_client(tmp_path, register=reg) as client:
        unrelated_run_id = _create_fixture_run(client, idem="idem-unrelated-keep")
        with connect(client.app.state.db_path) as conn:
            sess_row = conn.execute("SELECT session_id FROM runs WHERE run_id = ?;", (unrelated_run_id,)).fetchone()
            session_id = str(sess_row["session_id"])

        now = datetime.now(timezone.utc)
        repo = client.app.state.repo
        repo.upsert_source(
            source_id="short_ttl_src",
            provider="Short TTL Source",
            terms_version="v1",
            rights={},
            health="ok",
            checked_at=now,
        )
        short_ev = EvidenceRecord(
            evidence_id="ev_short_targeted",
            source_id="short_ttl_src",
            canonical_locator="https://www.sec.gov/short",
            passage_locator="p1",
            permitted_excerpt="short lived excerpt",
            origin_cluster="c_short",
            content_hash="b" * 64,
            observed_at=now,
            available_at=now,
            retrieved_at=now,
            rights_version="v1",
            status="verified",
            reason="test",
            flags=EvidenceFlags(authentic=True, supported=True, relevant=True, injection_detected=False, rights_storage="allowed"),
        )
        repo.save_evidence(short_ev, register=reg)
        from backend.app.schemas.evidence import ClaimRecord

        short_claim = ClaimRecord(
            claim_id="cl_short_targeted",
            entity_id="ICICIBANK",
            claim_type="filing_fact",
            proposition="Temporary SEC-sourced test claim",
            value=Decimal("100"),
            unit="INR",
            period="FY2026",
            basis="Indian GAAP",
            support_status="verified",
        )
        repo.save_claim(short_claim, evidence_ids=["ev_short_targeted"])

        from backend.app.schemas.runs import ResearchRun

        affected_run = ResearchRun(
            run_id="run_short_affected",
            session_id=session_id,
            company_ids=["ICICIBANK"],
            as_of=now.date(),
            data_mode="fixture",
            model_mode="mock",
            status="queued",
            stage="queued",
            model_id="mock",
            prompt_version="v1",
            policy_hash="a" * 64,
            snapshot_hash="b" * 64,
            feature_hash="c" * 64,
            portfolio_input_hash="d" * 64,
            created_at=now,
            idempotency_key="idem-affected-short",
        )
        repo.create_run(affected_run)
        repo.commit_validated_bundle(
            session_id=session_id,
            run_id="run_short_affected",
            terminal_status="completed",
            completed_at=now,
            run_claims=[{"claim_id": "cl_short_targeted", "admission_status": "admitted", "reason": "test"}],
        )

        # Revoke only short_ttl_src -> deletes affected run & its evidence/claim, preserves unrelated run
        client.app.state.register = SourceRightsRegister(
            [
                e.model_copy(update={"permissions": e.permissions.model_copy(update={"storage": "denied"})})
                if e.source_id == "short_ttl_src"
                else e
                for e in reg.list_sources()
            ]
        )
        purge_stats = repo.purge_expired_or_revoked_evidence(client.app.state.register)
        assert purge_stats["deleted_evidence"] == 1
        assert purge_stats["deleted_runs"] == 1
        assert client.get("/api/v1/runs/run_short_affected").status_code == 404
        assert client.get(f"/api/v1/runs/{unrelated_run_id}").status_code == 200
        assert client.get(f"/api/v1/runs/{unrelated_run_id}/export").status_code == 200


def test_missing_source_lineage_fails_closed(tmp_path: Path) -> None:
    with _setup_client(tmp_path) as client:
        rid = _create_fixture_run(client, idem="idem-missing-lineage")
        ev_id = client.get(f"/api/v1/runs/{rid}/evidence").json()["decisions"][0]["evidence_id"]
        with connect(client.app.state.db_path) as conn:
            sess_row = conn.execute("SELECT session_id FROM runs WHERE run_id = ?;", (rid,)).fetchone()
            session_id = str(sess_row["session_id"])
            with transaction(conn):
                conn.execute("DELETE FROM run_sources WHERE run_id = ?;", (rid,))

        with pytest.raises(MissingSourceLineageError):
            client.app.state.repo.enforce_run_rights(rid, session_id=session_id, operations=("display",))

        for path in (
            f"/api/v1/runs/{rid}",
            f"/api/v1/runs/{rid}/evidence",
            f"/api/v1/runs/{rid}/evidence/{ev_id}",
            f"/api/v1/runs/{rid}/export",
        ):
            res = client.get(path)
            assert res.status_code == 403
            assert res.json()["detail"]["code"] == "source_lineage_missing"


def test_zero_runtime_sec_requests_and_raw_row_tampering(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    strict_reg = get_v2_public_register()

    def _forbid_network(*args, **kwargs):
        raise AssertionError("Runtime SEC network request attempted")

    monkeypatch.setattr(httpx.Client, "get", _forbid_network)
    monkeypatch.setattr(httpx.Client, "send", _forbid_network)
    monkeypatch.setattr(httpx.Client, "stream", _forbid_network)
    icici = ingest_edgar_snapshot("ICICIBANK", register=strict_reg)
    hdfc = ingest_edgar_snapshot("HDFCBANK", register=strict_reg)
    assert len(icici.facts) == 8
    assert len(hdfc.facts) == 9

    with pytest.raises(SecEdgarError, match="offline-first runtime"):
        fetch_latest_20f_exposure(symbol="ICICIBANK", user_agent="VeriDeskResearch team@veridesk.org")

    # Verify row-level SHA-256 tamper detection fails closed even if manifest & file hashes are recomputed
    import hashlib
    import backend.app.sources.sec_edgar as sec_mod

    snap_dir = tmp_path / "row_tamper"
    snap_dir.mkdir()
    base = _FIXTURES_DIR / "edgar"
    for fn in ("manifest.json", "icicibank_2026_20f_snapshot.json", "hdfcbank_2026_20f_snapshot.json"):
        (snap_dir / fn).write_bytes((base / fn).read_bytes())
    snap_path = snap_dir / "icicibank_2026_20f_snapshot.json"
    snap_data = json.loads(snap_path.read_text(encoding="utf-8"))
    snap_data["reconciled_metrics"]["interest_income"]["detailed"]["raw_row"] = "TAMPERED ROW"
    snap_path.write_text(json.dumps(snap_data), encoding="utf-8")
    manifest_path = snap_dir / "manifest.json"
    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest_data["filings"]["ICICIBANK"]["snapshot_sha256"] = hashlib.sha256(snap_path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest_data), encoding="utf-8")
    monkeypatch.setattr(
        sec_mod,
        "TRUSTED_EDGAR_MANIFEST_SHA256",
        hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
    )
    with pytest.raises(SecEdgarError, match="Row provenance hash mismatch"):
        ingest_edgar_snapshot("ICICIBANK", snapshots_dir=snap_dir, register=strict_reg)


def test_shared_facts_referenced_across_runs(tmp_path: Path) -> None:
    db_path = tmp_path / "shared_facts.db"
    run_migrations(db_path, _MIGRATIONS_DIR)
    reg = get_v2_public_register()
    repo = ResearchRepository(db_path, register=reg)
    icici = ingest_edgar_snapshot("ICICIBANK", register=reg)
    now = datetime.now(timezone.utc)
    repo.upsert_source(
        source_id="sec_edgar",
        provider="U.S. SEC EDGAR",
        terms_version="2026-11-20",
        rights={},
        health="ok",
        checked_at=now,
    )
    ev = icici.evidence_records[0]
    claim = icici.claims[0]
    # Save twice from different runs -> evidence and claim rows are shared, not duplicated
    repo.save_evidence(ev, register=reg)
    repo.save_evidence(ev, register=reg)
    repo.save_claim(claim, evidence_ids=[ev.evidence_id])
    repo.save_claim(claim, evidence_ids=[ev.evidence_id])

    from backend.app.schemas.runs import ResearchRun

    with connect(db_path) as conn:
        with transaction(conn):
            conn.execute(
                "INSERT INTO sessions (session_id, mode, auth_token_hash, created_at, expires_at) VALUES (?, ?, ?, ?, ?);",
                ("sess_shared", "fixture", "hash_shared", now.isoformat(), (now + timedelta(hours=1)).isoformat()),
            )
    for idx in (1, 2):
        rid = f"run_shared_{idx}"
        repo.create_run(
            ResearchRun(
                run_id=rid,
                session_id="sess_shared",
                company_ids=["ICICIBANK"],
                as_of=now.date(),
                data_mode="fixture",
                model_mode="mock",
                status="queued",
                stage="queued",
                model_id="mock",
                prompt_version="v1",
                policy_hash="a" * 64,
                snapshot_hash="b" * 64,
                feature_hash="c" * 64,
                portfolio_input_hash="d" * 64,
                created_at=now,
                idempotency_key=f"idem-shared-{idx}",
            )
        )
        repo.commit_validated_bundle(
            session_id="sess_shared",
            run_id=rid,
            terminal_status="completed",
            completed_at=now,
            run_claims=[{"claim_id": claim.claim_id, "admission_status": "admitted", "reason": "verified_sec_fact"}],
        )

    with connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM evidence WHERE evidence_id = ?;", (ev.evidence_id,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM claims WHERE claim_id = ?;", (claim.claim_id,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM run_claims WHERE claim_id = ?;", (claim.claim_id,)).fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM run_sources WHERE source_id = 'sec_edgar';").fetchone()[0] == 2


def test_shock_child_cascade_purge_preserves_unrelated_runs(tmp_path: Path) -> None:
    """Revoking or expiring a parent run's source cascades deletion to descendant shock child runs."""
    with _setup_client(tmp_path) as client:
        parent_id = _create_fixture_run(client, idem="idem-parent-shock-cascade")
        shock_res = client.post(
            f"/api/v1/runs/{parent_id}/shocks",
            headers={"Idempotency-Key": "idem-child-shock-cascade"},
            json={"text": "Unverified rumor about supplier concentration.", "source_hint": "blog", "mode": "controlled"},
        )
        assert shock_res.status_code == 202
        child_id = shock_res.json()["run_id"]
        for _ in range(80):
            poll = client.get(f"/api/v1/runs/{child_id}")
            if poll.status_code == 200 and poll.json()["status"] in ("completed", "partial", "failed"):
                assert poll.json()["status"] == "completed"
                break
            time.sleep(0.05)
        else:
            raise AssertionError("Shock child run did not complete in time")

        with connect(client.app.state.db_path) as conn:
            assert conn.execute("SELECT COUNT(*) FROM shocks WHERE parent_run_id = ? AND child_run_id = ?;", (parent_id, child_id)).fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM runs WHERE run_id IN (?, ?);", (parent_id, child_id)).fetchone()[0] == 2

        # Revoke fictional_fixture storage -> purge removes parent AND descendant shock child
        client.app.state.register = _register_with_fixture_perms(storage="denied")
        stats = client.app.state.repo.purge_expired_or_revoked_evidence(client.app.state.register)
        assert stats["deleted_runs"] == 2
        assert client.get(f"/api/v1/runs/{parent_id}").status_code == 404
        assert client.get(f"/api/v1/runs/{child_id}").status_code == 404
        with connect(client.app.state.db_path) as conn:
            for tbl in ("runs", "shocks", "replay_inputs", "replay_manifests", "arguments", "theses", "forecasts", "portfolios"):
                assert conn.execute(f"SELECT COUNT(*) FROM {tbl};").fetchone()[0] == 0

    # Also verify targeted cascade purge leaves unrelated runs intact when a short-TTL parent expires
    base = get_default_register()
    reg = SourceRightsRegister(
        list(base.list_sources())
        + [
            SourceRightsEntry(
                source_id="short_ttl_cascade",
                provider="Short TTL Cascade",
                storage_ttl_seconds=60,
                permissions=SourcePermissions(
                    retrieval="allowed",
                    storage="allowed",
                    excerpts="allowed",
                    derived_output="allowed",
                    display="allowed",
                    export="allowed",
                ),
            )
        ]
    )
    with _setup_client(tmp_path / "targeted", register=reg) as client2:
        unrelated_id = _create_fixture_run(client2, idem="idem-unrelated-shock-keep")
        with connect(client2.app.state.db_path) as conn:
            sess_id = str(conn.execute("SELECT session_id FROM runs WHERE run_id = ?;", (unrelated_id,)).fetchone()["session_id"])

        now = datetime.now(timezone.utc)
        repo = client2.app.state.repo
        repo.upsert_source(
            source_id="short_ttl_cascade",
            provider="Short TTL Cascade",
            terms_version="v1",
            rights={},
            health="ok",
            checked_at=now,
        )
        from backend.app.schemas.runs import ResearchRun

        for rid, parent_ref, idem in (
            ("run_ttl_parent", None, "idem-ttl-parent"),
            ("run_ttl_child", "run_ttl_parent", "idem-ttl-child"),
        ):
            repo.create_run(
                ResearchRun(
                    run_id=rid,
                    parent_id=parent_ref,
                    session_id=sess_id,
                    company_ids=["FICT_IND_01"],
                    as_of=now.date(),
                    data_mode="fixture",
                    model_mode="mock",
                    status="queued",
                    stage="queued",
                    model_id="mock",
                    prompt_version="v1",
                    policy_hash="a" * 64,
                    snapshot_hash="b" * 64,
                    feature_hash="c" * 64,
                    portfolio_input_hash="d" * 64,
                    created_at=now,
                    idempotency_key=idem,
                )
            )
            with connect(client2.app.state.db_path) as conn, transaction(conn):
                conn.execute(
                    "INSERT OR IGNORE INTO run_sources (run_id, source_id) VALUES (?, ?);",
                    (rid, "short_ttl_cascade" if parent_ref is None else "fictional_fixture"),
                )
        with connect(client2.app.state.db_path) as conn, transaction(conn):
            conn.execute(
                "INSERT INTO shocks (shock_id, session_id, parent_run_id, child_run_id, item_hash, permitted_payload, source_hint, verification_attempts_json, classification, diff_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                ("shk_ttl_1", sess_id, "run_ttl_parent", "run_ttl_child", "e" * 64, "withheld", None, "[]", "unverified", '{"mode":"controlled","comparable":true}'),
            )

        res_purge = repo.purge_expired_or_revoked_evidence(
            SourceRightsRegister(
                [
                    e.model_copy(update={"permissions": e.permissions.model_copy(update={"storage": "denied"})})
                    if e.source_id == "short_ttl_cascade"
                    else e
                    for e in reg.list_sources()
                ]
            )
        )
        assert res_purge["deleted_runs"] == 2
        assert client2.get("/api/v1/runs/run_ttl_parent").status_code == 404
        assert client2.get("/api/v1/runs/run_ttl_child").status_code == 404
        assert client2.get(f"/api/v1/runs/{unrelated_id}").status_code == 200


def test_shared_claim_and_evidence_preserved_when_one_run_revoked(tmp_path: Path) -> None:
    """Purging one run backed by a revoked source preserves shared claims/evidence still used by another valid run."""
    db_path = tmp_path / "shared_preserve.db"
    run_migrations(db_path, _MIGRATIONS_DIR)
    base_reg = get_v2_public_register()
    reg = SourceRightsRegister(
        list(base_reg.list_sources())
        + [
            SourceRightsEntry(
                source_id="ephemeral_extra_src",
                provider="Ephemeral Extra Source",
                storage_ttl_seconds=300,
                permissions=SourcePermissions(
                    retrieval="allowed",
                    storage="allowed",
                    excerpts="allowed",
                    derived_output="allowed",
                    display="allowed",
                    export="allowed",
                ),
            )
        ]
    )
    repo = ResearchRepository(db_path, register=reg)
    icici = ingest_edgar_snapshot("ICICIBANK", register=reg)
    now = datetime.now(timezone.utc)
    repo.upsert_source(source_id="sec_edgar", provider="U.S. SEC EDGAR", terms_version="2026-11-20", rights={}, health="ok", checked_at=now)
    repo.upsert_source(source_id="ephemeral_extra_src", provider="Ephemeral Extra", terms_version="v1", rights={}, health="ok", checked_at=now)

    shared_ev = icici.evidence_records[0]
    shared_claim = icici.claims[0]
    repo.save_evidence(shared_ev, register=reg)
    repo.save_claim(shared_claim, evidence_ids=[shared_ev.evidence_id])

    extra_ev = EvidenceRecord(
        evidence_id="ev_ephemeral_only",
        source_id="ephemeral_extra_src",
        canonical_locator="fixture://ephemeral/1",
        passage_locator="p1",
        permitted_excerpt="temporary note",
        origin_cluster="c_eph",
        content_hash="f" * 64,
        observed_at=now,
        available_at=now,
        retrieved_at=now,
        rights_version="v1",
        status="verified",
        reason="test",
        flags=EvidenceFlags(authentic=True, supported=True, relevant=True, injection_detected=False, rights_storage="allowed"),
    )
    repo.save_evidence(extra_ev, register=reg)

    with connect(db_path) as conn, transaction(conn):
        conn.execute(
            "INSERT INTO sessions (session_id, mode, auth_token_hash, created_at, expires_at) VALUES (?, ?, ?, ?, ?);",
            ("sess_share", "fixture", "hash_share", now.isoformat(), (now + timedelta(hours=1)).isoformat()),
        )

    from backend.app.schemas.runs import ResearchRun

    for rid, idem in (("run_keep_shared", "idem-keep-sh"), ("run_purge_shared", "idem-purge-sh")):
        repo.create_run(
            ResearchRun(
                run_id=rid,
                session_id="sess_share",
                company_ids=["ICICIBANK"],
                as_of=now.date(),
                data_mode="fixture",
                model_mode="mock",
                status="queued",
                stage="queued",
                model_id="mock",
                prompt_version="v1",
                policy_hash="a" * 64,
                snapshot_hash="b" * 64,
                feature_hash="c" * 64,
                portfolio_input_hash="d" * 64,
                created_at=now,
                idempotency_key=idem,
            )
        )
        repo.commit_validated_bundle(
            session_id="sess_share",
            run_id=rid,
            terminal_status="completed",
            completed_at=now,
            run_claims=[{"claim_id": shared_claim.claim_id, "admission_status": "admitted", "reason": "verified_sec_fact"}],
        )
    with connect(db_path) as conn, transaction(conn):
        conn.execute("INSERT OR IGNORE INTO run_sources (run_id, source_id) VALUES (?, ?);", ("run_keep_shared", "sec_edgar"))
        conn.execute("INSERT OR IGNORE INTO run_sources (run_id, source_id) VALUES (?, ?);", ("run_purge_shared", "sec_edgar"))
        conn.execute("INSERT OR IGNORE INTO run_sources (run_id, source_id) VALUES (?, ?);", ("run_purge_shared", "ephemeral_extra_src"))

    # Revoke ONLY ephemeral_extra_src -> run_purge_shared & extra_ev deleted; run_keep_shared, shared_ev, shared_claim preserved
    revoked_reg = SourceRightsRegister(
        [
            e.model_copy(update={"permissions": e.permissions.model_copy(update={"storage": "denied"})})
            if e.source_id == "ephemeral_extra_src"
            else e
            for e in reg.list_sources()
        ]
    )
    purge_stats = repo.purge_expired_or_revoked_evidence(revoked_reg)
    assert purge_stats["deleted_runs"] == 1
    assert purge_stats["deleted_evidence"] == 1

    kept = repo.get_run_bundle("run_keep_shared", session_id="sess_share")
    assert kept["run"].run_id == "run_keep_shared"
    from backend.app.records.repository import RecordNotFoundError

    with pytest.raises(RecordNotFoundError):
        repo.get_run("run_purge_shared", session_id="sess_share")

    with connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM evidence WHERE evidence_id = ?;", (shared_ev.evidence_id,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM evidence WHERE evidence_id = ?;", (extra_ev.evidence_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM claims WHERE claim_id = ?;", (shared_claim.claim_id,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM run_claims WHERE claim_id = ?;", (shared_claim.claim_id,)).fetchone()[0] == 1


def test_active_job_ai_dispatch_denial_when_rights_revoked_mid_run(tmp_path: Path) -> None:
    """Revoking sec_edgar model_transfer before committee dispatch clears allowed_for_ai and yields 0 AI calls."""
    from backend.app.orchestration.real_pipeline import RealDataProviders, execute_real_research_run
    from backend.app.policy import InstitutionalPolicy
    from backend.app.records.hashing import canonical_hash
    from backend.app.schemas.runs import ResearchRun
    from backend.app.sources.gdelt import GdeltNarrativeSummary
    from backend.app.sources.import_csv import ImportedPriceBar
    from backend.app.sources.nse_mcp import NseHistoryBundle, SPLIT_ADJUSTED_BASIS
    from backend.app.sources.sec_edgar import SecFilingExtraction

    base = get_default_register()
    initial_entries = []
    for entry in base.list_sources():
        if entry.source_id == "sec_edgar":
            initial_entries.append(
                entry.model_copy(update={"permissions": entry.permissions.model_copy(update={"model_transfer": "allowed"})})
            )
        else:
            initial_entries.append(entry)
    initial_reg = SourceRightsRegister(initial_entries)
    revoked_reg = SourceRightsRegister(
        [
            e.model_copy(update={"permissions": e.permissions.model_copy(update={"model_transfer": "denied"})})
            if e.source_id == "sec_edgar"
            else e
            for e in initial_reg.list_sources()
        ]
    )
    reg_box = {"current": initial_reg}

    db_path = tmp_path / "mid_run_revoke.db"
    run_migrations(db_path, _MIGRATIONS_DIR)
    repo = ResearchRepository(db_path, register=initial_reg, register_provider=lambda: reg_box["current"])
    now = datetime(2026, 7, 25, 12, 0, tzinfo=timezone.utc)
    with connect(db_path) as conn, transaction(conn):
        conn.execute(
            "INSERT INTO sessions (session_id, mode, auth_token_hash, created_at, expires_at) VALUES (?, ?, ?, ?, ?);",
            ("sess_mid_revoke", "real", "hash_mid", now.isoformat(), (now + timedelta(hours=1)).isoformat()),
        )

    repo.create_run(
        ResearchRun(
            run_id="run_mid_revoke",
            session_id="sess_mid_revoke",
            company_ids=["ICICIBANK"],
            as_of=now.date(),
            data_mode="real",
            model_mode="live",
            status="queued",
            stage="queued",
            model_id="gemini-3.5-flash-lite",
            prompt_version="v1",
            policy_hash=InstitutionalPolicy().policy_hash,
            snapshot_hash="0" * 64,
            feature_hash="0" * 64,
            portfolio_input_hash="0" * 64,
            created_at=now,
            idempotency_key="idem-mid-revoke",
        ),
        manifest={"data_mode": "real", "requested_mode": "live", "explicit_as_of": True},
    )

    # Deterministic offline providers
    eq_bars, bm_bars = [], []
    start_d = date(2026, 1, 1)
    for idx in range(45):
        d = start_d + timedelta(days=idx)
        ts = datetime(d.year, d.month, d.day, 10, 0, tzinfo=timezone.utc)
        eq_val = Decimal("1200.00") + Decimal(idx)
        bm_val = Decimal("24000.00") + Decimal(idx)
        eq_bars.append(
            ImportedPriceBar(
                evidence_id=f"ev_nse_eq_{idx}",
                source_id="nse_mcp_bhavcopy",
                instrument_id="ICICIBANK",
                session_date=d,
                available_at=ts,
                retrieved_at=ts,
                close_paise=int(eq_val * 100),
                adjusted_close_decimal=eq_val,
                currency="INR",
                exchange="NSE",
                basis=SPLIT_ADJUSTED_BASIS,
                is_synthetic=True,
                canonical_locator="https://mcp.nseindia.in/bhavcopy/cm/mcp",
                passage_locator=f"synthetic:ICICIBANK:{d.isoformat()}",
                content_hash=canonical_hash({"i": idx}),
            )
        )
        bm_bars.append(
            ImportedPriceBar(
                evidence_id=f"ev_nse_bm_{idx}",
                source_id="nse_mcp_bhavcopy",
                instrument_id="NIFTY50",
                session_date=d,
                available_at=ts,
                retrieved_at=ts,
                close_paise=int(bm_val * 100),
                adjusted_close_decimal=bm_val,
                currency="INR",
                exchange="NSE",
                basis=SPLIT_ADJUSTED_BASIS,
                is_synthetic=True,
                canonical_locator="https://mcp.nseindia.in/bhavcopy/cm/mcp",
                passage_locator=f"synthetic:NIFTY50:{d.isoformat()}",
                content_hash=canonical_hash({"b": idx}),
            )
        )
    nse_bundle = NseHistoryBundle(
        symbol="ICICIBANK",
        benchmark_name="NIFTY 50",
        equity_bars=eq_bars,
        benchmark_bars=bm_bars,
        unadjusted_latest_close_paise=eq_bars[-1].close_paise,
        corporate_actions_count=0,
        adjustment_method_version="test_v1",
        ephemeral_only=True,
    )
    sec_ev = EvidenceRecord(
        evidence_id="ev_sec_mid_1",
        source_id="sec_edgar",
        company_id="ICICIBANK",
        canonical_locator="https://www.sec.gov/Archives/edgar/data/1103838/000095010326010820/dp249803_20f.htm",
        passage_locator="Form 20-F (2026-07-20)",
        permitted_excerpt="Consolidated net profit for FY2026.",
        origin_cluster="cluster_sec_icici",
        content_hash="a" * 64,
        observed_at=datetime(2026, 7, 20, 12, 0, tzinfo=timezone.utc),
        available_at=datetime(2026, 7, 20, 12, 0, tzinfo=timezone.utc),
        retrieved_at=datetime(2026, 7, 20, 12, 0, tzinfo=timezone.utc),
        rights_version="2026-11-20",
        status="verified",
        reason="test",
        flags=EvidenceFlags(
            authentic=True, supported=True, relevant=True, injection_detected=False,
            rights_retrieval="allowed", rights_storage="allowed", rights_display="allowed",
            rights_export="allowed", rights_model_transfer="allowed",
        ),
    )
    from backend.app.schemas.evidence import ClaimRecord

    sec_claim = ClaimRecord(
        claim_id="cl_sec_mid_1",
        entity_id="ICICIBANK",
        claim_type="filing_fact",
        proposition="ICICI Bank FY2026 net profit verified.",
        value=Decimal("542077028000"),
        unit="INR",
        period="FY2026",
        basis="Indian GAAP",
        support_status="verified",
    )
    sec_filing = SecFilingExtraction(
        symbol="ICICIBANK",
        cik="0001103838",
        form="20-F",
        accession_number="0000950103-26-010820",
        filing_date="2026-07-20",
        canonical_url=sec_ev.canonical_locator,
        evidence=sec_ev,
        claim=sec_claim,
    )

    def _fetch_gdelt_and_revoke(**kwargs: Any) -> GdeltNarrativeSummary:
        del kwargs
        # Revoke sec_edgar model_transfer mid-job BEFORE committee dispatch boundary at real_pipeline.py:578
        reg_box["current"] = revoked_reg
        return GdeltNarrativeSummary(
            status="unavailable",
            reason="offline_test",
            article_count=0,
            distinct_origin_clusters=0,
            clusters=[],
            attribution="GDELT",
        )

    class ZeroAiSpyAdapter(MockModelAdapter):
        provider_id = "gemini"
        model_mode = "live"
        model_id = "gemini-3.5-flash-lite"
        calls = 0

        def generate_structured(self, *args: Any, **kwargs: Any):
            self.calls += 1
            raise AssertionError("AI committee must NOT be dispatched after mid-run rights revocation")

    spy = ZeroAiSpyAdapter()
    settings = Settings(
        _env_file=None,
        database_path=str(db_path),
        data_mode="real",
        model_mode="live",
        enable_real_ai_transfer=True,
        gemini_destination="gemini_paid",
        gemini_model="gemini-3.5-flash-lite",
        gemini_api_key="dummy-offline-test",
    )
    execute_real_research_run(
        repo=repo,
        run_id="run_mid_revoke",
        session_id="sess_mid_revoke",
        company_id="ICICIBANK",
        as_of=now,
        model_mode="live",
        settings=settings,
        register=initial_reg,
        policy=InstitutionalPolicy(),
        adapter_override=spy,
        providers=RealDataProviders(
            fetch_nse=lambda **_: nse_bundle,
            fetch_sec=lambda **_: sec_filing,
            fetch_gdelt=_fetch_gdelt_and_revoke,
        ),
        deterministic_only=False,
    )
    assert spy.calls == 0
    bundle = repo.get_run_bundle("run_mid_revoke", session_id="sess_mid_revoke")
    assert bundle["arguments"] == []
    assert bundle["thesis"] is None
    assert bundle["usage"]["calls_dispatched"] == 0
    assert bundle["manifest"]["committee_calls"] == 0
    assert bundle["manifest"]["research_context_mode"] == "deterministic_only"


def test_edgar_lf_and_crlf_line_endings_preserve_integrity_and_restore_filings_claims(
    tmp_path: Path,
) -> None:
    """Verify LF (Linux/Git) and CRLF (Windows) checkouts match canonical pins while preserving tamper detection."""
    import hashlib

    edgar_dir = _FIXTURES_DIR / "edgar"
    lf_dir = tmp_path / "edgar_lf"
    crlf_dir = tmp_path / "edgar_crlf"
    lf_dir.mkdir()
    crlf_dir.mkdir()

    for fname in ("manifest.json", "icicibank_2026_20f_snapshot.json", "hdfcbank_2026_20f_snapshot.json"):
        raw = (edgar_dir / fname).read_bytes()
        assert b"\r\n" not in raw, f"Expected canonical LF bytes in repository fixture {fname}"
        lf_bytes = raw.replace(b"\r\n", b"\n")
        crlf_bytes = lf_bytes.replace(b"\n", b"\r\n")
        (lf_dir / fname).write_bytes(lf_bytes)
        (crlf_dir / fname).write_bytes(crlf_bytes)

    strict_reg = get_v2_public_register()
    lf_icici = ingest_edgar_snapshot("ICICIBANK", snapshots_dir=lf_dir, register=strict_reg)
    crlf_icici = ingest_edgar_snapshot("ICICIBANK", snapshots_dir=crlf_dir, register=strict_reg)
    lf_hdfc = ingest_edgar_snapshot("HDFCBANK", snapshots_dir=lf_dir, register=strict_reg)
    crlf_hdfc = ingest_edgar_snapshot("HDFCBANK", snapshots_dir=crlf_dir, register=strict_reg)

    assert lf_icici.snapshot_sha256 == crlf_icici.snapshot_sha256
    assert lf_hdfc.snapshot_sha256 == crlf_hdfc.snapshot_sha256
    assert lf_icici.facts == crlf_icici.facts
    assert lf_hdfc.facts == crlf_hdfc.facts

    # Verify non-EOL single-byte tamper still fails closed on LF fixtures
    bad_lf = tmp_path / "edgar_bad_lf"
    bad_lf.mkdir()
    for fname in ("manifest.json", "icicibank_2026_20f_snapshot.json", "hdfcbank_2026_20f_snapshot.json"):
        (bad_lf / fname).write_bytes((lf_dir / fname).read_bytes())
    target_snap = bad_lf / "icicibank_2026_20f_snapshot.json"
    target_snap.write_bytes(target_snap.read_bytes() + b" ")
    with pytest.raises(SecEdgarError, match="SHA-256 mismatch"):
        ingest_edgar_snapshot("ICICIBANK", snapshots_dir=bad_lf, register=strict_reg)

    # Restore filings & claims capabilities end-to-end against clean production-like readiness/filings/claims
    from fastapi.testclient import TestClient
    from backend.app.config import Settings
    from backend.app.main import create_app

    db_path = tmp_path / "edgar_restored.db"
    settings = Settings(
        _env_file=None,
        environment="production",
        data_mode="fixture",
        model_mode="mock",
        allow_real_mode=False,
        allow_guest_sessions=True,
        allow_guest_real_mode=False,
        secure_cookies=True,
        database_path=str(db_path),
        v2_session_secret="v2-edgar-restore-secret-0123456789abcdef",
        session_secret="v1-edgar-restore-secret-fedcba9876543210",
        trusted_origins=["https://veridesk-pitch-2026.onrender.com"],
    )
    app = create_app(settings=settings, db_path=db_path, fixtures_dir=_FIXTURES_DIR, migrations_dir=_MIGRATIONS_DIR)
    with TestClient(app, base_url="https://veridesk-pitch-2026.onrender.com") as client:
        rd = client.get("/api/v1/readiness")
        assert rd.status_code == 200
        caps = rd.json()["capabilities"]
        assert caps["filings"] is True
        assert caps["claims"] is True

        sess = client.post(
            "/api/v1/sessions",
            headers={"Origin": "https://veridesk-pitch-2026.onrender.com"},
            json={"guest": True, "mode": "fixture"},
        )
        assert sess.status_code == 201

        fil = client.get("/api/v1/filings")
        assert fil.status_code == 200
        by_id = {c["company_id"]: c for c in fil.json()["companies"]}
        assert len(by_id["ICICIBANK"]["verified_metrics"]) == 8
        assert len(by_id["HDFCBANK"]["verified_metrics"]) == 9

        cl = client.post(
            "/api/v1/claims/verify",
            headers={
                "Origin": "https://veridesk-pitch-2026.onrender.com",
                "Idempotency-Key": "edgar-lf-restore-claim-1",
            },
            json={
                "claim_text": "ICICI Bank FY2026 basic EPS was Rs. 75.89 per share under Indian GAAP.",
                "company_id": "ICICIBANK",
                "execution_mode": "offline",
            },
        )
        assert cl.status_code == 200
        assert cl.json()["verdict"] == "verified"

    from backend.app.sources.sec_edgar import TRUSTED_EDGAR_MANIFEST_SHA256

    assert hashlib.sha256((edgar_dir / "manifest.json").read_bytes()).hexdigest() == TRUSTED_EDGAR_MANIFEST_SHA256
