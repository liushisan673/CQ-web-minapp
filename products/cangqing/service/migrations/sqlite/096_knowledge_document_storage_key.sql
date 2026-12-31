-- 082_knowledge_document_storage_key.sql
BEGIN;
ALTER TABLE knowledge_document ADD COLUMN storage_key TEXT NOT NULL DEFAULT '';
INSERT OR IGNORE INTO schema_migrations(version) VALUES ('096');
COMMIT;