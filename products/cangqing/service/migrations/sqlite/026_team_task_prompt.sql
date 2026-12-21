-- 026_team_task_prompt.sql — 动态子任务完整执行指令（SQLite）
BEGIN;

ALTER TABLE team_task ADD COLUMN prompt TEXT NOT NULL DEFAULT '';

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('026');

COMMIT;
