-- 002_llm_provider.sql — 自研模型管理（厂商模板 / 动态模型 / 通用协议 / 私有端点）
-- 模型配置属于平台自身数据，不再读取 nanobot config.json。

BEGIN;

CREATE TABLE IF NOT EXISTS llm_provider (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    template_id    TEXT NOT NULL,                    -- deepseek / openai / ollama / custom ...
    protocol       TEXT NOT NULL DEFAULT 'openai_compatible',
    base_url       TEXT NOT NULL,
    api_key_cipher TEXT,                             -- AES-GCM 密文；不落明文
    models_json    JSONB NOT NULL DEFAULT '[]',      -- 动态拉取/手工维护的模型缓存
    default_model  TEXT,
    enabled        BOOLEAN NOT NULL DEFAULT TRUE,
    is_default     BOOLEAN NOT NULL DEFAULT FALSE,
    extra_json     JSONB NOT NULL DEFAULT '{}',      -- 预留 headers / 参数，不存密钥
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_llm_provider_default
    ON llm_provider (is_default) WHERE is_default;

COMMENT ON TABLE llm_provider IS '模型供应商配置（自研模型管理，P0-3 扩展）';

INSERT INTO schema_migrations (version) VALUES ('002')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
