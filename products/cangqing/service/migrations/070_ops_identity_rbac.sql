-- =====================================================================
-- 070_ops_identity_rbac.sql — 运营端独立身份/会话/RBAC/审计（PostgreSQL）
-- 运营账号为独立平台身份（ops_account / cq_ops_session），不共享租户控制台
-- 会话；平台级表不带租户隔离语义。初始超级运营账号由 CLI 创建，不在迁移中
-- 写入默认弱密码；ops_audit_log 为 append-only（触发器拒绝改删）。
-- =====================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS ops_role (
    role_id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    permissions_json TEXT NOT NULL DEFAULT '[]',
    is_builtin INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS ops_account (
    account_id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    role_id TEXT NOT NULL REFERENCES ops_role(role_id),
    status TEXT NOT NULL DEFAULT 'active',
    must_change_password INTEGER NOT NULL DEFAULT 1,
    password_changed_at TIMESTAMPTZ,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TIMESTAMPTZ,
    last_login_at TIMESTAMPTZ,
    last_login_ip TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT ck_ops_account_status CHECK (status IN ('active', 'disabled', 'locked'))
);

CREATE INDEX IF NOT EXISTS idx_ops_account_role ON ops_account (role_id);
CREATE INDEX IF NOT EXISTS idx_ops_account_status ON ops_account (status);

CREATE TABLE IF NOT EXISTS ops_session (
    session_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES ops_account(account_id),
    token_hash TEXT NOT NULL UNIQUE,
    ip TEXT NOT NULL DEFAULT '',
    user_agent TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    revoke_reason TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_ops_session_account ON ops_session (account_id, revoked_at);
CREATE INDEX IF NOT EXISTS idx_ops_session_expires ON ops_session (expires_at);

CREATE TABLE IF NOT EXISTS ops_login_attempt (
    attempt_id TEXT PRIMARY KEY,
    username TEXT NOT NULL DEFAULT '',
    ip TEXT NOT NULL DEFAULT '',
    result TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_ops_login_attempt_time ON ops_login_attempt (created_at);
CREATE INDEX IF NOT EXISTS idx_ops_login_attempt_user ON ops_login_attempt (username, created_at);

CREATE TABLE IF NOT EXISTS ops_reauth_token (
    token_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES ops_account(account_id),
    token_hash TEXT NOT NULL UNIQUE,
    purpose TEXT NOT NULL DEFAULT 'sensitive_action',
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_ops_reauth_account ON ops_reauth_token (account_id, expires_at);

CREATE TABLE IF NOT EXISTS ops_audit_log (
    audit_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL DEFAULT '',
    account_name TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    target_type TEXT NOT NULL DEFAULT '',
    target_id TEXT NOT NULL DEFAULT '',
    before_json TEXT NOT NULL DEFAULT '',
    after_json TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    result TEXT NOT NULL DEFAULT 'success',
    error_summary TEXT NOT NULL DEFAULT '',
    ip TEXT NOT NULL DEFAULT '',
    user_agent TEXT NOT NULL DEFAULT '',
    request_id TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_ops_audit_time ON ops_audit_log (created_at);
CREATE INDEX IF NOT EXISTS idx_ops_audit_account ON ops_audit_log (account_id);
CREATE INDEX IF NOT EXISTS idx_ops_audit_action ON ops_audit_log (action);
CREATE INDEX IF NOT EXISTS idx_ops_audit_target ON ops_audit_log (target_type, target_id);

CREATE OR REPLACE FUNCTION ops_audit_log_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'ops_audit_log is append-only';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_ops_audit_log_append_only ON ops_audit_log;
CREATE TRIGGER trg_ops_audit_log_append_only
BEFORE UPDATE OR DELETE ON ops_audit_log
FOR EACH ROW EXECUTE FUNCTION ops_audit_log_append_only();

INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin)
VALUES ('super_admin', '超级管理员', '内置超级运营角色，拥有全部运营权限', '["*"]', 1)
ON CONFLICT (role_id) DO NOTHING;

INSERT INTO schema_migrations (version) VALUES ('070')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
