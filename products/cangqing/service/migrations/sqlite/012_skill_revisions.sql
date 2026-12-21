-- 012_skill_revisions.sql — Skills 版本历史（SQLite）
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
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_skill_revision_skill
    ON skill_revision (skill_id, created_at DESC);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('012');

COMMIT;
