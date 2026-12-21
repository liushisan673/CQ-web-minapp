-- 043_tenant_lifecycle.sql — 租户注册表与生命周期（PostgreSQL，docs/66 B1）
BEGIN;

CREATE TABLE IF NOT EXISTS tenant (
    tenant_id        TEXT PRIMARY KEY,
    name             TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'active',   -- active | suspended | deleted
    plan             TEXT NOT NULL DEFAULT 'standard',
    data_plane       TEXT NOT NULL DEFAULT 'shared',   -- shared | dedicated
    note             TEXT NOT NULL DEFAULT '',
    created_at       TIMESTAMPTZ NOT NULL,
    updated_at       TIMESTAMPTZ NOT NULL,
    suspended_at     TIMESTAMPTZ,
    deleted_at       TIMESTAMPTZ,
    retention_until  TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_tenant_status ON tenant (status, created_at);

-- default 是旧数据兼容租户；不存在时补登记，已有则保留原状态。
INSERT INTO tenant (tenant_id, name, status, plan, data_plane, created_at, updated_at)
VALUES ('default', '默认租户', 'active', 'standard', 'shared', now(), now())
ON CONFLICT (tenant_id) DO NOTHING;

INSERT INTO schema_migrations (version) VALUES ('043')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
