-- =====================================================================
-- 060_session_message_meta.sql — 消息展示元数据（docs/85 P2，SQLite）
-- =====================================================================

BEGIN;

ALTER TABLE session_message ADD COLUMN meta TEXT NOT NULL DEFAULT '{}';

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('060');

COMMIT;
