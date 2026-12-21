-- 025_team_parallel.sql — 多智能体并行编排：任务树与来源（SQLite）
BEGIN;

ALTER TABLE team_task ADD COLUMN parent_task_id TEXT;
ALTER TABLE team_task ADD COLUMN depth INTEGER NOT NULL DEFAULT 0;
ALTER TABLE team_task ADD COLUMN created_by TEXT NOT NULL DEFAULT 'planner';

CREATE INDEX IF NOT EXISTS idx_team_task_parent ON team_task(parent_task_id);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('025');

COMMIT;
