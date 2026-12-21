-- 011_skills.sql — Skills 管理：正文、启停、版本、作用域
BEGIN;

CREATE TABLE IF NOT EXISTS skill (
    id            TEXT PRIMARY KEY,
    employee_id   TEXT NOT NULL REFERENCES employee(id),
    name          TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    instruction   TEXT NOT NULL DEFAULT '',
    enabled       BOOLEAN NOT NULL DEFAULT TRUE,
    scope         TEXT NOT NULL DEFAULT 'official',
    version       TEXT NOT NULL DEFAULT '1',
    source        TEXT NOT NULL DEFAULT 'manual',
    token_estimate INTEGER NOT NULL DEFAULT 0,
    created_by    TEXT NOT NULL DEFAULT 'system',
    updated_by    TEXT NOT NULL DEFAULT 'system',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (employee_id, name, scope)
);

-- 旧员工：把已有的 official skills 文本先落一条 legacy 技能，避免升级后提示词丢失。
INSERT INTO skill (id, employee_id, name, description, instruction, enabled, scope, version,
                   source, token_estimate, created_by, updated_by, created_at, updated_at)
SELECT gen_random_uuid()::text, employee_id, 'official_skills', '场景包技能合集',
       value::text, TRUE, 'official', 'legacy', 'legacy',
       GREATEST(1, length(value::text) / 4), 'system', 'system', now(), now()
FROM memory_official
WHERE key = 'skills' AND trim(COALESCE(value::text, '')) <> ''
ON CONFLICT (employee_id, name, scope) DO NOTHING;

CREATE INDEX IF NOT EXISTS idx_skill_employee ON skill (employee_id, enabled);

INSERT INTO schema_migrations (version) VALUES ('011')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
