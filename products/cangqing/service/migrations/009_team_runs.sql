-- 009_team_runs.sql — 单项目团队智能体：一次团队任务 + 子任务
BEGIN;

CREATE TABLE IF NOT EXISTS team_run (
    id             TEXT PRIMARY KEY,
    project_id     TEXT NOT NULL REFERENCES project(id),
    session_id     TEXT,
    user_text      TEXT NOT NULL,
    supervisor_id  TEXT NOT NULL,
    specialist_ids TEXT NOT NULL DEFAULT '[]',
    status         TEXT NOT NULL DEFAULT 'running',
    result         TEXT NOT NULL DEFAULT '',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS team_task (
    id           TEXT PRIMARY KEY,
    run_id       TEXT NOT NULL REFERENCES team_run(id),
    title        TEXT NOT NULL,
    role         TEXT NOT NULL,
    employee_id  TEXT NOT NULL,
    depends_on   TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'pending',
    result       TEXT NOT NULL DEFAULT '',
    position     INTEGER NOT NULL DEFAULT 0,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_team_run_project ON team_run (project_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_team_task_run ON team_task (run_id, position);

INSERT INTO schema_migrations (version) VALUES ('009')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
