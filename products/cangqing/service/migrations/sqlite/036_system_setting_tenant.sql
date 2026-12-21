-- 036_system_setting_tenant.sql — 系统能力配置按租户隔离（SQLite）
BEGIN;

CREATE TABLE system_setting_036 (
    tenant_id TEXT NOT NULL DEFAULT 'default',
    key       TEXT NOT NULL,
    value     TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, key)
);

INSERT OR IGNORE INTO system_setting_036 (tenant_id, key, value, updated_at)
    SELECT 'default', key, value, updated_at FROM system_setting;

DROP TABLE system_setting;
ALTER TABLE system_setting_036 RENAME TO system_setting;

CREATE INDEX IF NOT EXISTS idx_system_setting_tenant ON system_setting (tenant_id, key);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('036');
COMMIT;
