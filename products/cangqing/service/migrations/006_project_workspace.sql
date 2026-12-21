-- 006_project_workspace.sql — 项目制：项目、服务器工作区、项目文件、会话消息
BEGIN;

CREATE TABLE IF NOT EXISTS project (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    employee_id   TEXT NOT NULL REFERENCES employee(id),
    owner_id      TEXT NOT NULL,
    workspace_dir TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'active',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS project_file (
    id            TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES project(id),
    path          TEXT NOT NULL,
    size          BIGINT NOT NULL DEFAULT 0,
    sha256        TEXT NOT NULL,
    content_type  TEXT NOT NULL DEFAULT 'application/octet-stream',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, path)
);

CREATE TABLE IF NOT EXISTS session_message (
    id          TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL REFERENCES session(id),
    role        TEXT NOT NULL,
    content     TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE session ADD COLUMN IF NOT EXISTS project_id TEXT;
CREATE INDEX IF NOT EXISTS idx_session_project ON session (project_id);
CREATE INDEX IF NOT EXISTS idx_project_file_project ON project_file (project_id);
CREATE INDEX IF NOT EXISTS idx_session_message_session ON session_message (session_id, created_at);

INSERT INTO schema_migrations (version) VALUES ('006')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
