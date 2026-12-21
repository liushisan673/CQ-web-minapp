-- 024_schedules.sql — 定时任务（PostgreSQL）
BEGIN;

CREATE TABLE IF NOT EXISTS schedule (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    project_id    TEXT NOT NULL REFERENCES project(id),
    employee_id   TEXT REFERENCES employee(id),
    prompt        TEXT NOT NULL,
    cron          TEXT NOT NULL,
    timezone      TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    enabled       INTEGER NOT NULL DEFAULT 1,
    session_id    TEXT,
    next_run_at   TEXT,
    last_run_at   TEXT,
    last_status   TEXT,
    last_error    TEXT,
    created_by    TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schedule_run (
    id           TEXT PRIMARY KEY,
    schedule_id  TEXT NOT NULL REFERENCES schedule(id) ON DELETE CASCADE,
    session_id   TEXT,
    status       TEXT NOT NULL,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    error        TEXT
);

CREATE TABLE IF NOT EXISTS scheduler_lease (
    id          TEXT PRIMARY KEY,
    owner       TEXT NOT NULL,
    expires_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_schedule_due ON schedule(enabled, next_run_at);
CREATE INDEX IF NOT EXISTS idx_schedule_run_schedule ON schedule_run(schedule_id, started_at);

INSERT INTO schema_migrations (version) VALUES ('024')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
