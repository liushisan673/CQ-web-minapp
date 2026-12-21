-- 056_external_org_identity.sql — 外部平台身份扩展与部门映射（PostgreSQL，P3）
BEGIN;

ALTER TABLE channel_identity ADD COLUMN IF NOT EXISTS external_union_id TEXT NOT NULL DEFAULT '';

CREATE INDEX IF NOT EXISTS idx_channel_identity_tenant_union
    ON channel_identity (tenant_id, channel, external_union_id);

CREATE TABLE IF NOT EXISTS channel_department_binding (
    tenant_id        TEXT NOT NULL,
    channel          TEXT NOT NULL,
    external_dept_id TEXT NOT NULL,
    department_id    TEXT NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL,
    updated_at       TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, channel, external_dept_id)
);

CREATE INDEX IF NOT EXISTS idx_channel_department_binding_dept
    ON channel_department_binding (tenant_id, department_id);

INSERT INTO schema_migrations (version) VALUES ('056')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
