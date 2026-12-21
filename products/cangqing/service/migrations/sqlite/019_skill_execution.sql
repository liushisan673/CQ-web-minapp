-- 019_skill_execution.sql — 技能执行类型（SQLite）
BEGIN;

ALTER TABLE skill ADD COLUMN execution_type TEXT NOT NULL DEFAULT 'instruction';
ALTER TABLE skill ADD COLUMN execution_code TEXT NOT NULL DEFAULT '';
ALTER TABLE skill_market ADD COLUMN execution_type TEXT NOT NULL DEFAULT 'instruction';
ALTER TABLE skill_market ADD COLUMN execution_code TEXT NOT NULL DEFAULT '';

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('019');

COMMIT;
