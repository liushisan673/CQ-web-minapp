-- 090_o5_asset_call_log.sql — O5 WP17 统一资产调用监控（PostgreSQL）

BEGIN;

CREATE TABLE IF NOT EXISTS knowledge_asset_call_log (
    id           TEXT PRIMARY KEY,
    tenant_id    TEXT NOT NULL DEFAULT 'default',
    scene_id     TEXT NOT NULL DEFAULT '',
    employee_id  TEXT NOT NULL DEFAULT '',
    user_id      TEXT NOT NULL DEFAULT '',
    session_id   TEXT NOT NULL DEFAULT '',
    tool         TEXT NOT NULL DEFAULT '',
    action       TEXT NOT NULL DEFAULT 'search',
    kind         TEXT NOT NULL DEFAULT '',
    asset_id     TEXT NOT NULL DEFAULT '',
    query        TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'ok',
    error_code   TEXT NOT NULL DEFAULT '',
    hit_count    INTEGER NOT NULL DEFAULT 0,
    denied_count INTEGER NOT NULL DEFAULT 0,
    duration_ms  INTEGER NOT NULL DEFAULT 0,
    sources      TEXT NOT NULL DEFAULT '[]',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_knowledge_asset_call_scene
    ON knowledge_asset_call_log (tenant_id, scene_id, created_at);
CREATE INDEX IF NOT EXISTS idx_knowledge_asset_call_agent
    ON knowledge_asset_call_log (tenant_id, employee_id, created_at);
CREATE INDEX IF NOT EXISTS idx_knowledge_asset_call_status
    ON knowledge_asset_call_log (tenant_id, status, created_at);

INSERT INTO schema_migrations (version) VALUES ('090')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
