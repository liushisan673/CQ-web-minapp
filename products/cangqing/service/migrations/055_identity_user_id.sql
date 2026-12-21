-- 055_identity_user_id.sql — 身份映射统一到 auth_user.user_id（PostgreSQL，P3）
BEGIN;

ALTER TABLE auth_identity ADD COLUMN IF NOT EXISTS user_id TEXT NOT NULL DEFAULT '';

CREATE INDEX IF NOT EXISTS idx_auth_identity_tenant_user
    ON auth_identity (tenant_id, user_id);

INSERT INTO schema_migrations (version) VALUES ('055')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
