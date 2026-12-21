-- 021_team_dag.sql — 团队 DAG/预算/并发（SQLite）
BEGIN;

ALTER TABLE team_task ADD COLUMN session_id TEXT;
ALTER TABLE team_task ADD COLUMN interrupt_json TEXT NOT NULL DEFAULT '';
ALTER TABLE team_run ADD COLUMN budget_tokens INTEGER NOT NULL DEFAULT 20000;
ALTER TABLE team_run ADD COLUMN used_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE team_run ADD COLUMN max_parallel INTEGER NOT NULL DEFAULT 2;

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('021');

COMMIT;
