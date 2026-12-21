-- 035_skill_market_tenant.sql — 技能市场审核项按租户隔离（SQLite）
ALTER TABLE skill_market ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';

CREATE INDEX IF NOT EXISTS idx_skill_market_tenant_status
    ON skill_market (tenant_id, status, updated_at DESC);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('035');
