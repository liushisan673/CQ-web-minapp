-- =====================================================================
-- 074_consumer_identity_security.sql — B1 收尾：账号安全、注销冷静期、
-- 验证票据与小程序会话字段（PostgreSQL）
-- =====================================================================

BEGIN;

ALTER TABLE auth_user ADD COLUMN IF NOT EXISTS phone_verified_at TIMESTAMPTZ;
ALTER TABLE auth_user ADD COLUMN IF NOT EXISTS password_usable BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE auth_user ADD COLUMN IF NOT EXISTS deletion_requested_at TIMESTAMPTZ;
ALTER TABLE auth_user ADD COLUMN IF NOT EXISTS deletion_effective_at TIMESTAMPTZ;
ALTER TABLE auth_user ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;

-- 历史账号密码可用回填；手机号仅对已通过 OTP/微信手机号校验创建的账号标记已验证
UPDATE auth_user
   SET password_usable = TRUE
 WHERE source <> 'idp' AND password_hash <> '' AND password_usable = FALSE;

UPDATE auth_user
   SET phone_verified_at = created_at
 WHERE source IN ('phone', 'wechat_miniapp')
   AND mobile IS NOT NULL AND mobile <> ''
   AND phone_verified_at IS NULL;

ALTER TABLE auth_session ADD COLUMN IF NOT EXISTS user_id TEXT NOT NULL DEFAULT '';
ALTER TABLE auth_session ADD COLUMN IF NOT EXISTS client_type TEXT NOT NULL DEFAULT 'web';
ALTER TABLE auth_session ADD COLUMN IF NOT EXISTS device_info TEXT NOT NULL DEFAULT '';
ALTER TABLE auth_session ADD COLUMN IF NOT EXISTS refresh_token_hash TEXT NOT NULL DEFAULT '';
ALTER TABLE auth_session ADD COLUMN IF NOT EXISTS refresh_expires_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS auth_verification (
    token_hash TEXT PRIMARY KEY,
    purpose TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    user_id TEXT NOT NULL DEFAULT '',
    username TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_auth_verification_lookup
    ON auth_verification (tenant_id, user_id, purpose, expires_at);
CREATE INDEX IF NOT EXISTS idx_auth_verification_expiry
    ON auth_verification (expires_at);

INSERT INTO schema_migrations (version) VALUES ('074')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
