-- 070_ops_identity_rbac.sql — 运营端独立身份/会话/RBAC/审计（SQLite）

BEGIN;

CREATE TABLE IF NOT EXISTS ops_role (
    role_id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    permissions_json TEXT NOT NULL DEFAULT '[]',
    is_builtin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ops_account (
    account_id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    role_id TEXT NOT NULL REFERENCES ops_role(role_id),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'disabled', 'locked')),
    must_change_password INTEGER NOT NULL DEFAULT 1,
    password_changed_at TEXT,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    last_login_at TEXT,
    last_login_ip TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ops_account_role ON ops_account (role_id);
CREATE INDEX IF NOT EXISTS idx_ops_account_status ON ops_account (status);

CREATE TABLE IF NOT EXISTS ops_session (
    session_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES ops_account(account_id),
    token_hash TEXT NOT NULL UNIQUE,
    ip TEXT NOT NULL DEFAULT '',
    user_agent TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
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
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ops_login_attempt_time ON ops_login_attempt (created_at);
CREATE INDEX IF NOT EXISTS idx_ops_login_attempt_user ON ops_login_attempt (username, created_at);

CREATE TABLE IF NOT EXISTS ops_reauth_token (
    token_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES ops_account(account_id),
    token_hash TEXT NOT NULL UNIQUE,
    purpose TEXT NOT NULL DEFAULT 'sensitive_action',
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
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
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ops_audit_time ON ops_audit_log (created_at);
CREATE INDEX IF NOT EXISTS idx_ops_audit_account ON ops_audit_log (account_id);
CREATE INDEX IF NOT EXISTS idx_ops_audit_action ON ops_audit_log (action);
CREATE INDEX IF NOT EXISTS idx_ops_audit_target ON ops_audit_log (target_type, target_id);

CREATE TRIGGER IF NOT EXISTS trg_ops_audit_log_no_update
BEFORE UPDATE ON ops_audit_log
BEGIN
    SELECT RAISE(ABORT, 'ops_audit_log is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_ops_audit_log_no_delete
BEFORE DELETE ON ops_audit_log
BEGIN
    SELECT RAISE(ABORT, 'ops_audit_log is append-only');
END;

INSERT OR IGNORE INTO ops_role (role_id, name, description, permissions_json, is_builtin, created_at, updated_at)
VALUES ('super_admin', '超级管理员', '内置超级运营角色，拥有全部运营权限', '["*"]', 1, '', '');

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('070');

COMMIT;
