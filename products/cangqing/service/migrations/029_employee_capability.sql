-- 029_employee_capability.sql — 员工能力卡：定义一次，所有项目/会话复用
BEGIN;

ALTER TABLE employee ADD COLUMN IF NOT EXISTS capability TEXT NOT NULL DEFAULT '';

INSERT INTO schema_migrations (version) VALUES ('029')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
