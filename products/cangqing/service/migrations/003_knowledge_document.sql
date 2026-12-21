-- 003_knowledge_document.sql — 知识库文档（上传 + 场景包 library 持久化）
-- 让控制台可以上传/重建，而不仅依赖导入时的一次性向量写入。

BEGIN;

CREATE TABLE IF NOT EXISTS knowledge_document (
    id          TEXT PRIMARY KEY,
    employee_id TEXT NOT NULL REFERENCES employee(id),
    filename    TEXT NOT NULL,
    content     TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'upload',   -- pack | upload
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_knowledge_document_employee
    ON knowledge_document (employee_id, created_at);

INSERT INTO schema_migrations (version) VALUES ('003')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
