-- 012_skill_revisions.sql — Skills 版本历史与回滚
BEGIN;

CREATE TABLE IF NOT EXISTS skill_revision (
    id          TEXT PRIMARY KEY,
    skill_id    TEXT NOT NULL REFERENCES skill(id),
    employee_id TEXT NOT NULL REFERENCES employee(id),
    name        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    instruction TEXT NOT NULL,
    version     TEXT NOT NULL,
    created_by  TEXT NOT NULL DEFAULT 'admin',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_skill_revision_skill
    ON skill_revision (skill_id, created_at DESC);

INSERT INTO schema_migrations (version) VALUES ('012')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
