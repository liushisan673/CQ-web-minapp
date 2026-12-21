-- 049_schedule_channel_target.sql — 定时任务结果推送目标（PostgreSQL）
BEGIN;

ALTER TABLE schedule ADD COLUMN IF NOT EXISTS target_channel TEXT;
ALTER TABLE schedule ADD COLUMN IF NOT EXISTS target_chat_id TEXT;
ALTER TABLE schedule ADD COLUMN IF NOT EXISTS target_account_id TEXT;

INSERT INTO schema_migrations (version) VALUES ('049')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
