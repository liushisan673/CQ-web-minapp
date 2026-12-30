-- 092_o5_knowledge_base_directory_scope.sql — bind O5 assets and directories to a knowledge base (PostgreSQL)
BEGIN;

ALTER TABLE knowledge_asset
    ADD COLUMN IF NOT EXISTS knowledge_base_id TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_directory
    ADD COLUMN IF NOT EXISTS knowledge_base_id TEXT NOT NULL DEFAULT '';

-- Document assets have an authoritative knowledge-base owner on the document row.
UPDATE knowledge_asset a
SET knowledge_base_id = d.knowledge_base_id
FROM knowledge_scene_document d
WHERE a.tenant_id = d.tenant_id
  AND a.scene_id = d.scene_id
  AND a.asset_type = 'document'
  AND a.source_ref_type = 'document'
  AND a.source_ref_id = d.id
  AND a.knowledge_base_id = ''
  AND d.knowledge_base_id <> '';

-- Existing directories are promoted only when every linked asset belongs to the
-- same non-empty knowledge base. Ambiguous and scene-level legacy trees remain
-- unassigned rather than being silently moved into an arbitrary knowledge base.
UPDATE knowledge_directory d
SET knowledge_base_id = scoped.knowledge_base_id
FROM (
    SELECT da.tenant_id, da.scene_id, da.directory_id,
           MIN(a.knowledge_base_id) AS knowledge_base_id
    FROM knowledge_directory_asset da
    JOIN knowledge_asset a
      ON a.id = da.asset_id
     AND a.tenant_id = da.tenant_id
     AND a.scene_id = da.scene_id
    GROUP BY da.tenant_id, da.scene_id, da.directory_id
    HAVING COUNT(*) = COUNT(NULLIF(a.knowledge_base_id, ''))
       AND COUNT(DISTINCT a.knowledge_base_id) = 1
) scoped
WHERE d.tenant_id = scoped.tenant_id
  AND d.scene_id = scoped.scene_id
  AND d.id = scoped.directory_id
  AND d.knowledge_base_id = '';

DROP INDEX IF EXISTS uq_knowledge_directory_sibling_name;
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_directory_sibling_name
    ON knowledge_directory (tenant_id, scene_id, knowledge_base_id, parent_id, name);
CREATE INDEX IF NOT EXISTS idx_knowledge_directory_base_tree
    ON knowledge_directory (tenant_id, scene_id, knowledge_base_id, parent_id, order_index);
CREATE INDEX IF NOT EXISTS idx_knowledge_asset_base_list
    ON knowledge_asset (tenant_id, scene_id, knowledge_base_id, asset_type, status, updated_at);

INSERT INTO schema_migrations (version) VALUES ('092')
    ON CONFLICT (version) DO NOTHING;
COMMIT;
