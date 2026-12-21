-- 026_team_task_prompt.sql — 动态子任务完整执行指令（PostgreSQL）
BEGIN;

ALTER TABLE team_task ADD COLUMN IF NOT EXISTS prompt TEXT NOT NULL DEFAULT '';

INSERT INTO schema_migrations (version) VALUES ('026')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
