-- 054_rbac_roles.sql — 角色、权限码、作用域授权（PostgreSQL，P2）
BEGIN;

CREATE TABLE IF NOT EXISTS role (
    tenant_id    TEXT NOT NULL,
    role_id      TEXT NOT NULL,
    name         TEXT NOT NULL,
    description  TEXT NOT NULL DEFAULT '',
    builtin      INTEGER NOT NULL DEFAULT 0,
    data_scope   TEXT NOT NULL DEFAULT 'company',
    created_at   TIMESTAMPTZ NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, role_id)
);

CREATE TABLE IF NOT EXISTS permission (
    code         TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    module       TEXT NOT NULL DEFAULT '',
    description  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS role_permission (
    tenant_id       TEXT NOT NULL,
    role_id         TEXT NOT NULL,
    permission_code TEXT NOT NULL,
    PRIMARY KEY (tenant_id, role_id, permission_code)
);

CREATE TABLE IF NOT EXISTS user_role (
    tenant_id    TEXT NOT NULL,
    user_id      TEXT NOT NULL,
    role_id      TEXT NOT NULL,
    scope_type   TEXT NOT NULL DEFAULT 'company',
    scope_id     TEXT NOT NULL DEFAULT '',
    granted_by   TEXT,
    created_at   TIMESTAMPTZ NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, user_id, role_id, scope_type, scope_id)
);

CREATE INDEX IF NOT EXISTS idx_user_role_tenant_user
    ON user_role (tenant_id, user_id);
CREATE INDEX IF NOT EXISTS idx_user_role_tenant_role
    ON user_role (tenant_id, role_id);

INSERT INTO schema_migrations (version) VALUES ('054')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
