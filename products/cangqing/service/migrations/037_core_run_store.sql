-- 037_core_run_store.sql — Core run/event/idempotency durable state (PostgreSQL)
BEGIN;

CREATE TABLE IF NOT EXISTS core_run (
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    request_json JSONB NOT NULL,
    status TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    started_at TIMESTAMPTZ,
    ended_at TIMESTAMPTZ,
    conversation_id TEXT,
    usage_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    audit_ids_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    error_json JSONB,
    approval_id TEXT,
    processed_approvals_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    resume_json JSONB,
    artifacts_json JSONB NOT NULL DEFAULT '[]'::jsonb,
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
    ts TIMESTAMPTZ NOT NULL,
    data_json JSONB NOT NULL,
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
    created_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, idempotency_key)
);

INSERT INTO schema_migrations (version) VALUES ('037')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
