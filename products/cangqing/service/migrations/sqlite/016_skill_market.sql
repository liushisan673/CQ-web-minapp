-- 016_skill_market.sql — Skills 市场（SQLite）
BEGIN;

CREATE TABLE IF NOT EXISTS skill_market (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    description     TEXT NOT NULL DEFAULT '',
    instruction     TEXT NOT NULL,
    category        TEXT NOT NULL DEFAULT '通用',
    version         TEXT NOT NULL DEFAULT '1',
    publisher       TEXT NOT NULL DEFAULT 'admin',
    status          TEXT NOT NULL DEFAULT 'published',
    checksum        TEXT NOT NULL DEFAULT '',
    source_employee TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_skill_market_status ON skill_market (status, updated_at DESC);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('016');

COMMIT;
