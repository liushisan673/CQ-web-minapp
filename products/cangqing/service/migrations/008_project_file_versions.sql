-- 008_project_file_versions.sql — 文件覆盖前保留历史版本
BEGIN;

CREATE TABLE IF NOT EXISTS project_file_version (
    id            TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES project(id),
    path          TEXT NOT NULL,
    size          BIGINT NOT NULL DEFAULT 0,
    sha256        TEXT NOT NULL,
    content_type  TEXT NOT NULL DEFAULT 'application/octet-stream',
    storage_rel   TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_project_file_version_path
    ON project_file_version (project_id, path, created_at DESC);

INSERT INTO schema_migrations (version) VALUES ('008')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
