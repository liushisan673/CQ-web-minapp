-- 032_channel_accounts.sql — 渠道多实例（SQLite；enabled 用 0/1）
BEGIN;

CREATE TABLE IF NOT EXISTS channel_account (
    id           TEXT PRIMARY KEY,
    channel_name TEXT NOT NULL,
    label        TEXT NOT NULL DEFAULT '',
    employee_id  TEXT NOT NULL DEFAULT '',
    owner_user_id TEXT,
    enabled      INTEGER NOT NULL DEFAULT 1,
    credentials  TEXT NOT NULL DEFAULT '{}',
    extra        TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_channel_account_type
    ON channel_account(channel_name, enabled);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('032');

COMMIT;
