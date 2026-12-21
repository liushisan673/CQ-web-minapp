-- 031_user_identity.sql — 统一用户身份：控制台账号 + 外部渠道身份映射
BEGIN;

CREATE TABLE IF NOT EXISTS app_user (
    id           TEXT PRIMARY KEY,
    display_name TEXT NOT NULL DEFAULT '',
    dept         TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'active',
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS channel_identity (
    channel          TEXT NOT NULL,
    external_user_id TEXT NOT NULL,
    user_id          TEXT NOT NULL,
    display_name     TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    PRIMARY KEY (channel, external_user_id)
);

CREATE INDEX IF NOT EXISTS idx_channel_identity_user
    ON channel_identity(user_id);

INSERT INTO schema_migrations (version) VALUES ('031')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
