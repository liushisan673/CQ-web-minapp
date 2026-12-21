-- 049_schedule_channel_target.sql — 定时任务结果推送目标（SQLite）
BEGIN;

ALTER TABLE schedule ADD COLUMN target_channel TEXT;
ALTER TABLE schedule ADD COLUMN target_chat_id TEXT;
ALTER TABLE schedule ADD COLUMN target_account_id TEXT;

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('049');

COMMIT;
