-- 046_skill_run_limits.sql — 技能执行资源限制留痕（SQLite，docs/43 §4.4、docs/66 B3）
BEGIN;

ALTER TABLE skill_run_log ADD COLUMN executor TEXT NOT NULL DEFAULT '';
ALTER TABLE skill_run_log ADD COLUMN limit_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE skill_run_log ADD COLUMN limits TEXT NOT NULL DEFAULT '{}';

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('046');

COMMIT;
