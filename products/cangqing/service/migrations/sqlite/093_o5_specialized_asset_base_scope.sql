-- 093_o5_specialized_asset_base_scope.sql — bind extracted image assets to their owning knowledge base (SQLite)
BEGIN;

ALTER TABLE knowledge_image_asset ADD COLUMN knowledge_base_id TEXT NOT NULL DEFAULT '';

UPDATE knowledge_image_asset
SET knowledge_base_id = (
    SELECT d.knowledge_base_id
    FROM knowledge_scene_document d
    WHERE d.tenant_id = knowledge_image_asset.tenant_id
      AND d.scene_id = knowledge_image_asset.scene_id
      AND d.id = knowledge_image_asset.source_document_id
    LIMIT 1
)
WHERE knowledge_base_id = ''
  AND EXISTS (
    SELECT 1 FROM knowledge_scene_document d
    WHERE d.tenant_id = knowledge_image_asset.tenant_id
      AND d.scene_id = knowledge_image_asset.scene_id
      AND d.id = knowledge_image_asset.source_document_id
      AND d.knowledge_base_id <> ''
  );

UPDATE knowledge_asset
SET knowledge_base_id = (
    SELECT i.knowledge_base_id
    FROM knowledge_image_asset i
    WHERE i.tenant_id = knowledge_asset.tenant_id
      AND i.scene_id = knowledge_asset.scene_id
      AND i.asset_id = knowledge_asset.id
    LIMIT 1
)
WHERE asset_type = 'image'
  AND knowledge_base_id = ''
  AND EXISTS (
    SELECT 1 FROM knowledge_image_asset i
    WHERE i.tenant_id = knowledge_asset.tenant_id
      AND i.scene_id = knowledge_asset.scene_id
      AND i.asset_id = knowledge_asset.id
      AND i.knowledge_base_id <> ''
  );

DROP INDEX IF EXISTS uq_knowledge_image_asset_sha;
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_image_asset_sha
    ON knowledge_image_asset (tenant_id, scene_id, knowledge_base_id, sha256);
CREATE INDEX IF NOT EXISTS idx_knowledge_image_asset_base_list
    ON knowledge_image_asset (tenant_id, scene_id, knowledge_base_id, status, updated_at);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('093');
COMMIT;
