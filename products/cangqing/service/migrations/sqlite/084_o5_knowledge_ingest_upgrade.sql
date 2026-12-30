-- 083_o5_knowledge_ingest_upgrade.sql — O5 解析/嵌入/进度升级（SQLite）

BEGIN;

ALTER TABLE knowledge_base ADD COLUMN index_embedding_profile TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_base ADD COLUMN previous_index_collection TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_base ADD COLUMN previous_embedding_profile TEXT NOT NULL DEFAULT '';

ALTER TABLE knowledge_ingest_run ADD COLUMN total_pages INTEGER NOT NULL DEFAULT 0;
ALTER TABLE knowledge_ingest_run ADD COLUMN processed_pages INTEGER NOT NULL DEFAULT 0;
ALTER TABLE knowledge_ingest_run ADD COLUMN structured_ref TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_ingest_run ADD COLUMN embedding_profile TEXT NOT NULL DEFAULT '';

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('084');

COMMIT;
