-- 005_mcp_connector_repair.sql — 修正开发期 004 误用旧 connector_config 表（SQLite）

BEGIN;

CREATE TABLE IF NOT EXISTS mcp_connector (
    name            TEXT PRIMARY KEY,
    command         TEXT NOT NULL,
    args_json       TEXT NOT NULL DEFAULT '[]',
    env_cipher      TEXT,
    cwd             TEXT,
    enabled         INTEGER NOT NULL DEFAULT 1,
    timeout_seconds REAL NOT NULL DEFAULT 30,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('005');

COMMIT;
