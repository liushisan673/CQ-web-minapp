-- 064_knowledge_folder.sql — 知识库目录（SQLite）
-- 最多三级目录（一级分类/二级文件夹/三级子文件夹）；
-- SQLite 不支持 ADD COLUMN IF NOT EXISTS；migration 由 schema_migrations 保证只执行一次。

BEGIN;

CREATE TABLE IF NOT EXISTS knowledge_folder (
    id          TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL DEFAULT 'default',
    employee_id TEXT NOT NULL,
    parent_id   TEXT NOT NULL DEFAULT '',
    name        TEXT NOT NULL,
    depth       INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS knowledge_folder_name_uq
    ON knowledge_folder (tenant_id, employee_id, parent_id, name);
CREATE INDEX IF NOT EXISTS idx_knowledge_folder_employee
    ON knowledge_folder (tenant_id, employee_id, parent_id);

ALTER TABLE knowledge_document ADD COLUMN folder_id TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS idx_knowledge_document_folder
    ON knowledge_document (tenant_id, employee_id, folder_id);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('064');

COMMIT;
