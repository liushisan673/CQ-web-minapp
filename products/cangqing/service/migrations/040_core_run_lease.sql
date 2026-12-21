-- 040_core_run_lease.sql — Core 执行实例租约与跨实例取消信号（PostgreSQL）
BEGIN;

CREATE TABLE IF NOT EXISTS core_run_lease (
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    owner_instance TEXT NOT NULL,
    heartbeat_at TIMESTAMPTZ NOT NULL,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    cancel_reason TEXT,
    PRIMARY KEY (tenant_id, run_id)
);

CREATE INDEX IF NOT EXISTS idx_core_run_lease_heartbeat
    ON core_run_lease (heartbeat_at);

INSERT INTO schema_migrations (version) VALUES ('040')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
