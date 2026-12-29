-- 069_consumer_profile.sql — 知题 AI 消费端个人资料（SQLite）

BEGIN;

CREATE TABLE IF NOT EXISTS consumer_profile (
    tenant_id TEXT NOT NULL DEFAULT 'default',
    user_id TEXT NOT NULL,
    grade TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, user_id)
);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('069');

COMMIT;
