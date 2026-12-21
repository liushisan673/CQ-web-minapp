-- 047_mcp_remote_transport.sql — MCP 远程传输（SSE / streamable HTTP）与调用配额（SQLite，G5c）
BEGIN;

ALTER TABLE mcp_connector ADD COLUMN transport TEXT NOT NULL DEFAULT 'stdio';
ALTER TABLE mcp_connector ADD COLUMN url TEXT;
ALTER TABLE mcp_connector ADD COLUMN headers_cipher TEXT;
ALTER TABLE mcp_connector ADD COLUMN calls_per_minute INTEGER NOT NULL DEFAULT 60;

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('047');

COMMIT;
