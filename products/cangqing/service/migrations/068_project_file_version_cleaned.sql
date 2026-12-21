-- =====================================================================
-- 068_project_file_version_cleaned.sql — 历史版本内容过期清理标记（PostgreSQL）
-- cleaned=1：超过保留期，版本行保留用于前端提示，内容 Blob 可被回收。
-- =====================================================================

BEGIN;

ALTER TABLE project_file_version
    ADD COLUMN IF NOT EXISTS cleaned INTEGER NOT NULL DEFAULT 0;

INSERT INTO schema_migrations (version) VALUES ('068')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
