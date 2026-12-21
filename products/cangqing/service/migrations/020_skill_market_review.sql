-- 020_skill_market_review.sql — L3 签名与审批
BEGIN;

ALTER TABLE skill_market ADD COLUMN IF NOT EXISTS signature TEXT NOT NULL DEFAULT '';
ALTER TABLE skill_market ADD COLUMN IF NOT EXISTS signature_alg TEXT NOT NULL DEFAULT 'unsigned';
ALTER TABLE skill_market ADD COLUMN IF NOT EXISTS review_status TEXT NOT NULL DEFAULT 'pending';

UPDATE skill_market SET review_status = 'approved' WHERE review_status = 'pending';

INSERT INTO schema_migrations (version) VALUES ('020')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
