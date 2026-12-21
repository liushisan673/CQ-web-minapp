-- 063_knowledge_chroma_state.sql — 知识库 Chroma 迁移/重建状态（SQLite）
BEGIN;

CREATE TABLE IF NOT EXISTS knowledge_reindex_state (
    tenant_id        TEXT NOT NULL DEFAULT 'default',
    collection       TEXT NOT NULL,
    backend          TEXT NOT NULL DEFAULT 'chroma',
    embedding_model  TEXT NOT NULL DEFAULT 'all-MiniLM-L6-v2',
    status           TEXT NOT NULL DEFAULT 'pending',
    indexed_docs     INTEGER NOT NULL DEFAULT 0,
    indexed_chunks   INTEGER NOT NULL DEFAULT 0,
    error            TEXT NOT NULL DEFAULT '',
    updated_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (tenant_id, collection)
);

CREATE INDEX IF NOT EXISTS idx_knowledge_reindex_state_status
    ON knowledge_reindex_state (tenant_id, status);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('063');

COMMIT;
