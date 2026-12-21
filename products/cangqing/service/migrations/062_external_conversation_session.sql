-- 062_external_conversation_session.sql — 外部渠道会话按对话（渠道+账号+chat_id）聚合（PostgreSQL）
-- 旧唯一键 (tenant, channel, chat_id, user_id, employee_id) 会把群聊不同发言人、
-- 同一外部会话在不同账号下拆成多个 session；改为：
--   - web 会话保持用户维度唯一；
--   - 外部渠道由应用层按 (tenant, channel, account_id, chat_id) 复用，并建查询索引。
BEGIN;

ALTER TABLE session DROP CONSTRAINT IF EXISTS session_tenant_chat_uq;

CREATE UNIQUE INDEX IF NOT EXISTS session_web_chat_user_uq
    ON session (tenant_id, channel, chat_id, user_id, employee_id)
    WHERE channel = 'web';

CREATE INDEX IF NOT EXISTS idx_session_conversation
    ON session (tenant_id, channel, COALESCE(account_id, ''), chat_id);

INSERT INTO schema_migrations (version) VALUES ('062')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
