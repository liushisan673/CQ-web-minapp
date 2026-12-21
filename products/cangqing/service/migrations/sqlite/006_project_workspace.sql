-- 006_project_workspace.sql — 项目制（SQLite）
BEGIN;

CREATE TABLE IF NOT EXISTS project (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    employee_id   TEXT NOT NULL REFERENCES employee(id),
    owner_id      TEXT NOT NULL,
    workspace_dir TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'active',
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS project_file (
    id            TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES project(id),
    path          TEXT NOT NULL,
    size          INTEGER NOT NULL DEFAULT 0,
    sha256        TEXT NOT NULL,
    content_type  TEXT NOT NULL DEFAULT 'application/octet-stream',
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (project_id, path)
);

CREATE TABLE IF NOT EXISTS session_message (
    id          TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL REFERENCES session(id),
    role        TEXT NOT NULL,
    content     TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

ALTER TABLE session ADD COLUMN project_id TEXT;
CREATE INDEX IF NOT EXISTS idx_session_project ON session (project_id);
CREATE INDEX IF NOT EXISTS idx_project_file_project ON project_file (project_id);
CREATE INDEX IF NOT EXISTS idx_session_message_session ON session_message (session_id, created_at);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('006');

COMMIT;
