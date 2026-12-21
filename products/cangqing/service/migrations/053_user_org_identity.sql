-- 053_user_org_identity.sql — 用户 ID、资料与多部门归属（PostgreSQL，P1）
BEGIN;

ALTER TABLE auth_user ADD COLUMN IF NOT EXISTS user_id TEXT NOT NULL DEFAULT '';
ALTER TABLE auth_user ADD COLUMN IF NOT EXISTS display_name TEXT NOT NULL DEFAULT '';
ALTER TABLE auth_user ADD COLUMN IF NOT EXISTS email TEXT NOT NULL DEFAULT '';
ALTER TABLE auth_user ADD COLUMN IF NOT EXISTS mobile TEXT NOT NULL DEFAULT '';
ALTER TABLE auth_user ADD COLUMN IF NOT EXISTS title TEXT NOT NULL DEFAULT '';
ALTER TABLE auth_user ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'local';

CREATE UNIQUE INDEX IF NOT EXISTS uq_auth_user_user_id
    ON auth_user (tenant_id, user_id) WHERE user_id <> '';

ALTER TABLE department ADD COLUMN IF NOT EXISTS manager_user_id TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS user_department (
    tenant_id    TEXT NOT NULL,
    user_id      TEXT NOT NULL,
    dept_id      TEXT NOT NULL,
    is_primary   INTEGER NOT NULL DEFAULT 0,
    position     TEXT NOT NULL DEFAULT '',
    is_leader    INTEGER NOT NULL DEFAULT 0,
    created_at   TIMESTAMPTZ NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, user_id, dept_id)
);

CREATE INDEX IF NOT EXISTS idx_user_department_dept
    ON user_department (tenant_id, dept_id);

INSERT INTO schema_migrations (version) VALUES ('053')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
