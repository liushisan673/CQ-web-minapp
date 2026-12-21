-- 014_skill_dependencies.sql — 技能依赖（SQLite）
BEGIN;

CREATE TABLE IF NOT EXISTS skill_dependency (
    id                   TEXT PRIMARY KEY,
    employee_id          TEXT NOT NULL REFERENCES employee(id),
    skill_id             TEXT NOT NULL REFERENCES skill(id),
    depends_on_skill_id  TEXT NOT NULL REFERENCES skill(id),
    created_at           TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (employee_id, skill_id, depends_on_skill_id)
);

CREATE INDEX IF NOT EXISTS idx_skill_dependency_skill
    ON skill_dependency (employee_id, skill_id);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('014');

COMMIT;
