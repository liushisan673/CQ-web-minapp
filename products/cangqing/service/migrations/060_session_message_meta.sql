-- =====================================================================
-- 060_session_message_meta.sql — 消息展示元数据（docs/85 P2）
-- session_message.meta：JSON 文本，记录来源入口、发送者、群聊/单聊、附件等。
-- 历史消息默认 '{}'，前端按无元数据回退原有展示。
-- =====================================================================

BEGIN;

ALTER TABLE session_message ADD COLUMN IF NOT EXISTS meta TEXT NOT NULL DEFAULT '{}';

INSERT INTO schema_migrations (version) VALUES ('060')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
