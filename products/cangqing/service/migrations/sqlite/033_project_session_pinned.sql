-- 033_project_session_pinned.sql — 项目/会话置顶与自定义会话名（SQLite）
BEGIN;

ALTER TABLE project ADD COLUMN pinned_at TEXT;
ALTER TABLE session ADD COLUMN title TEXT;
ALTER TABLE session ADD COLUMN pinned_at TEXT;

CREATE INDEX IF NOT EXISTS idx_project_pinned ON project (pinned_at);
CREATE INDEX IF NOT EXISTS idx_session_pinned ON session (project_id, pinned_at);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('033');

COMMIT;
