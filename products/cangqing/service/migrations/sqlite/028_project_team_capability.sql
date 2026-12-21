-- 028_project_team_capability.sql — 项目预置团队增加能力描述（SQLite）
BEGIN;

ALTER TABLE project_team ADD COLUMN capability TEXT NOT NULL DEFAULT '';

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('028');

COMMIT;
