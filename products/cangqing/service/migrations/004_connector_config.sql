-- 004_connector_config.sql — 外接 MCP 连接器配置（控制台可管理）
-- env 整体 AES-GCM 加密；不在 API 回显明文。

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

INSERT INTO schema_migrations (version) VALUES ('004')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
