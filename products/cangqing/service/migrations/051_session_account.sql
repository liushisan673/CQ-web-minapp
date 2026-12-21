-- =====================================================================
-- 051_session_account.sql — 会话与渠道账号关联（docs/85 P2.5）
-- session.account_id：企微入站时写入来源账号，供「按账号成员可见」过滤；
-- session.chat_type：single / group，会话页展示用。
-- =====================================================================

BEGIN;

ALTER TABLE session ADD COLUMN IF NOT EXISTS account_id TEXT;
ALTER TABLE session ADD COLUMN IF NOT EXISTS chat_type TEXT NOT NULL DEFAULT '';

CREATE INDEX IF NOT EXISTS idx_session_account ON session (tenant_id, account_id);

INSERT INTO schema_migrations (version) VALUES ('051')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
