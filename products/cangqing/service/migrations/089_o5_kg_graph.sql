-- 089_o5_kg_graph.sql — O5 WP16 知识图谱（实体/关系/证据，PostgreSQL）

BEGIN;

CREATE TABLE IF NOT EXISTS kg_entity (
    id            TEXT PRIMARY KEY,
    tenant_id     TEXT NOT NULL DEFAULT 'default',
    scene_id      TEXT NOT NULL,
    asset_id      TEXT NOT NULL,
    entity_type   TEXT NOT NULL DEFAULT 'concept',
    name          TEXT NOT NULL,
    canonical_key TEXT NOT NULL,
    aliases       TEXT NOT NULL DEFAULT '[]',
    properties    TEXT NOT NULL DEFAULT '{}',
    status        TEXT NOT NULL DEFAULT 'draft',
    review_status TEXT NOT NULL DEFAULT 'none',
    source_kind   TEXT NOT NULL DEFAULT 'manual',
    manual_locked INTEGER NOT NULL DEFAULT 0,
    confidence    DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    version       INTEGER NOT NULL DEFAULT 1,
    merged_into   TEXT NOT NULL DEFAULT '',
    metadata      TEXT NOT NULL DEFAULT '{}',
    created_by    TEXT NOT NULL DEFAULT '',
    updated_by    TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_kg_entity_asset
    ON kg_entity (tenant_id, asset_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_kg_entity_canonical
    ON kg_entity (tenant_id, scene_id, entity_type, canonical_key)
    WHERE status <> 'merged';
CREATE INDEX IF NOT EXISTS idx_kg_entity_list
    ON kg_entity (tenant_id, scene_id, entity_type, status, updated_at);
CREATE INDEX IF NOT EXISTS idx_kg_entity_name
    ON kg_entity (tenant_id, scene_id, name);
CREATE INDEX IF NOT EXISTS idx_kg_entity_merged
    ON kg_entity (tenant_id, scene_id, merged_into);

CREATE TABLE IF NOT EXISTS kg_relation (
    id               TEXT PRIMARY KEY,
    tenant_id        TEXT NOT NULL DEFAULT 'default',
    scene_id         TEXT NOT NULL,
    source_entity_id TEXT NOT NULL,
    target_entity_id TEXT NOT NULL,
    relation_type    TEXT NOT NULL,
    properties       TEXT NOT NULL DEFAULT '{}',
    status           TEXT NOT NULL DEFAULT 'draft',
    review_status    TEXT NOT NULL DEFAULT 'none',
    source_kind      TEXT NOT NULL DEFAULT 'manual',
    manual_locked    INTEGER NOT NULL DEFAULT 0,
    confidence       DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    version          INTEGER NOT NULL DEFAULT 1,
    metadata         TEXT NOT NULL DEFAULT '{}',
    created_by       TEXT NOT NULL DEFAULT '',
    updated_by       TEXT NOT NULL DEFAULT '',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_kg_relation_edge
    ON kg_relation (tenant_id, scene_id, source_entity_id, target_entity_id, relation_type)
    WHERE status <> 'archived';
CREATE INDEX IF NOT EXISTS idx_kg_relation_source
    ON kg_relation (tenant_id, scene_id, source_entity_id, relation_type);
CREATE INDEX IF NOT EXISTS idx_kg_relation_target
    ON kg_relation (tenant_id, scene_id, target_entity_id, relation_type);
CREATE INDEX IF NOT EXISTS idx_kg_relation_status
    ON kg_relation (tenant_id, scene_id, status, updated_at);

CREATE TABLE IF NOT EXISTS kg_evidence (
    id                TEXT PRIMARY KEY,
    tenant_id         TEXT NOT NULL DEFAULT 'default',
    scene_id          TEXT NOT NULL,
    entity_id         TEXT NOT NULL DEFAULT '',
    relation_id       TEXT NOT NULL DEFAULT '',
    source_asset_id   TEXT NOT NULL DEFAULT '',
    source_type       TEXT NOT NULL DEFAULT 'manual',
    source_version_id TEXT NOT NULL DEFAULT '',
    page_start        INTEGER NOT NULL DEFAULT 0,
    page_end          INTEGER NOT NULL DEFAULT 0,
    chapter_path      TEXT NOT NULL DEFAULT '',
    locator           TEXT NOT NULL DEFAULT '',
    bbox_json         TEXT NOT NULL DEFAULT '{}',
    quote             TEXT NOT NULL DEFAULT '',
    extractor         TEXT NOT NULL DEFAULT '',
    extractor_version TEXT NOT NULL DEFAULT '',
    confidence        DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    metadata          TEXT NOT NULL DEFAULT '{}',
    created_by        TEXT NOT NULL DEFAULT '',
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_kg_evidence_entity
    ON kg_evidence (tenant_id, scene_id, entity_id, created_at);
CREATE INDEX IF NOT EXISTS idx_kg_evidence_relation
    ON kg_evidence (tenant_id, scene_id, relation_id, created_at);
CREATE INDEX IF NOT EXISTS idx_kg_evidence_source
    ON kg_evidence (tenant_id, scene_id, source_asset_id);

INSERT INTO schema_migrations (version) VALUES ('089')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
