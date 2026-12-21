-- 039_login_attempt.sql — 登录失败限速（SQLite）
BEGIN;

CREATE TABLE IF NOT EXISTS auth_login_attempt (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    username TEXT NOT NULL,
    source_key TEXT NOT NULL,
    attempted_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_auth_login_attempt_tenant_user
    ON auth_login_attempt (tenant_id, username, source_key, attempted_at);
CREATE INDEX IF NOT EXISTS idx_auth_login_attempt_source
    ON auth_login_attempt (source_key, attempted_at);
CREATE INDEX IF NOT EXISTS idx_auth_login_attempt_time
    ON auth_login_attempt (attempted_at);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('039');
COMMIT;
