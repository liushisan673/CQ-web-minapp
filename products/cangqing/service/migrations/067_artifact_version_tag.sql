-- =====================================================================
-- 067_artifact_version_tag.sql — 版本标签（P3-1，PostgreSQL）
-- 唯一规则：同一文件身份（file_id）下标签名唯一，可指向该文件任一版本。
-- =====================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS artifact_version_tag (
    id              TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL DEFAULT 'default',
    project_id      TEXT NOT NULL,
    file_id         TEXT NOT NULL,
    version_id      TEXT NOT NULL,
    tag_name        TEXT NOT NULL,
    created_by      TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_artifact_version_tag_name
    ON artifact_version_tag (tenant_id, project_id, file_id, tag_name);
CREATE INDEX IF NOT EXISTS idx_artifact_version_tag_version
    ON artifact_version_tag (tenant_id, project_id, version_id);
CREATE INDEX IF NOT EXISTS idx_artifact_version_tag_file
    ON artifact_version_tag (tenant_id, project_id, file_id);

INSERT INTO schema_migrations (version) VALUES ('067')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
