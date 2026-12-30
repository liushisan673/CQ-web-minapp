-- 093_o5_specialized_asset_base_scope.sql — bind extracted image assets to their owning knowledge base (PostgreSQL)
BEGIN;

ALTER TABLE knowledge_image_asset
    ADD COLUMN IF NOT EXISTS knowledge_base_id TEXT NOT NULL DEFAULT '';

UPDATE knowledge_image_asset i
SET knowledge_base_id = d.knowledge_base_id
FROM knowledge_scene_document d
WHERE i.tenant_id = d.tenant_id
  AND i.scene_id = d.scene_id
  AND i.source_document_id = d.id
  AND i.knowledge_base_id = ''
  AND d.knowledge_base_id <> '';

UPDATE knowledge_asset a
SET knowledge_base_id = i.knowledge_base_id
FROM knowledge_image_asset i
WHERE a.id = i.asset_id
  AND a.tenant_id = i.tenant_id
  AND a.scene_id = i.scene_id
  AND a.asset_type = 'image'
  AND a.knowledge_base_id = ''
  AND i.knowledge_base_id <> '';

DROP INDEX IF EXISTS uq_knowledge_image_asset_sha;
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_image_asset_sha
    ON knowledge_image_asset (tenant_id, scene_id, knowledge_base_id, sha256);
CREATE INDEX IF NOT EXISTS idx_knowledge_image_asset_base_list
    ON knowledge_image_asset (tenant_id, scene_id, knowledge_base_id, status, updated_at);

INSERT INTO schema_migrations (version) VALUES ('093')
    ON CONFLICT (version) DO NOTHING;
COMMIT;
