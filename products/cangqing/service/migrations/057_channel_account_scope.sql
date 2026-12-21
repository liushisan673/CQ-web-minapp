-- 057_channel_account_scope.sql — 渠道账号三级作用域与统一授权（PostgreSQL）
BEGIN;

ALTER TABLE channel_account ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT 'personal';
ALTER TABLE channel_account ADD COLUMN IF NOT EXISTS department_id TEXT NOT NULL DEFAULT '';
ALTER TABLE channel_account ADD COLUMN IF NOT EXISTS unauth_reply TEXT NOT NULL DEFAULT '';

-- 兼容回填：旧自建应用 → 公司级；旧机器人 → 个人级（默认值即 personal）。
UPDATE channel_account SET scope = 'company' WHERE mode = 'app' AND scope <> 'company';
UPDATE channel_account SET scope = 'personal' WHERE mode = 'bot' AND scope NOT IN ('company', 'department');

CREATE TABLE IF NOT EXISTS channel_account_grant (
    id             TEXT PRIMARY KEY,
    tenant_id      TEXT NOT NULL DEFAULT 'default',
    account_id     TEXT NOT NULL,
    principal_type TEXT NOT NULL DEFAULT 'user',
    principal_id   TEXT NOT NULL,
    role           TEXT NOT NULL DEFAULT 'use',
    granted_by     TEXT,
    created_at     TIMESTAMPTZ NOT NULL,
    updated_at     TIMESTAMPTZ NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_channel_account_grant
    ON channel_account_grant (tenant_id, account_id, principal_type, principal_id);
CREATE INDEX IF NOT EXISTS idx_channel_account_grant_account
    ON channel_account_grant (tenant_id, account_id);
CREATE INDEX IF NOT EXISTS idx_channel_account_grant_principal
    ON channel_account_grant (tenant_id, principal_type, principal_id);

ALTER TABLE user_department ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'manual';

INSERT INTO schema_migrations (version) VALUES ('057')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
