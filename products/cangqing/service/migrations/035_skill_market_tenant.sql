-- 035_skill_market_tenant.sql — 技能市场审核项按租户隔离（PostgreSQL）
BEGIN;

ALTER TABLE skill_market ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';

-- 市场 ID 本身为 UUID，保留全局主键；查询仍强制 tenant_id，防止直接 ID 跨租户读写。
CREATE INDEX IF NOT EXISTS idx_skill_market_tenant_status
    ON skill_market (tenant_id, status, updated_at DESC);

INSERT INTO schema_migrations (version) VALUES ('035')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
