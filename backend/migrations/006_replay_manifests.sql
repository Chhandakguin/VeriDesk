-- Independently pinned replay manifests for fail-closed zero-network replay verification (M2-4).
CREATE TABLE IF NOT EXISTS replay_manifests (
    replay_id TEXT PRIMARY KEY,
    record_kind TEXT NOT NULL CHECK (record_kind IN ('run', 'claim_verification')),
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    public_bundled_replay INTEGER NOT NULL DEFAULT 0,
    data_mode TEXT NOT NULL,
    execution_mode TEXT NOT NULL,
    source_ids_json TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    schema_hash TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    prompt_hash TEXT NOT NULL,
    model_id TEXT NOT NULL,
    provider_id TEXT NOT NULL,
    settings_hash TEXT NOT NULL,
    policy_hash TEXT NOT NULL,
    output_hash TEXT NOT NULL,
    original_executed_at TEXT NOT NULL,
    original_usage_json TEXT NOT NULL,
    pinned_payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_replay_manifests_session_kind
    ON replay_manifests (session_id, record_kind, created_at);
