-- =====================================================================
-- 069_consumer_profile.sql — 知题 AI 消费端个人资料（PostgreSQL）
-- 消费端统一账号按 user_id 记录年级绑定；积分/会员/消费记录等计费能力
-- 尚未落地，不在本表伪造数据。
-- =====================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS consumer_profile (
    tenant_id TEXT NOT NULL DEFAULT 'default',
    user_id TEXT NOT NULL,
    grade TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, user_id)
);

INSERT INTO schema_migrations (version) VALUES ('069')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
