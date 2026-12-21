-- 007_project_members.sql — 项目成员与角色（owner / member / viewer）
BEGIN;

CREATE TABLE IF NOT EXISTS project_member (
    project_id  TEXT NOT NULL REFERENCES project(id),
    user_id     TEXT NOT NULL,
    role        TEXT NOT NULL DEFAULT 'member',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, user_id)
);

INSERT INTO project_member (project_id, user_id, role)
SELECT id, owner_id, 'owner' FROM project
ON CONFLICT (project_id, user_id) DO NOTHING;

CREATE INDEX IF NOT EXISTS idx_project_member_user ON project_member (user_id);

INSERT INTO schema_migrations (version) VALUES ('007')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
