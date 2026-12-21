-- 002_llm_provider.sql — 自研模型管理（SQLite 降级版，与 PG 同语义）

BEGIN;

CREATE TABLE IF NOT EXISTS llm_provider (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    template_id    TEXT NOT NULL,
    protocol       TEXT NOT NULL DEFAULT 'openai_compatible',
    base_url       TEXT NOT NULL,
    api_key_cipher TEXT,
    models_json    TEXT NOT NULL DEFAULT '[]',
    default_model  TEXT,
    enabled        INTEGER NOT NULL DEFAULT 1,
    is_default     INTEGER NOT NULL DEFAULT 0,
    extra_json     TEXT NOT NULL DEFAULT '{}',
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_llm_provider_default
    ON llm_provider (is_default) WHERE is_default = 1;

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('002');

COMMIT;
