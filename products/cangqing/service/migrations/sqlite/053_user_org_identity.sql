-- 053_user_org_identity.sql — 用户 ID、资料与多部门归属（SQLite，P1）
BEGIN;

ALTER TABLE auth_user ADD COLUMN user_id TEXT NOT NULL DEFAULT '';
ALTER TABLE auth_user ADD COLUMN display_name TEXT NOT NULL DEFAULT '';
ALTER TABLE auth_user ADD COLUMN email TEXT NOT NULL DEFAULT '';
ALTER TABLE auth_user ADD COLUMN mobile TEXT NOT NULL DEFAULT '';
ALTER TABLE auth_user ADD COLUMN title TEXT NOT NULL DEFAULT '';
ALTER TABLE auth_user ADD COLUMN source TEXT NOT NULL DEFAULT 'local';

CREATE UNIQUE INDEX IF NOT EXISTS uq_auth_user_user_id
    ON auth_user (user_id) WHERE user_id <> '';

ALTER TABLE department ADD COLUMN manager_user_id TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS user_department (
    tenant_id    TEXT NOT NULL,
    user_id      TEXT NOT NULL,
    dept_id      TEXT NOT NULL,
    is_primary   INTEGER NOT NULL DEFAULT 0,
    position     TEXT NOT NULL DEFAULT '',
    is_leader    INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (tenant_id, user_id, dept_id)
);

CREATE INDEX IF NOT EXISTS idx_user_department_dept
    ON user_department (tenant_id, dept_id);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('053');

COMMIT;
