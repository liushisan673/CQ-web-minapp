-- 010_team_handoffs.sql — 团队任务交接（SQLite）
BEGIN;

CREATE TABLE IF NOT EXISTS team_handoff (
    id               TEXT PRIMARY KEY,
    run_id           TEXT NOT NULL REFERENCES team_run(id),
    from_task_id     TEXT NOT NULL REFERENCES team_task(id),
    to_task_id       TEXT NOT NULL REFERENCES team_task(id),
    from_employee_id TEXT NOT NULL,
    to_employee_id   TEXT NOT NULL,
    content          TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_team_handoff_run ON team_handoff (run_id, created_at);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('010');

COMMIT;
