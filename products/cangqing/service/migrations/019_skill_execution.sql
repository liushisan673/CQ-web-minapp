-- 019_skill_execution.sql — 技能执行类型与 L2 代码沙箱
BEGIN;

ALTER TABLE skill ADD COLUMN IF NOT EXISTS execution_type TEXT NOT NULL DEFAULT 'instruction';
ALTER TABLE skill ADD COLUMN IF NOT EXISTS execution_code TEXT NOT NULL DEFAULT '';
ALTER TABLE skill_market ADD COLUMN IF NOT EXISTS execution_type TEXT NOT NULL DEFAULT 'instruction';
ALTER TABLE skill_market ADD COLUMN IF NOT EXISTS execution_code TEXT NOT NULL DEFAULT '';

INSERT INTO schema_migrations (version) VALUES ('019')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
