-- 058_channel_org_sync.sql — 外部平台部门树同步（边界 4，PostgreSQL）
BEGIN;

CREATE TABLE IF NOT EXISTS channel_external_department (
    tenant_id            TEXT NOT NULL,
    channel              TEXT NOT NULL,
    external_dept_id     TEXT NOT NULL,
    external_parent_id   TEXT NOT NULL DEFAULT '',
    name                 TEXT NOT NULL DEFAULT '',
    status               TEXT NOT NULL DEFAULT 'active',
    last_synced_at       TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, channel, external_dept_id)
);

CREATE INDEX IF NOT EXISTS idx_channel_external_department_parent
    ON channel_external_department (tenant_id, channel, external_parent_id);

-- 同步移除的本地成员关系默认保留并标记 stale_at，显式移除时才删除。
ALTER TABLE user_department ADD COLUMN IF NOT EXISTS stale_at TIMESTAMPTZ;

INSERT INTO schema_migrations (version) VALUES ('058')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
