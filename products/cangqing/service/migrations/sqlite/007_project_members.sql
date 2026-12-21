-- 007_project_members.sql — 项目成员（SQLite）
BEGIN;

CREATE TABLE IF NOT EXISTS project_member (
    project_id  TEXT NOT NULL REFERENCES project(id),
    user_id     TEXT NOT NULL,
    role        TEXT NOT NULL DEFAULT 'member',
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (project_id, user_id)
);

INSERT OR IGNORE INTO project_member (project_id, user_id, role)
SELECT id, owner_id, 'owner' FROM project;

CREATE INDEX IF NOT EXISTS idx_project_member_user ON project_member (user_id);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('007');

COMMIT;
