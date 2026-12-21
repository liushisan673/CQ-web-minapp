-- 018_skill_market_verification.sql — 市场校验（SQLite）
BEGIN;

ALTER TABLE skill_market ADD COLUMN sandbox_status TEXT NOT NULL DEFAULT 'unverified';
ALTER TABLE skill_market ADD COLUMN scan_result TEXT NOT NULL DEFAULT '';

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('018');

COMMIT;
