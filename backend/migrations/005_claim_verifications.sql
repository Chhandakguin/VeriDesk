-- Persisted bounded claim verifications for idempotent polling and session isolation (M2-3).
CREATE TABLE IF NOT EXISTS claim_verifications (
    verification_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    idempotency_key TEXT NOT NULL,
    request_body_hash TEXT NOT NULL,
    company_id TEXT,
    status TEXT NOT NULL,
    requested_mode TEXT NOT NULL,
    actual_mode TEXT,
    data_mode TEXT NOT NULL,
    verdict TEXT,
    source_ids_json TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (session_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_claim_verifications_session_created
    ON claim_verifications (session_id, created_at);
