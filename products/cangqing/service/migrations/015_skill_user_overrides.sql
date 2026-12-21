-- 015_skill_user_overrides.sql — 按用户覆盖技能启停/说明
BEGIN;

CREATE TABLE IF NOT EXISTS skill_user_override (
    id          TEXT PRIMARY KEY,
    employee_id TEXT NOT NULL REFERENCES employee(id),
    skill_id    TEXT NOT NULL REFERENCES skill(id),
    user_id     TEXT NOT NULL,
    enabled     BOOLEAN,
    instruction TEXT,
    updated_by  TEXT NOT NULL DEFAULT 'admin',
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (employee_id, skill_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_skill_user_override_user
    ON skill_user_override (employee_id, user_id);

INSERT INTO schema_migrations (version) VALUES ('015')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
