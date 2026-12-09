-- PromptWaves 2026 — Initial SQLite Schema v1 (ARCHITECTURE.md §11, specs/DATABASE.md)
-- Safe for repeated execution via IF NOT EXISTS.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    auth_token_hash TEXT NOT NULL,
    mode TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
    source_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    terms_version TEXT NOT NULL,
    rights_json TEXT NOT NULL,
    health TEXT NOT NULL,
    checked_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS companies (
    company_id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    isin TEXT NOT NULL,
    exchange TEXT NOT NULL,
    sector TEXT NOT NULL,
    sector_evidence_id TEXT
);

CREATE TABLE IF NOT EXISTS evidence (
    evidence_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(source_id),
    company_id TEXT,
    canonical_locator TEXT NOT NULL,
    passage_locator TEXT NOT NULL,
    permitted_excerpt TEXT,
    origin_cluster TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    published_at TEXT,
    available_at TEXT NOT NULL,
    retrieved_at TEXT NOT NULL,
    rights_version TEXT NOT NULL,
    status TEXT NOT NULL,
    reason TEXT NOT NULL,
    flags_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS claims (
    claim_id TEXT PRIMARY KEY,
    entity_id TEXT NOT NULL,
    type TEXT NOT NULL,
    proposition TEXT NOT NULL,
    value TEXT,
    unit TEXT,
    period TEXT,
    basis TEXT,
    support_status TEXT NOT NULL,
    formula_version TEXT,
    operand_ids_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS claim_evidence (
    claim_id TEXT NOT NULL REFERENCES claims(claim_id),
    evidence_id TEXT NOT NULL REFERENCES evidence(evidence_id),
    PRIMARY KEY (claim_id, evidence_id)
);

CREATE TABLE IF NOT EXISTS prices (
    price_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    instrument_id TEXT NOT NULL,
    session_date TEXT NOT NULL,
    available_at TEXT NOT NULL,
    retrieved_at TEXT NOT NULL,
    close_paise INTEGER NOT NULL,
    adjusted_close_decimal TEXT NOT NULL,
    basis TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    UNIQUE (source_id, instrument_id, session_date, basis)
);

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    parent_id TEXT REFERENCES runs(run_id),
    company_ids_json TEXT NOT NULL,
    as_of TEXT NOT NULL,
    data_mode TEXT NOT NULL,
    model_mode TEXT NOT NULL,
    status TEXT NOT NULL,
    stage TEXT NOT NULL,
    model_id TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    policy_hash TEXT NOT NULL,
    snapshot_hash TEXT NOT NULL,
    feature_hash TEXT NOT NULL,
    portfolio_input_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    manifest_json TEXT,
    error_json TEXT,
    usage_json TEXT,
    idempotency_key TEXT NOT NULL,
    UNIQUE (session_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS run_claims (
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    claim_id TEXT NOT NULL REFERENCES claims(claim_id),
    admission_status TEXT NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY (run_id, claim_id)
);

CREATE TABLE IF NOT EXISTS arguments (
    argument_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    role TEXT NOT NULL,
    phase TEXT NOT NULL,
    target_argument_id TEXT,
    validated_payload_json TEXT NOT NULL,
    status TEXT NOT NULL,
    UNIQUE (run_id, role, phase)
);

CREATE TABLE IF NOT EXISTS theses (
    thesis_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL UNIQUE REFERENCES runs(run_id),
    validated_payload_json TEXT NOT NULL,
    selected_forecast_id TEXT,
    status TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS forecasts (
    forecast_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    company_id TEXT NOT NULL,
    event TEXT NOT NULL,
    benchmark_id TEXT,
    basis TEXT NOT NULL,
    reference_date TEXT NOT NULL,
    start_date TEXT,
    target_date TEXT,
    committed_at TEXT,
    p TEXT,
    k INTEGER NOT NULL,
    n INTEGER NOT NULL,
    method_version TEXT NOT NULL,
    sample_range TEXT NOT NULL,
    rationale_ids_json TEXT NOT NULL,
    status TEXT NOT NULL,
    abstain_reason TEXT
);

CREATE TABLE IF NOT EXISTS resolutions (
    resolution_id TEXT PRIMARY KEY,
    forecast_id TEXT NOT NULL UNIQUE REFERENCES forecasts(forecast_id),
    resolved_at TEXT NOT NULL,
    realized_return TEXT NOT NULL,
    benchmark_return TEXT,
    outcome INTEGER NOT NULL CHECK (outcome IN (0, 1)),
    evidence_ids_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS portfolios (
    portfolio_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL UNIQUE REFERENCES runs(run_id),
    prior_portfolio_id TEXT,
    cash_paise INTEGER NOT NULL,
    nav_paise INTEGER NOT NULL,
    peak_paise INTEGER NOT NULL,
    drawdown TEXT NOT NULL,
    risk_state TEXT NOT NULL,
    fees_paise INTEGER NOT NULL,
    policy_hash TEXT NOT NULL,
    positions_hash TEXT NOT NULL,
    constraints_json TEXT NOT NULL,
    stress_json TEXT NOT NULL,
    breaches_json TEXT NOT NULL,
    valuation_at TEXT NOT NULL,
    data_mode TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS positions (
    portfolio_id TEXT NOT NULL REFERENCES portfolios(portfolio_id),
    company_id TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    price_paise INTEGER NOT NULL,
    price_evidence_id TEXT NOT NULL,
    sector TEXT NOT NULL,
    market_value_paise INTEGER NOT NULL,
    PRIMARY KEY (portfolio_id, company_id)
);

CREATE TABLE IF NOT EXISTS paper_trades (
    trade_id TEXT PRIMARY KEY,
    portfolio_lineage_id TEXT NOT NULL,
    originating_run_id TEXT NOT NULL,
    company_id TEXT NOT NULL,
    side TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    status TEXT NOT NULL,
    eligible_at TEXT NOT NULL,
    filled_at TEXT,
    fill_price_paise INTEGER,
    fee_paise INTEGER,
    price_evidence_id TEXT
);

CREATE TABLE IF NOT EXISTS shocks (
    shock_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    parent_run_id TEXT NOT NULL REFERENCES runs(run_id),
    child_run_id TEXT NOT NULL UNIQUE REFERENCES runs(run_id),
    item_hash TEXT NOT NULL,
    permitted_payload TEXT NOT NULL,
    source_hint TEXT,
    verification_attempts_json TEXT NOT NULL,
    classification TEXT NOT NULL,
    diff_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stage_events (
    event_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    sequence INTEGER NOT NULL,
    stage TEXT NOT NULL,
    status TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    sanitized_message TEXT NOT NULL,
    UNIQUE (run_id, sequence)
);

CREATE TABLE IF NOT EXISTS budget_ledger (
    call_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    model_id TEXT NOT NULL,
    reserved_usd TEXT NOT NULL,
    actual_usd TEXT,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evaluations (
    evaluation_id TEXT PRIMARY KEY,
    test_id TEXT NOT NULL,
    fixture_id TEXT NOT NULL,
    version TEXT NOT NULL,
    as_of TEXT NOT NULL,
    expected_json TEXT NOT NULL,
    actual_json TEXT NOT NULL,
    status TEXT NOT NULL,
    duration_ms INTEGER NOT NULL,
    cost TEXT NOT NULL,
    limitations TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_runs_session_created ON runs(session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_runs_parent ON runs(parent_id);
CREATE INDEX IF NOT EXISTS idx_evidence_source_hash ON evidence(source_id, content_hash);
CREATE INDEX IF NOT EXISTS idx_evidence_company_available ON evidence(company_id, available_at);
CREATE INDEX IF NOT EXISTS idx_prices_instrument_date ON prices(instrument_id, session_date);
CREATE INDEX IF NOT EXISTS idx_stage_events_run_seq ON stage_events(run_id, sequence);
