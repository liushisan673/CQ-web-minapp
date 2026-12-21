-- 029_employee_capability.sql — 员工能力卡（SQLite）
BEGIN;

ALTER TABLE employee ADD COLUMN capability TEXT NOT NULL DEFAULT '';

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('029');

COMMIT;
