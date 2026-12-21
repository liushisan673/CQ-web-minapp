-- =====================================================================
-- 059_knowledge_ingest_status.sql — 项目大附件自动入库状态（PostgreSQL）
-- 仅 source='project_file' 使用 ingest_status / ingest_error / truncated；
-- pack/upload 文档保持原有整篇向量逻辑（ingest_status=''）。
-- =====================================================================

BEGIN;

ALTER TABLE knowledge_document ADD COLUMN IF NOT EXISTS ingest_status TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_document ADD COLUMN IF NOT EXISTS ingest_error TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_document ADD COLUMN IF NOT EXISTS truncated INTEGER NOT NULL DEFAULT 0;

UPDATE knowledge_document SET ingest_status = 'ready'
    WHERE source = 'project_file' AND ingest_status = '';

CREATE UNIQUE INDEX IF NOT EXISTS knowledge_document_project_file_uq
    ON knowledge_document (tenant_id, employee_id, project_id, source_path)
    WHERE source = 'project_file';

INSERT INTO schema_migrations (version) VALUES ('059')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
