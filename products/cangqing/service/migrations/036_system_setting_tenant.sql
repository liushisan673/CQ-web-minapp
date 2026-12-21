-- 036_system_setting_tenant.sql — 系统能力配置按租户隔离（PostgreSQL）
BEGIN;

ALTER TABLE system_setting ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE system_setting DROP CONSTRAINT IF EXISTS system_setting_pkey;
ALTER TABLE system_setting ADD CONSTRAINT system_setting_pkey PRIMARY KEY (tenant_id, key);
CREATE INDEX IF NOT EXISTS idx_system_setting_tenant ON system_setting (tenant_id, key);

INSERT INTO schema_migrations (version) VALUES ('036')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
