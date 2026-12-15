-- Durable source lineage independent of evidence rows.
CREATE TABLE IF NOT EXISTS run_sources (
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    source_id TEXT NOT NULL,
    PRIMARY KEY (run_id, source_id)
);
