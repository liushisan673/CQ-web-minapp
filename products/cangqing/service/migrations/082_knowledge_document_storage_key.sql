-- 082_knowledge_document_storage_key.sql
BEGIN;
ALTER TABLE knowledge_document ADD COLUMN IF NOT EXISTS storage_key TEXT NOT NULL DEFAULT '';
INSERT INTO schema_migrations(version) VALUES ('082') ON CONFLICT(version) DO NOTHING;
COMMIT;