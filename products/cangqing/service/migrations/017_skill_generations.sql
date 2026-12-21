-- 017_skill_generations.sql — 自动生成技能（草稿 + 人工审核）
BEGIN;

CREATE TABLE IF NOT EXISTS skill_generation (
    id           TEXT PRIMARY KEY,
    employee_id  TEXT NOT NULL REFERENCES employee(id),
    source_text  TEXT NOT NULL,
    name         TEXT NOT NULL DEFAULT '',
    description  TEXT NOT NULL DEFAULT '',
    instruction  TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'draft',
    error        TEXT NOT NULL DEFAULT '',
    skill_id     TEXT,
    created_by   TEXT NOT NULL DEFAULT 'admin',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    reviewed_by  TEXT,
    reviewed_at  TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_skill_generation_employee
    ON skill_generation (employee_id, created_at DESC);

INSERT INTO schema_migrations (version) VALUES ('017')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
