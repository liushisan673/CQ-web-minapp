-- 016_skill_market.sql — Skills 市场（只读上架/安装）
BEGIN;

CREATE TABLE IF NOT EXISTS skill_market (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    description     TEXT NOT NULL DEFAULT '',
    instruction     TEXT NOT NULL,
    category        TEXT NOT NULL DEFAULT '通用',
    version         TEXT NOT NULL DEFAULT '1',
    publisher       TEXT NOT NULL DEFAULT 'admin',
    status          TEXT NOT NULL DEFAULT 'published',
    checksum        TEXT NOT NULL DEFAULT '',
    source_employee TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_skill_market_status ON skill_market (status, updated_at DESC);

INSERT INTO schema_migrations (version) VALUES ('016')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
