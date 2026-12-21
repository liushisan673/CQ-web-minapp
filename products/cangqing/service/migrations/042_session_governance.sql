-- 042_session_governance.sql — 会话治理与持久账号锁定（PostgreSQL，docs/66 B1）
BEGIN;

-- 服务端会话：签名 Cookie 只放 jti，会话状态以本表为准，支持独立列表与单设备吊销。
CREATE TABLE IF NOT EXISTS auth_session (
    id              TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL,
    username        TEXT NOT NULL,
    source_key      TEXT NOT NULL DEFAULT '',
    user_agent      TEXT NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ NOT NULL,
    last_seen_at    TIMESTAMPTZ NOT NULL,
    expires_at      TIMESTAMPTZ NOT NULL,
    revoked_at      TIMESTAMPTZ,
    revoked_by      TEXT,
    revoked_reason  TEXT
);

CREATE INDEX IF NOT EXISTS idx_auth_session_user
    ON auth_session (tenant_id, username, revoked_at);
CREATE INDEX IF NOT EXISTS idx_auth_session_expiry
    ON auth_session (expires_at);

-- 持久账号锁定：按“账号 + 来源”记录，跨进程/重启保留；管理员可查看并解除。
CREATE TABLE IF NOT EXISTS auth_account_lock (
    tenant_id     TEXT NOT NULL,
    username      TEXT NOT NULL,
    source_key    TEXT NOT NULL,
    locked_at     TIMESTAMPTZ NOT NULL,
    locked_until  TIMESTAMPTZ NOT NULL,
    reason        TEXT NOT NULL DEFAULT '',
    created_by    TEXT NOT NULL DEFAULT 'system',
    PRIMARY KEY (tenant_id, username, source_key)
);

CREATE INDEX IF NOT EXISTS idx_auth_account_lock_until
    ON auth_account_lock (locked_until);

INSERT INTO schema_migrations (version) VALUES ('042')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
