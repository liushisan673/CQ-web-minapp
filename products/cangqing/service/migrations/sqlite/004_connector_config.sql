-- 004_connector_config.sql — 外接 MCP 连接器配置（SQLite 降级版）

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

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('004');

COMMIT;
