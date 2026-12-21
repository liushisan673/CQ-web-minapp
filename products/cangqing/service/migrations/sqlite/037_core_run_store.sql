-- 037_core_run_store.sql — Core run/event/idempotency durable state (SQLite)
BEGIN;

CREATE TABLE IF NOT EXISTS core_run (
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    request_json TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    ended_at TEXT,
    conversation_id TEXT,
    usage_json TEXT NOT NULL DEFAULT '{}',
    audit_ids_json TEXT NOT NULL DEFAULT '[]',
    error_json TEXT,
    approval_id TEXT,
    processed_approvals_json TEXT NOT NULL DEFAULT '[]',
    resume_json TEXT,
    artifacts_json TEXT NOT NULL DEFAULT '[]',
    last_seq INTEGER NOT NULL DEFAULT -1,
    PRIMARY KEY (tenant_id, run_id)
);
CREATE INDEX IF NOT EXISTS idx_core_run_conversation
    ON core_run (tenant_id, conversation_id, created_at);
CREATE INDEX IF NOT EXISTS idx_core_run_status
    ON core_run (status, created_at);

CREATE TABLE IF NOT EXISTS core_run_event (
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    event_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    ts TEXT NOT NULL,
    data_json TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_core_run_event_tenant
    ON core_run_event (tenant_id, run_id, seq);

CREATE TABLE IF NOT EXISTS core_idempotency (
    tenant_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    run_id TEXT NOT NULL,
    approval_id TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, idempotency_key)
);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('037');
COMMIT;
