-- 022_project_team.sql — 项目预置团队
BEGIN;

CREATE TABLE IF NOT EXISTS project_team (
    project_id TEXT NOT NULL,
    employee_id TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'specialist',
    created_at TEXT NOT NULL,
    PRIMARY KEY (project_id, employee_id)
);

INSERT INTO schema_migrations (version) VALUES ('022')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
