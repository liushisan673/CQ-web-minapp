-- 038_auth_user.sql — 租户控制台用户目录（SQLite）
BEGIN;

CREATE TABLE IF NOT EXISTS auth_user (
    tenant_id TEXT NOT NULL DEFAULT 'default',
    username TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('admin', 'member')),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, username)
);

CREATE INDEX IF NOT EXISTS idx_auth_user_tenant_status
    ON auth_user (tenant_id, status);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('038');
COMMIT;
