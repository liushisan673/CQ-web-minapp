-- =====================================================================
-- 052_knowledge_chunk.sql — 知识库结构切片与附件自动入库（PostgreSQL）
-- knowledge_document 增加结构/来源字段；knowledge_chunk 存切片结果
-- （kind / heading_path / locator / 字符区间），向量按切片重建。
-- =====================================================================

BEGIN;

ALTER TABLE knowledge_document ADD COLUMN IF NOT EXISTS content_sha256 TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_document ADD COLUMN IF NOT EXISTS source_ref TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_document ADD COLUMN IF NOT EXISTS project_id TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_document ADD COLUMN IF NOT EXISTS source_path TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_document ADD COLUMN IF NOT EXISTS chunk_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE knowledge_document ADD COLUMN IF NOT EXISTS structure TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS knowledge_chunk (
    id           TEXT PRIMARY KEY,
    tenant_id    TEXT NOT NULL DEFAULT 'default',
    doc_id       TEXT NOT NULL,
    ordinal      INTEGER NOT NULL,
    kind         TEXT NOT NULL DEFAULT 'text',
    heading_path TEXT NOT NULL DEFAULT '',
    locator      TEXT NOT NULL DEFAULT '',
    text         TEXT NOT NULL,
    char_start   INTEGER NOT NULL DEFAULT 0,
    char_end     INTEGER NOT NULL DEFAULT 0,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS knowledge_chunk_tenant_doc_ordinal_uq
    ON knowledge_chunk (tenant_id, doc_id, ordinal);
CREATE INDEX IF NOT EXISTS idx_knowledge_chunk_tenant_doc
    ON knowledge_chunk (tenant_id, doc_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_document_sha
    ON knowledge_document (tenant_id, employee_id, content_sha256);
CREATE INDEX IF NOT EXISTS idx_knowledge_document_project
    ON knowledge_document (tenant_id, project_id, source_path);

INSERT INTO schema_migrations (version) VALUES ('052')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
