-- 046_skill_run_limits.sql — 技能执行资源限制留痕（docs/43 §4.4、docs/66 B3）
BEGIN;

ALTER TABLE skill_run_log ADD COLUMN IF NOT EXISTS executor TEXT NOT NULL DEFAULT '';
ALTER TABLE skill_run_log ADD COLUMN IF NOT EXISTS limit_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE skill_run_log ADD COLUMN IF NOT EXISTS limits TEXT NOT NULL DEFAULT '{}';

INSERT INTO schema_migrations (version) VALUES ('046')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
