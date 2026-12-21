-- 028_project_team_capability.sql — 项目预置团队增加能力描述，供主智能体决定何时调用专员
BEGIN;

ALTER TABLE project_team ADD COLUMN capability TEXT NOT NULL DEFAULT '';

INSERT INTO schema_migrations (version) VALUES ('028')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
