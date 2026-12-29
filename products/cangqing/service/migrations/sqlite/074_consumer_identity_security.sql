-- 074_consumer_identity_security.sql — B1 收尾：账号安全、注销冷静期、
-- 验证票据与小程序会话字段（SQLite）

BEGIN;

ALTER TABLE auth_user ADD COLUMN phone_verified_at TEXT;
ALTER TABLE auth_user ADD COLUMN password_usable INTEGER NOT NULL DEFAULT 0;
ALTER TABLE auth_user ADD COLUMN deletion_requested_at TEXT;
ALTER TABLE auth_user ADD COLUMN deletion_effective_at TEXT;
ALTER TABLE auth_user ADD COLUMN deleted_at TEXT;

UPDATE auth_user
   SET password_usable = 1
 WHERE source <> 'idp' AND password_hash <> '' AND password_usable = 0;

UPDATE auth_user
   SET phone_verified_at = created_at
 WHERE source IN ('phone', 'wechat_miniapp')
   AND mobile IS NOT NULL AND mobile <> ''
   AND phone_verified_at IS NULL;

ALTER TABLE auth_session ADD COLUMN user_id TEXT NOT NULL DEFAULT '';
ALTER TABLE auth_session ADD COLUMN client_type TEXT NOT NULL DEFAULT 'web';
ALTER TABLE auth_session ADD COLUMN device_info TEXT NOT NULL DEFAULT '';
ALTER TABLE auth_session ADD COLUMN refresh_token_hash TEXT NOT NULL DEFAULT '';
ALTER TABLE auth_session ADD COLUMN refresh_expires_at TEXT;

CREATE TABLE IF NOT EXISTS auth_verification (
    token_hash TEXT NOT NULL PRIMARY KEY,
    purpose TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    user_id TEXT NOT NULL DEFAULT '',
    username TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    consumed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_auth_verification_lookup
    ON auth_verification (tenant_id, user_id, purpose, expires_at);
CREATE INDEX IF NOT EXISTS idx_auth_verification_expiry
    ON auth_verification (expires_at);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('074');

COMMIT;
