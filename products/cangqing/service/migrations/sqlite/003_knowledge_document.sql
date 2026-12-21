-- 003_knowledge_document.sql — 知识库文档（SQLite 降级版）

BEGIN;

CREATE TABLE IF NOT EXISTS knowledge_document (
    id          TEXT PRIMARY KEY,
    employee_id TEXT NOT NULL,
    filename    TEXT NOT NULL,
    content     TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'upload',
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_knowledge_document_employee
    ON knowledge_document (employee_id, created_at);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('003');

COMMIT;
