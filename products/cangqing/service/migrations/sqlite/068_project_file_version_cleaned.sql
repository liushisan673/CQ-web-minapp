-- 068_project_file_version_cleaned.sql — 历史版本内容过期清理标记（SQLite）

BEGIN;

ALTER TABLE project_file_version ADD COLUMN cleaned INTEGER NOT NULL DEFAULT 0;

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('068');

COMMIT;
