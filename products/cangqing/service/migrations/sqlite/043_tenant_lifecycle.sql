-- 043_tenant_lifecycle.sql — 租户注册表与生命周期（SQLite，docs/66 B1）
BEGIN;

CREATE TABLE IF NOT EXISTS tenant (
    tenant_id        TEXT PRIMARY KEY,
    name             TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'active',
    plan             TEXT NOT NULL DEFAULT 'standard',
    data_plane       TEXT NOT NULL DEFAULT 'shared',
    note             TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    suspended_at     TEXT,
    deleted_at       TEXT,
    retention_until  TEXT
);

CREATE INDEX IF NOT EXISTS idx_tenant_status ON tenant (status, created_at);

INSERT OR IGNORE INTO tenant
    (tenant_id, name, status, plan, data_plane, created_at, updated_at)
VALUES ('default', '默认租户', 'active', 'standard', 'shared',
        datetime('now'), datetime('now'));

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('043');

COMMIT;
