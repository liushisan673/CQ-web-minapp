-- 045_auth_identity.sql — 外部身份绑定（PostgreSQL，docs/66 B1）
BEGIN;

CREATE TABLE IF NOT EXISTS auth_identity (
    provider     TEXT NOT NULL,
    subject      TEXT NOT NULL,
    tenant_id    TEXT NOT NULL,
    username     TEXT NOT NULL,
    claims_json  TEXT NOT NULL DEFAULT '{}',
    created_at   TIMESTAMPTZ NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (provider, subject)
);

CREATE INDEX IF NOT EXISTS idx_auth_identity_user
    ON auth_identity (tenant_id, username);

INSERT INTO schema_migrations (version) VALUES ('045')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
