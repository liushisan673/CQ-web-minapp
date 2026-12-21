-- 042_session_governance.sql — 会话治理与持久账号锁定（SQLite，docs/66 B1）
BEGIN;

CREATE TABLE IF NOT EXISTS auth_session (
    id              TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL,
    username        TEXT NOT NULL,
    source_key      TEXT NOT NULL DEFAULT '',
    user_agent      TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    last_seen_at    TEXT NOT NULL,
    expires_at      TEXT NOT NULL,
    revoked_at      TEXT,
    revoked_by      TEXT,
    revoked_reason  TEXT
);

CREATE INDEX IF NOT EXISTS idx_auth_session_user
    ON auth_session (tenant_id, username, revoked_at);
CREATE INDEX IF NOT EXISTS idx_auth_session_expiry
    ON auth_session (expires_at);

CREATE TABLE IF NOT EXISTS auth_account_lock (
    tenant_id     TEXT NOT NULL,
    username      TEXT NOT NULL,
    source_key    TEXT NOT NULL,
    locked_at     TEXT NOT NULL,
    locked_until  TEXT NOT NULL,
    reason        TEXT NOT NULL DEFAULT '',
    created_by    TEXT NOT NULL DEFAULT 'system',
    PRIMARY KEY (tenant_id, username, source_key)
);

CREATE INDEX IF NOT EXISTS idx_auth_account_lock_until
    ON auth_account_lock (locked_until);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('042');

COMMIT;
