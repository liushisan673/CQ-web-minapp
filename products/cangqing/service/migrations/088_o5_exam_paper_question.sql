-- 088_o5_exam_paper_question.sql — O5 WP15 试题与试卷库（PostgreSQL）

BEGIN;

CREATE TABLE IF NOT EXISTS knowledge_exam_paper (
    id                     TEXT PRIMARY KEY,
    tenant_id              TEXT NOT NULL DEFAULT 'default',
    scene_id               TEXT NOT NULL,
    asset_id               TEXT NOT NULL,
    title                  TEXT NOT NULL DEFAULT '',
    year                   INTEGER NOT NULL DEFAULT 0,
    region                 TEXT NOT NULL DEFAULT '',
    exam_type              TEXT NOT NULL DEFAULT '',
    subject                TEXT NOT NULL DEFAULT '',
    stage                  TEXT NOT NULL DEFAULT '',
    grade                  TEXT NOT NULL DEFAULT '',
    source_type            TEXT NOT NULL DEFAULT 'manual',
    source_file_name       TEXT NOT NULL DEFAULT '',
    source_storage_backend TEXT NOT NULL DEFAULT '',
    source_blob_key        TEXT NOT NULL DEFAULT '',
    source_sha256          TEXT NOT NULL DEFAULT '',
    source_mime_type       TEXT NOT NULL DEFAULT '',
    source_file_size       INTEGER NOT NULL DEFAULT 0,
    source_version_id      TEXT NOT NULL DEFAULT '',
    license_type           TEXT NOT NULL DEFAULT '',
    source_note            TEXT NOT NULL DEFAULT '',
    status                 TEXT NOT NULL DEFAULT 'draft',
    review_status          TEXT NOT NULL DEFAULT 'none',
    metadata               TEXT NOT NULL DEFAULT '{}',
    created_by             TEXT NOT NULL DEFAULT '',
    updated_by             TEXT NOT NULL DEFAULT '',
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_exam_paper_asset
    ON knowledge_exam_paper (tenant_id, asset_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_exam_paper_hierarchy
    ON knowledge_exam_paper (tenant_id, scene_id, year, region, exam_type, subject);
CREATE INDEX IF NOT EXISTS idx_knowledge_exam_paper_list
    ON knowledge_exam_paper (tenant_id, scene_id, status, updated_at);

CREATE TABLE IF NOT EXISTS knowledge_exam_question (
    id                 TEXT PRIMARY KEY,
    tenant_id          TEXT NOT NULL DEFAULT 'default',
    scene_id           TEXT NOT NULL,
    asset_id           TEXT NOT NULL,
    paper_id           TEXT NOT NULL DEFAULT '',
    question_no        TEXT NOT NULL DEFAULT '',
    question_type      TEXT NOT NULL DEFAULT '',
    stem               TEXT NOT NULL DEFAULT '',
    options            TEXT NOT NULL DEFAULT '[]',
    answer             TEXT NOT NULL DEFAULT '',
    analysis           TEXT NOT NULL DEFAULT '',
    difficulty         TEXT NOT NULL DEFAULT '',
    knowledge_point_ids TEXT NOT NULL DEFAULT '[]',
    score              DOUBLE PRECISION NOT NULL DEFAULT 0,
    source_page        INTEGER NOT NULL DEFAULT 0,
    source_page_end    INTEGER NOT NULL DEFAULT 0,
    source_bbox        TEXT NOT NULL DEFAULT '{}',
    source_text        TEXT NOT NULL DEFAULT '',
    source_paper_id    TEXT NOT NULL DEFAULT '',
    source_version_id  TEXT NOT NULL DEFAULT '',
    license_type       TEXT NOT NULL DEFAULT '',
    source_note        TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL DEFAULT 'draft',
    review_status      TEXT NOT NULL DEFAULT 'none',
    metadata           TEXT NOT NULL DEFAULT '{}',
    created_by         TEXT NOT NULL DEFAULT '',
    updated_by         TEXT NOT NULL DEFAULT '',
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_exam_question_asset
    ON knowledge_exam_question (tenant_id, asset_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_exam_question_list
    ON knowledge_exam_question (tenant_id, scene_id, paper_id, question_no);
CREATE INDEX IF NOT EXISTS idx_knowledge_exam_question_filter
    ON knowledge_exam_question (tenant_id, scene_id, question_type, difficulty);
CREATE INDEX IF NOT EXISTS idx_knowledge_exam_question_status
    ON knowledge_exam_question (tenant_id, scene_id, status, updated_at);

INSERT INTO schema_migrations (version) VALUES ('088')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
