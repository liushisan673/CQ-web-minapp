-- 005_mcp_connector_repair.sql — 修正开发期 004 误用旧 connector_config 表
-- 004 在全新库会建 mcp_connector；已应用 004 但缺表的库由本迁移补齐。

BEGIN;

CREATE TABLE IF NOT EXISTS mcp_connector (
    name            TEXT PRIMARY KEY,
    command         TEXT NOT NULL,
    args_json       TEXT NOT NULL DEFAULT '[]',
    env_cipher      TEXT,
    cwd             TEXT,
    enabled         BOOLEAN NOT NULL DEFAULT TRUE,
    timeout_seconds DOUBLE PRECISION NOT NULL DEFAULT 30,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO schema_migrations (version) VALUES ('005')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
