-- =====================================================================
-- 063_knowledge_chroma_state.sql — 知识库 Chroma 迁移/重建状态（PostgreSQL）
-- 记录每个租户/逻辑 collection 的向量库后端、嵌入模型与重建进度；
-- 旧 knowledge_vector 表保留不删除（不再读取，本次不迁 hash 向量）。
-- =====================================================================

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
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (tenant_id, collection)
);

CREATE INDEX IF NOT EXISTS idx_knowledge_reindex_state_status
    ON knowledge_reindex_state (tenant_id, status);

INSERT INTO schema_migrations (version) VALUES ('063')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
