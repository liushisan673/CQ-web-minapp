-- 008_project_file_versions.sql — 文件历史版本（SQLite）
BEGIN;

CREATE TABLE IF NOT EXISTS project_file_version (
    id            TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES project(id),
    path          TEXT NOT NULL,
    size          INTEGER NOT NULL DEFAULT 0,
    sha256        TEXT NOT NULL,
    content_type  TEXT NOT NULL DEFAULT 'application/octet-stream',
    storage_rel   TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_project_file_version_path
    ON project_file_version (project_id, path, created_at DESC);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('008');

COMMIT;
