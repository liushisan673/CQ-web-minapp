-- =====================================================================
-- 071_consumer_identity.sql — 知题 AI 消费端手机号/微信登录身份（PostgreSQL）
-- 手机号验证码注册/登录 + 微信扫码登录绑定；用户全局标识沿用
-- auth_user.user_id（uuid4 hex，不对用户展示），Web/小程序跨端共享。
-- =====================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS phone_otp (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    phone TEXT NOT NULL,
    code TEXT NOT NULL,
    purpose TEXT NOT NULL DEFAULT 'register',
    expires_at TIMESTAMPTZ NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    used_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_phone_otp_phone
    ON phone_otp (tenant_id, phone, purpose, created_at);

CREATE TABLE IF NOT EXISTS wechat_bind (
    tenant_id TEXT NOT NULL DEFAULT 'default',
    openid TEXT PRIMARY KEY,
    unionid TEXT NOT NULL DEFAULT '',
    user_id TEXT NOT NULL,
    username TEXT NOT NULL DEFAULT '',
    nickname TEXT NOT NULL DEFAULT '',
    bound_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_wechat_bind_user
    ON wechat_bind (tenant_id, user_id);

-- 手机号唯一：仅约束已绑定手机号的账号（历史用户名账号 mobile 为空不受影响）
CREATE UNIQUE INDEX IF NOT EXISTS uq_auth_user_mobile
    ON auth_user (tenant_id, mobile) WHERE mobile IS NOT NULL AND mobile <> '';

INSERT INTO schema_migrations (version) VALUES ('071')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
