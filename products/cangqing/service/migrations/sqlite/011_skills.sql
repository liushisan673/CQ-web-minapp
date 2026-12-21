-- 011_skills.sql — Skills 管理（SQLite）
BEGIN;

CREATE TABLE IF NOT EXISTS skill (
    id            TEXT PRIMARY KEY,
    employee_id   TEXT NOT NULL REFERENCES employee(id),
    name          TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    instruction   TEXT NOT NULL DEFAULT '',
    enabled       INTEGER NOT NULL DEFAULT 1,
    scope         TEXT NOT NULL DEFAULT 'official',
    version       TEXT NOT NULL DEFAULT '1',
    source        TEXT NOT NULL DEFAULT 'manual',
    token_estimate INTEGER NOT NULL DEFAULT 0,
    created_by    TEXT NOT NULL DEFAULT 'system',
    updated_by    TEXT NOT NULL DEFAULT 'system',
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (employee_id, name, scope)
);

INSERT OR IGNORE INTO skill (id, employee_id, name, description, instruction, enabled, scope,
                             version, source, token_estimate, created_by, updated_by,
                             created_at, updated_at)
SELECT lower(hex(randomblob(16))), employee_id, 'official_skills', '场景包技能合集',
       value, 1, 'official', 'legacy', 'legacy',
       MAX(1, length(value) / 4), 'system', 'system', datetime('now'), datetime('now')
FROM memory_official
WHERE key = 'skills' AND trim(COALESCE(value, '')) <> '';

CREATE INDEX IF NOT EXISTS idx_skill_employee ON skill (employee_id, enabled);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('011');

COMMIT;
