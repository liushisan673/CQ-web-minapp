-- 023_system_settings.sql — 通用能力配置（联网搜索等）
BEGIN;

CREATE TABLE IF NOT EXISTS system_setting (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

INSERT INTO schema_migrations (version) VALUES ('023')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
