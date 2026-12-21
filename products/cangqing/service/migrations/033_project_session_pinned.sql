-- 033_project_session_pinned.sql — 项目/会话置顶与自定义会话名
BEGIN;

ALTER TABLE project ADD COLUMN IF NOT EXISTS pinned_at TIMESTAMPTZ;
ALTER TABLE session ADD COLUMN IF NOT EXISTS title TEXT;
ALTER TABLE session ADD COLUMN IF NOT EXISTS pinned_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_project_pinned ON project (pinned_at);
CREATE INDEX IF NOT EXISTS idx_session_pinned ON session (project_id, pinned_at);

INSERT INTO schema_migrations (version) VALUES ('033')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
