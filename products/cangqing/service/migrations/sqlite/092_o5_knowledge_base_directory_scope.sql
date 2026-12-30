-- 092_o5_knowledge_base_directory_scope.sql — bind O5 assets and directories to a knowledge base (SQLite)
BEGIN;

ALTER TABLE knowledge_asset ADD COLUMN knowledge_base_id TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_directory ADD COLUMN knowledge_base_id TEXT NOT NULL DEFAULT '';

UPDATE knowledge_asset
SET knowledge_base_id = (
    SELECT d.knowledge_base_id
    FROM knowledge_scene_document d
    WHERE d.tenant_id = knowledge_asset.tenant_id
      AND d.scene_id = knowledge_asset.scene_id
      AND d.id = knowledge_asset.source_ref_id
    LIMIT 1
)
WHERE asset_type = 'document'
  AND source_ref_type = 'document'
  AND knowledge_base_id = ''
  AND EXISTS (
    SELECT 1 FROM knowledge_scene_document d
    WHERE d.tenant_id = knowledge_asset.tenant_id
      AND d.scene_id = knowledge_asset.scene_id
      AND d.id = knowledge_asset.source_ref_id
      AND d.knowledge_base_id <> ''
  );

UPDATE knowledge_directory
SET knowledge_base_id = (
    SELECT MIN(a.knowledge_base_id)
    FROM knowledge_directory_asset da
    JOIN knowledge_asset a
      ON a.id = da.asset_id
     AND a.tenant_id = da.tenant_id
     AND a.scene_id = da.scene_id
    WHERE da.tenant_id = knowledge_directory.tenant_id
      AND da.scene_id = knowledge_directory.scene_id
      AND da.directory_id = knowledge_directory.id
    HAVING COUNT(*) = COUNT(NULLIF(a.knowledge_base_id, ''))
       AND COUNT(DISTINCT a.knowledge_base_id) = 1
)
WHERE knowledge_base_id = ''
  AND EXISTS (
    SELECT 1
    FROM knowledge_directory_asset da
    JOIN knowledge_asset a
      ON a.id = da.asset_id
     AND a.tenant_id = da.tenant_id
     AND a.scene_id = da.scene_id
    WHERE da.tenant_id = knowledge_directory.tenant_id
      AND da.scene_id = knowledge_directory.scene_id
      AND da.directory_id = knowledge_directory.id
    GROUP BY da.directory_id
    HAVING COUNT(*) = COUNT(NULLIF(a.knowledge_base_id, ''))
       AND COUNT(DISTINCT a.knowledge_base_id) = 1
);

DROP INDEX IF EXISTS uq_knowledge_directory_sibling_name;
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_directory_sibling_name
    ON knowledge_directory (tenant_id, scene_id, knowledge_base_id, parent_id, name);
CREATE INDEX IF NOT EXISTS idx_knowledge_directory_base_tree
    ON knowledge_directory (tenant_id, scene_id, knowledge_base_id, parent_id, order_index);
CREATE INDEX IF NOT EXISTS idx_knowledge_asset_base_list
    ON knowledge_asset (tenant_id, scene_id, knowledge_base_id, asset_type, status, updated_at);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('092');
COMMIT;
