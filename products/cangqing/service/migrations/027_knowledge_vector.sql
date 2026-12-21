-- 027_knowledge_vector.sql — 内置轻量向量库（PostgreSQL）
BEGIN;

CREATE TABLE IF NOT EXISTS knowledge_vector (
    collection TEXT NOT NULL,
    id TEXT NOT NULL,
    vector TEXT NOT NULL,
    payload TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (collection, id)
);

CREATE INDEX IF NOT EXISTS idx_knowledge_vector_collection
    ON knowledge_vector(collection);

INSERT INTO schema_migrations (version) VALUES ('027')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
