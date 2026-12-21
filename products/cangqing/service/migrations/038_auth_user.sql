-- 038_auth_user.sql — 租户控制台用户目录（PostgreSQL）
BEGIN;

CREATE TABLE IF NOT EXISTS auth_user (
    tenant_id TEXT NOT NULL,
    username TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    status TEXT NOT NULL DEFAULT 'active',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, username),
    CONSTRAINT ck_auth_user_role CHECK (role IN ('admin', 'member')),
    CONSTRAINT ck_auth_user_status CHECK (status IN ('active', 'disabled'))
);

CREATE INDEX IF NOT EXISTS idx_auth_user_tenant_status
    ON auth_user (tenant_id, status);

INSERT INTO schema_migrations (version) VALUES ('038')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
