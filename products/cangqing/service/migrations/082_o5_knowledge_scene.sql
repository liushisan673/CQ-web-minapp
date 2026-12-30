-- =====================================================================
-- 082_o5_knowledge_scene.sql — O5 独立知识场景领域模型（PostgreSQL）
-- O5 与旧员工知识库分离领域表；不修改旧 knowledge_document / knowledge_chunk。
-- =====================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS knowledge_scene (
    id                       TEXT PRIMARY KEY,
    tenant_id                TEXT NOT NULL DEFAULT 'default',
    scene_key                TEXT NOT NULL,
    name                     TEXT NOT NULL,
    description              TEXT NOT NULL DEFAULT '',
    icon                     TEXT NOT NULL DEFAULT '',
    status                   TEXT NOT NULL DEFAULT 'draft', -- draft | active | disabled | archived
    metadata_schema          TEXT NOT NULL DEFAULT '{}',
    metadata_schema_version  INTEGER NOT NULL DEFAULT 1,
    retrieval_config         TEXT NOT NULL DEFAULT '{}',
    retrieval_config_version INTEGER NOT NULL DEFAULT 1,
    created_by               TEXT NOT NULL DEFAULT '',
    updated_by               TEXT NOT NULL DEFAULT '',
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    archived_at              TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_scene_key
    ON knowledge_scene (tenant_id, scene_key);
CREATE INDEX IF NOT EXISTS idx_knowledge_scene_status
    ON knowledge_scene (tenant_id, status, updated_at);

CREATE TABLE IF NOT EXISTS knowledge_base (
    id                       TEXT PRIMARY KEY,
    tenant_id                TEXT NOT NULL DEFAULT 'default',
    scene_id                 TEXT NOT NULL,
    base_key                 TEXT NOT NULL,
    name                     TEXT NOT NULL,
    description              TEXT NOT NULL DEFAULT '',
    base_type                TEXT NOT NULL DEFAULT 'document', -- document | structured | mixed
    status                   TEXT NOT NULL DEFAULT 'active',    -- active | disabled | archived
    retrieval_config         TEXT NOT NULL DEFAULT '{}',
    retrieval_config_version INTEGER NOT NULL DEFAULT 1,
    metadata                 TEXT NOT NULL DEFAULT '{}',
    index_collection         TEXT NOT NULL DEFAULT '',          -- 内部技术字段：重建时指向新 collection
    created_by               TEXT NOT NULL DEFAULT '',
    updated_by               TEXT NOT NULL DEFAULT '',
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    archived_at              TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_base_key
    ON knowledge_base (tenant_id, scene_id, base_key);
CREATE INDEX IF NOT EXISTS idx_knowledge_base_status
    ON knowledge_base (tenant_id, scene_id, status, updated_at);

CREATE TABLE IF NOT EXISTS knowledge_scene_document (
    id                       TEXT PRIMARY KEY,
    tenant_id                TEXT NOT NULL DEFAULT 'default',
    scene_id                 TEXT NOT NULL,
    knowledge_base_id        TEXT NOT NULL,
    document_key             TEXT NOT NULL,
    file_name                TEXT NOT NULL,
    source                   TEXT NOT NULL DEFAULT 'upload', -- upload | import | url | api | system
    content_type             TEXT NOT NULL DEFAULT '',
    mime_type                TEXT NOT NULL DEFAULT '',
    metadata                 TEXT NOT NULL DEFAULT '{}',
    metadata_schema_version  INTEGER NOT NULL DEFAULT 1,
    current_version_id       TEXT,
    status                   TEXT NOT NULL DEFAULT 'uploaded', -- uploaded | queued | processing | ready | failed | paused | deleted
    deleted_at               TIMESTAMPTZ,
    created_by               TEXT NOT NULL DEFAULT '',
    updated_by               TEXT NOT NULL DEFAULT '',
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_scene_document_key
    ON knowledge_scene_document (tenant_id, knowledge_base_id, document_key);
CREATE INDEX IF NOT EXISTS idx_knowledge_scene_document_list
    ON knowledge_scene_document (tenant_id, scene_id, knowledge_base_id, created_at);
CREATE INDEX IF NOT EXISTS idx_knowledge_scene_document_status
    ON knowledge_scene_document (tenant_id, knowledge_base_id, status);

CREATE TABLE IF NOT EXISTS knowledge_document_version (
    id                      TEXT PRIMARY KEY,
    tenant_id               TEXT NOT NULL DEFAULT 'default',
    scene_id                TEXT NOT NULL,
    knowledge_base_id       TEXT NOT NULL,
    document_id             TEXT NOT NULL,
    version_no              INTEGER NOT NULL,
    file_name               TEXT NOT NULL,
    mime_type               TEXT NOT NULL DEFAULT '',
    file_size               INTEGER NOT NULL DEFAULT 0,
    content_sha256          TEXT NOT NULL,
    storage_backend         TEXT NOT NULL DEFAULT 'local', -- local | minio | oss
    blob_key                TEXT NOT NULL,
    extracted_text_sha256   TEXT,
    parser_name             TEXT,
    parser_version          TEXT,
    status                  TEXT NOT NULL DEFAULT 'uploaded', -- uploaded | processing | ready | failed | superseded
    source_info             TEXT NOT NULL DEFAULT '{}',
    created_by              TEXT NOT NULL DEFAULT '',
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    error_code              TEXT,
    error_message           TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_document_version_no
    ON knowledge_document_version (tenant_id, document_id, version_no);
CREATE INDEX IF NOT EXISTS idx_knowledge_document_version_scope
    ON knowledge_document_version (tenant_id, scene_id, knowledge_base_id, document_id);

CREATE TABLE IF NOT EXISTS knowledge_scene_chunk (
    id                    TEXT PRIMARY KEY,
    tenant_id             TEXT NOT NULL DEFAULT 'default',
    scene_id              TEXT NOT NULL,
    knowledge_base_id     TEXT NOT NULL,
    document_id           TEXT NOT NULL,
    document_version_id   TEXT NOT NULL,
    chunk_no              INTEGER NOT NULL,
    kind                  TEXT NOT NULL DEFAULT 'text',
    heading_path          TEXT NOT NULL DEFAULT '',
    locator               TEXT NOT NULL DEFAULT '',
    text                  TEXT NOT NULL,
    embedding_text        TEXT NOT NULL DEFAULT '',
    char_start            INTEGER NOT NULL DEFAULT 0,
    char_end              INTEGER NOT NULL DEFAULT 0,
    content_sha256        TEXT NOT NULL DEFAULT '',
    metadata              TEXT NOT NULL DEFAULT '{}',
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_scene_chunk_no
    ON knowledge_scene_chunk (tenant_id, document_version_id, chunk_no);
CREATE INDEX IF NOT EXISTS idx_knowledge_scene_chunk_scope
    ON knowledge_scene_chunk (tenant_id, scene_id, knowledge_base_id, document_version_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_scene_chunk_doc
    ON knowledge_scene_chunk (tenant_id, document_id);

CREATE TABLE IF NOT EXISTS knowledge_scene_agent_binding (
    id                 TEXT PRIMARY KEY,
    tenant_id          TEXT NOT NULL DEFAULT 'default',
    scene_id           TEXT NOT NULL,
    employee_id        TEXT NOT NULL,
    access_mode        TEXT NOT NULL DEFAULT 'read',
    status             TEXT NOT NULL DEFAULT 'active', -- active | revoked
    retrieval_profile  TEXT NOT NULL DEFAULT '{}',
    created_by         TEXT NOT NULL DEFAULT '',
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at         TIMESTAMPTZ,
    revoked_by         TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_scene_binding
    ON knowledge_scene_agent_binding (tenant_id, scene_id, employee_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_scene_binding_agent
    ON knowledge_scene_agent_binding (tenant_id, employee_id, status);

CREATE TABLE IF NOT EXISTS knowledge_ingest_run (
    id                     TEXT PRIMARY KEY,
    tenant_id              TEXT NOT NULL DEFAULT 'default',
    scene_id               TEXT NOT NULL,
    knowledge_base_id      TEXT NOT NULL,
    document_id            TEXT NOT NULL,
    document_version_id    TEXT NOT NULL,
    job_id                 TEXT,
    status                 TEXT NOT NULL DEFAULT 'queued', -- queued|parsing|chunking|embedding|indexing|succeeded|failed|cancelled|dead_letter
    progress               INTEGER NOT NULL DEFAULT 0,
    stage                  TEXT NOT NULL DEFAULT 'queued',
    attempt                INTEGER NOT NULL DEFAULT 0,
    idempotency_key        TEXT NOT NULL,
    pipeline_version       TEXT NOT NULL DEFAULT 'v1',
    parser_result          TEXT NOT NULL DEFAULT '{}',
    chunk_count            INTEGER NOT NULL DEFAULT 0,
    embedding_count        INTEGER NOT NULL DEFAULT 0,
    vector_indexed_count   INTEGER NOT NULL DEFAULT 0,
    fts_indexed_count      INTEGER NOT NULL DEFAULT 0,
    retrieval_health       TEXT NOT NULL DEFAULT 'pending', -- pending|healthy|degraded|unavailable
    error_code             TEXT,
    error_message          TEXT,
    started_at             TIMESTAMPTZ,
    finished_at            TIMESTAMPTZ,
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_ingest_run_idem
    ON knowledge_ingest_run (tenant_id, idempotency_key);
CREATE INDEX IF NOT EXISTS idx_knowledge_ingest_run_list
    ON knowledge_ingest_run (tenant_id, scene_id, status, created_at);
CREATE INDEX IF NOT EXISTS idx_knowledge_ingest_run_version
    ON knowledge_ingest_run (tenant_id, document_version_id, created_at);

CREATE TABLE IF NOT EXISTS knowledge_index_outbox (
    id                    TEXT PRIMARY KEY,
    tenant_id             TEXT NOT NULL DEFAULT 'default',
    scene_id              TEXT NOT NULL,
    knowledge_base_id     TEXT NOT NULL,
    document_id           TEXT NOT NULL DEFAULT '',
    document_version_id   TEXT NOT NULL DEFAULT '',
    operation             TEXT NOT NULL, -- upsert | delete | rebuild
    operation_key         TEXT NOT NULL,
    status                TEXT NOT NULL DEFAULT 'pending', -- pending | processing | succeeded | failed
    payload               TEXT NOT NULL DEFAULT '{}',
    attempt               INTEGER NOT NULL DEFAULT 0,
    next_retry_at         TIMESTAMPTZ,
    last_error            TEXT NOT NULL DEFAULT '',
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_index_outbox_key
    ON knowledge_index_outbox (tenant_id, operation_key);
CREATE INDEX IF NOT EXISTS idx_knowledge_index_outbox_due
    ON knowledge_index_outbox (tenant_id, status, next_retry_at);
CREATE INDEX IF NOT EXISTS idx_knowledge_index_outbox_scope
    ON knowledge_index_outbox (tenant_id, scene_id, knowledge_base_id);

CREATE TABLE IF NOT EXISTS knowledge_config_version (
    id             TEXT PRIMARY KEY,
    tenant_id      TEXT NOT NULL DEFAULT 'default',
    scope_type     TEXT NOT NULL, -- platform | scene | knowledge_base
    scope_id       TEXT NOT NULL,
    config_type    TEXT NOT NULL, -- metadata_schema | retrieval_config
    version_no     INTEGER NOT NULL,
    config_json    TEXT NOT NULL DEFAULT '{}',
    schema_version INTEGER NOT NULL DEFAULT 1,
    created_by     TEXT NOT NULL DEFAULT '',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    change_reason  TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_config_version
    ON knowledge_config_version (tenant_id, scope_type, scope_id, config_type, version_no);

INSERT INTO schema_migrations (version) VALUES ('082')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
