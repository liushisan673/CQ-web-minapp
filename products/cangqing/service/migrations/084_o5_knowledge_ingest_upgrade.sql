-- 083_o5_knowledge_ingest_upgrade.sql — O5 解析/嵌入/进度升级（PostgreSQL）
-- 仅增量列，不改旧表语义，不迁移/删除历史数据。

BEGIN;

ALTER TABLE knowledge_base ADD COLUMN IF NOT EXISTS index_embedding_profile TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_base ADD COLUMN IF NOT EXISTS previous_index_collection TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_base ADD COLUMN IF NOT EXISTS previous_embedding_profile TEXT NOT NULL DEFAULT '';

ALTER TABLE knowledge_ingest_run ADD COLUMN IF NOT EXISTS total_pages INTEGER NOT NULL DEFAULT 0;
ALTER TABLE knowledge_ingest_run ADD COLUMN IF NOT EXISTS processed_pages INTEGER NOT NULL DEFAULT 0;
ALTER TABLE knowledge_ingest_run ADD COLUMN IF NOT EXISTS structured_ref TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_ingest_run ADD COLUMN IF NOT EXISTS embedding_profile TEXT NOT NULL DEFAULT '';

INSERT INTO schema_migrations (version) VALUES ('084')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
