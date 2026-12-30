-- 087_o5_image_asset.sql — O5 WP14 图片素材库元数据（PostgreSQL）

BEGIN;

CREATE TABLE IF NOT EXISTS knowledge_image_asset (
    id                TEXT PRIMARY KEY,
    tenant_id         TEXT NOT NULL DEFAULT 'default',
    scene_id          TEXT NOT NULL,
    asset_id          TEXT NOT NULL,
    storage_backend   TEXT NOT NULL DEFAULT 'local',
    blob_key          TEXT NOT NULL,
    sha256            TEXT NOT NULL,
    mime_type         TEXT NOT NULL DEFAULT '',
    file_size         INTEGER NOT NULL DEFAULT 0,
    width             INTEGER NOT NULL DEFAULT 0,
    height            INTEGER NOT NULL DEFAULT 0,
    file_name         TEXT NOT NULL DEFAULT '',
    title             TEXT NOT NULL DEFAULT '',
    description       TEXT NOT NULL DEFAULT '',
    image_type        TEXT NOT NULL DEFAULT 'unclassified',
    stage             TEXT NOT NULL DEFAULT '',
    grade             TEXT NOT NULL DEFAULT '',
    subject           TEXT NOT NULL DEFAULT '',
    textbook_version  TEXT NOT NULL DEFAULT '',
    chapter_path      TEXT NOT NULL DEFAULT '',
    knowledge_points  TEXT NOT NULL DEFAULT '[]',
    tags              TEXT NOT NULL DEFAULT '[]',
    source_type       TEXT NOT NULL DEFAULT 'manual_upload',
    source_document_id TEXT NOT NULL DEFAULT '',
    source_version_id TEXT NOT NULL DEFAULT '',
    source_page       INTEGER NOT NULL DEFAULT 0,
    source_bbox       TEXT NOT NULL DEFAULT '{}',
    source_file_name  TEXT NOT NULL DEFAULT '',
    caption           TEXT NOT NULL DEFAULT '',
    extraction_method TEXT NOT NULL DEFAULT '',
    extractor_version TEXT NOT NULL DEFAULT '',
    ocr_text          TEXT NOT NULL DEFAULT '',
    description_source TEXT NOT NULL DEFAULT '',
    license_type      TEXT NOT NULL DEFAULT '',
    source_note       TEXT NOT NULL DEFAULT '',
    status            TEXT NOT NULL DEFAULT 'draft',
    review_status     TEXT NOT NULL DEFAULT 'none',
    metadata          TEXT NOT NULL DEFAULT '{}',
    created_by        TEXT NOT NULL DEFAULT '',
    updated_by        TEXT NOT NULL DEFAULT '',
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_image_asset_sha
    ON knowledge_image_asset (tenant_id, scene_id, sha256);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_image_asset_asset
    ON knowledge_image_asset (tenant_id, asset_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_image_asset_list
    ON knowledge_image_asset (tenant_id, scene_id, status, updated_at);
CREATE INDEX IF NOT EXISTS idx_knowledge_image_asset_filter
    ON knowledge_image_asset (tenant_id, scene_id, stage, grade, subject);
CREATE INDEX IF NOT EXISTS idx_knowledge_image_asset_source
    ON knowledge_image_asset (tenant_id, scene_id, source_document_id);

INSERT INTO schema_migrations (version) VALUES ('087')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
