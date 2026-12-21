-- 018_skill_market_verification.sql — 市场技能校验状态（instruction-only 静态扫描）
BEGIN;

ALTER TABLE skill_market ADD COLUMN IF NOT EXISTS sandbox_status TEXT NOT NULL DEFAULT 'unverified';
ALTER TABLE skill_market ADD COLUMN IF NOT EXISTS scan_result TEXT NOT NULL DEFAULT '';

INSERT INTO schema_migrations (version) VALUES ('018')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
