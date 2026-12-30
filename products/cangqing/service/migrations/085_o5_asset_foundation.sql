-- 085_o5_asset_foundation.sql — O5 WP12 场景扩展、统一资产、目录树、关系/审核/来源（PostgreSQL）

BEGIN;

ALTER TABLE knowledge_scene ADD COLUMN IF NOT EXISTS scene_type TEXT NOT NULL DEFAULT 'education';
ALTER TABLE knowledge_scene_document ADD COLUMN IF NOT EXISTS asset_id TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS idx_knowledge_scene_document_asset
    ON knowledge_scene_document (tenant_id, asset_id);

CREATE TABLE IF NOT EXISTS knowledge_asset (
    id              TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL DEFAULT 'default',
    scene_id        TEXT NOT NULL,
    asset_type      TEXT NOT NULL,
    source_type     TEXT NOT NULL DEFAULT 'manual',
    source_ref_type TEXT NOT NULL DEFAULT '',
    source_ref_id   TEXT NOT NULL DEFAULT '',
    title           TEXT NOT NULL DEFAULT '',
    description     TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'draft',
    review_status   TEXT NOT NULL DEFAULT 'none',
    version         INTEGER NOT NULL DEFAULT 1,
    metadata        TEXT NOT NULL DEFAULT '{}',
    created_by      TEXT NOT NULL DEFAULT '',
    updated_by      TEXT NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_asset_source_ref
    ON knowledge_asset (tenant_id, scene_id, asset_type, source_ref_type, source_ref_id)
    WHERE source_ref_id <> '';
CREATE INDEX IF NOT EXISTS idx_knowledge_asset_list
    ON knowledge_asset (tenant_id, scene_id, asset_type, status, updated_at);
CREATE INDEX IF NOT EXISTS idx_knowledge_asset_review
    ON knowledge_asset (tenant_id, scene_id, review_status);

CREATE TABLE IF NOT EXISTS knowledge_asset_relation (
    id            TEXT PRIMARY KEY,
    tenant_id     TEXT NOT NULL DEFAULT 'default',
    scene_id      TEXT NOT NULL,
    from_asset_id TEXT NOT NULL,
    to_asset_id   TEXT NOT NULL,
    relation_type TEXT NOT NULL,
    metadata      TEXT NOT NULL DEFAULT '{}',
    created_by    TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_asset_relation
    ON knowledge_asset_relation (tenant_id, scene_id, from_asset_id, to_asset_id, relation_type);
CREATE INDEX IF NOT EXISTS idx_knowledge_asset_relation_to
    ON knowledge_asset_relation (tenant_id, scene_id, to_asset_id, relation_type);

CREATE TABLE IF NOT EXISTS knowledge_asset_review (
    id          TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL DEFAULT 'default',
    scene_id    TEXT NOT NULL,
    asset_id    TEXT NOT NULL,
    asset_type  TEXT NOT NULL DEFAULT '',
    review_type TEXT NOT NULL DEFAULT 'manual_review',
    action      TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT '',
    reviewer    TEXT NOT NULL DEFAULT '',
    reason      TEXT NOT NULL DEFAULT '',
    before_json TEXT NOT NULL DEFAULT '{}',
    after_json  TEXT NOT NULL DEFAULT '{}',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_knowledge_asset_review_asset
    ON knowledge_asset_review (tenant_id, scene_id, asset_id, created_at);
CREATE INDEX IF NOT EXISTS idx_knowledge_asset_review_status
    ON knowledge_asset_review (tenant_id, scene_id, status);

CREATE TABLE IF NOT EXISTS knowledge_asset_source (
    id               TEXT PRIMARY KEY,
    tenant_id        TEXT NOT NULL DEFAULT 'default',
    scene_id         TEXT NOT NULL,
    asset_id         TEXT NOT NULL,
    source_type      TEXT NOT NULL DEFAULT '',
    source_ref_type  TEXT NOT NULL DEFAULT '',
    source_ref_id    TEXT NOT NULL DEFAULT '',
    source_version_id TEXT NOT NULL DEFAULT '',
    page_start       INTEGER NOT NULL DEFAULT 0,
    page_end         INTEGER NOT NULL DEFAULT 0,
    chapter_path     TEXT NOT NULL DEFAULT '',
    locator          TEXT NOT NULL DEFAULT '',
    bbox_json        TEXT NOT NULL DEFAULT '{}',
    quote            TEXT NOT NULL DEFAULT '',
    extractor        TEXT NOT NULL DEFAULT '',
    extractor_version TEXT NOT NULL DEFAULT '',
    confidence       DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_knowledge_asset_source_asset
    ON knowledge_asset_source (tenant_id, scene_id, asset_id, created_at);

CREATE TABLE IF NOT EXISTS knowledge_directory (
    id          TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL DEFAULT 'default',
    scene_id    TEXT NOT NULL,
    parent_id   TEXT NOT NULL DEFAULT '',
    name        TEXT NOT NULL,
    node_type   TEXT NOT NULL DEFAULT 'custom',
    order_index INTEGER NOT NULL DEFAULT 0,
    is_system   INTEGER NOT NULL DEFAULT 0,
    metadata    TEXT NOT NULL DEFAULT '{}',
    created_by  TEXT NOT NULL DEFAULT '',
    updated_by  TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_directory_sibling_name
    ON knowledge_directory (tenant_id, scene_id, parent_id, name);
CREATE INDEX IF NOT EXISTS idx_knowledge_directory_tree
    ON knowledge_directory (tenant_id, scene_id, parent_id, order_index);

CREATE TABLE IF NOT EXISTS knowledge_directory_asset (
    id           TEXT PRIMARY KEY,
    tenant_id    TEXT NOT NULL DEFAULT 'default',
    scene_id     TEXT NOT NULL,
    directory_id TEXT NOT NULL,
    asset_id     TEXT NOT NULL,
    created_by   TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_directory_asset
    ON knowledge_directory_asset (tenant_id, directory_id, asset_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_directory_asset_asset
    ON knowledge_directory_asset (tenant_id, scene_id, asset_id);

INSERT INTO schema_migrations (version) VALUES ('085')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
