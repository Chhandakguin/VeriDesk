-- Rights-cleared, server-only frozen inputs. Never exposed as raw API content.
CREATE TABLE IF NOT EXISTS replay_inputs (
    run_id TEXT PRIMARY KEY REFERENCES runs(run_id),
    payload_json TEXT NOT NULL
);
