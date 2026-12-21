-- 051_session_account.sql — 会话与渠道账号关联（docs/85 P2.5，SQLite）
BEGIN;

ALTER TABLE session ADD COLUMN account_id TEXT;
ALTER TABLE session ADD COLUMN chat_type TEXT NOT NULL DEFAULT '';

CREATE INDEX IF NOT EXISTS idx_session_account
    ON session (tenant_id, account_id);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('051');

COMMIT;
