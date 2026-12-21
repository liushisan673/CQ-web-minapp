-- 050_channel_account_auth.sql — 渠道账号形态与成员授权
BEGIN;

ALTER TABLE channel_account ADD COLUMN IF NOT EXISTS mode TEXT NOT NULL DEFAULT 'bot';
ALTER TABLE channel_account ADD COLUMN IF NOT EXISTS visibility TEXT NOT NULL DEFAULT 'private';

CREATE TABLE IF NOT EXISTS channel_account_member (
    id          TEXT PRIMARY KEY,
    account_id  TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    role        TEXT NOT NULL DEFAULT 'member',
    granted_by  TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    tenant_id   TEXT NOT NULL DEFAULT 'default'
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_channel_account_member
    ON channel_account_member (tenant_id, account_id, user_id);
CREATE INDEX IF NOT EXISTS idx_channel_account_member_user
    ON channel_account_member (tenant_id, user_id);

INSERT INTO schema_migrations (version) VALUES ('050')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
