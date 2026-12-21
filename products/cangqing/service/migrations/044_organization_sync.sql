-- 044_organization_sync.sql — 组织/部门树与成员归属（PostgreSQL，docs/66 B1）
BEGIN;

CREATE TABLE IF NOT EXISTS department (
    tenant_id    TEXT NOT NULL,
    dept_id      TEXT NOT NULL,
    parent_id    TEXT NOT NULL DEFAULT '',
    name         TEXT NOT NULL,
    sort_order   INTEGER NOT NULL DEFAULT 0,
    status       TEXT NOT NULL DEFAULT 'active',   -- active | disabled
    external_id  TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, dept_id)
);

CREATE INDEX IF NOT EXISTS idx_department_tenant_parent
    ON department (tenant_id, parent_id, sort_order);

ALTER TABLE auth_user ADD COLUMN IF NOT EXISTS department_id TEXT NOT NULL DEFAULT '';

CREATE INDEX IF NOT EXISTS idx_auth_user_tenant_dept
    ON auth_user (tenant_id, department_id);

INSERT INTO schema_migrations (version) VALUES ('044')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
