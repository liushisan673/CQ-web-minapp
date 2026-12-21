-- 013_skill_test_runs.sql — L1 技能测试（不向模型暴露工具）
BEGIN;

CREATE TABLE IF NOT EXISTS skill_test_run (
    id          TEXT PRIMARY KEY,
    employee_id TEXT NOT NULL REFERENCES employee(id),
    skill_id    TEXT NOT NULL REFERENCES skill(id),
    input       TEXT NOT NULL DEFAULT '',
    output      TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'completed',
    error       TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    created_by  TEXT NOT NULL DEFAULT 'admin',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_skill_test_run_skill
    ON skill_test_run (employee_id, skill_id, created_at DESC);

INSERT INTO schema_migrations (version) VALUES ('013')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
