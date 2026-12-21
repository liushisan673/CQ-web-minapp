-- =====================================================================
-- 064_knowledge_folder.sql — 知识库目录（PostgreSQL）
-- 用户自建、最多三级目录（一级分类/二级文件夹/三级子文件夹），用于整理上传文档；
-- 不改变租户/员工检索集合隔离。
-- =====================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS knowledge_folder (
    id          TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL DEFAULT 'default',
    employee_id TEXT NOT NULL,
    parent_id   TEXT NOT NULL DEFAULT '',
    name        TEXT NOT NULL,
    depth       INTEGER NOT NULL DEFAULT 1,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS knowledge_folder_name_uq
    ON knowledge_folder (tenant_id, employee_id, parent_id, name);
CREATE INDEX IF NOT EXISTS idx_knowledge_folder_employee
    ON knowledge_folder (tenant_id, employee_id, parent_id);

ALTER TABLE knowledge_document ADD COLUMN IF NOT EXISTS folder_id TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS idx_knowledge_document_folder
    ON knowledge_document (tenant_id, employee_id, folder_id);

INSERT INTO schema_migrations (version) VALUES ('064')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
