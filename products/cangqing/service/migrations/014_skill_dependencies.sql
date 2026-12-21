-- 014_skill_dependencies.sql — 技能依赖图
BEGIN;

CREATE TABLE IF NOT EXISTS skill_dependency (
    id                   TEXT PRIMARY KEY,
    employee_id          TEXT NOT NULL REFERENCES employee(id),
    skill_id             TEXT NOT NULL REFERENCES skill(id),
    depends_on_skill_id  TEXT NOT NULL REFERENCES skill(id),
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (employee_id, skill_id, depends_on_skill_id)
);

CREATE INDEX IF NOT EXISTS idx_skill_dependency_skill
    ON skill_dependency (employee_id, skill_id);

INSERT INTO schema_migrations (version) VALUES ('014')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
