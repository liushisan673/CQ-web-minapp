-- 047_mcp_remote_transport.sql — MCP 远程传输（SSE / streamable HTTP）与调用配额（G5c）
BEGIN;

ALTER TABLE mcp_connector ADD COLUMN IF NOT EXISTS transport TEXT NOT NULL DEFAULT 'stdio';
ALTER TABLE mcp_connector ADD COLUMN IF NOT EXISTS url TEXT;
ALTER TABLE mcp_connector ADD COLUMN IF NOT EXISTS headers_cipher TEXT;
ALTER TABLE mcp_connector ADD COLUMN IF NOT EXISTS calls_per_minute INTEGER NOT NULL DEFAULT 60;

INSERT INTO schema_migrations (version) VALUES ('047')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
