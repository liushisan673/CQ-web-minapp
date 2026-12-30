-- 086_o5_standard_chapter_quality.sql — O5 WP13 标准知识、章节物化、文档质量治理（PostgreSQL）

BEGIN;

ALTER TABLE knowledge_asset_review ADD COLUMN IF NOT EXISTS ref_id TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS idx_knowledge_asset_review_ref
    ON knowledge_asset_review (tenant_id, scene_id, ref_id);

CREATE TABLE IF NOT EXISTS knowledge_standard (
    id             TEXT PRIMARY KEY,
    tenant_id      TEXT NOT NULL DEFAULT 'default',
    scene_id       TEXT NOT NULL,
    lineage_id     TEXT NOT NULL DEFAULT '',
    asset_id       TEXT NOT NULL DEFAULT '',
    document_id    TEXT NOT NULL DEFAULT '',
    standard_type  TEXT NOT NULL,
    title          TEXT NOT NULL DEFAULT '',
    summary        TEXT NOT NULL DEFAULT '',
    scope          TEXT NOT NULL DEFAULT '{}',
    effective_from TEXT NOT NULL DEFAULT '',
    effective_to   TEXT NOT NULL DEFAULT '',
    version        INTEGER NOT NULL DEFAULT 1,
    status         TEXT NOT NULL DEFAULT 'draft',
    review_status  TEXT NOT NULL DEFAULT 'none',
    metadata       TEXT NOT NULL DEFAULT '{}',
    created_by     TEXT NOT NULL DEFAULT '',
    updated_by     TEXT NOT NULL DEFAULT '',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_knowledge_standard_list
    ON knowledge_standard (tenant_id, scene_id, standard_type, status, updated_at);
CREATE INDEX IF NOT EXISTS idx_knowledge_standard_document
    ON knowledge_standard (tenant_id, scene_id, document_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_standard_lineage
    ON knowledge_standard (tenant_id, scene_id, lineage_id, version);

CREATE TABLE IF NOT EXISTS knowledge_document_chapter (
    id                  TEXT PRIMARY KEY,
    tenant_id           TEXT NOT NULL DEFAULT 'default',
    scene_id            TEXT NOT NULL,
    document_id         TEXT NOT NULL,
    document_version_id TEXT NOT NULL,
    parent_id           TEXT NOT NULL DEFAULT '',
    chapter_path        TEXT NOT NULL DEFAULT '',
    level               INTEGER NOT NULL DEFAULT 1,
    title               TEXT NOT NULL DEFAULT '',
    page_start          INTEGER NOT NULL DEFAULT 0,
    page_end            INTEGER NOT NULL DEFAULT 0,
    order_index         INTEGER NOT NULL DEFAULT 0,
    block_count         INTEGER NOT NULL DEFAULT 0,
    metadata            TEXT NOT NULL DEFAULT '{}',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_knowledge_chapter_version
    ON knowledge_document_chapter (tenant_id, scene_id, document_version_id, order_index);
CREATE INDEX IF NOT EXISTS idx_knowledge_chapter_document
    ON knowledge_document_chapter (tenant_id, scene_id, document_id, document_version_id);

CREATE TABLE IF NOT EXISTS knowledge_quality_run (
    id             TEXT PRIMARY KEY,
    tenant_id      TEXT NOT NULL DEFAULT 'default',
    scene_id       TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'queued',
    job_id         TEXT NOT NULL DEFAULT '',
    triggered_by   TEXT NOT NULL DEFAULT '',
    rules_snapshot TEXT NOT NULL DEFAULT '{}',
    stats          TEXT NOT NULL DEFAULT '{}',
    error_code     TEXT NOT NULL DEFAULT '',
    error_message  TEXT NOT NULL DEFAULT '',
    started_at     TIMESTAMPTZ,
    finished_at    TIMESTAMPTZ,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_knowledge_quality_run_scene
    ON knowledge_quality_run (tenant_id, scene_id, created_at);

CREATE TABLE IF NOT EXISTS knowledge_quality_issue (
    id                  TEXT PRIMARY KEY,
    tenant_id           TEXT NOT NULL DEFAULT 'default',
    scene_id            TEXT NOT NULL,
    run_id              TEXT NOT NULL DEFAULT '',
    asset_id            TEXT NOT NULL DEFAULT '',
    document_id         TEXT NOT NULL DEFAULT '',
    document_version_id TEXT NOT NULL DEFAULT '',
    issue_type          TEXT NOT NULL,
    fingerprint         TEXT NOT NULL,
    severity            TEXT NOT NULL DEFAULT 'medium',
    status              TEXT NOT NULL DEFAULT 'open',
    title               TEXT NOT NULL DEFAULT '',
    detail              TEXT NOT NULL DEFAULT '',
    evidence            TEXT NOT NULL DEFAULT '{}',
    rule_id             TEXT NOT NULL DEFAULT '',
    created_by          TEXT NOT NULL DEFAULT '',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_by         TEXT NOT NULL DEFAULT '',
    resolved_at         TIMESTAMPTZ,
    resolution_note     TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_quality_issue_fingerprint
    ON knowledge_quality_issue (tenant_id, scene_id, fingerprint);
CREATE INDEX IF NOT EXISTS idx_knowledge_quality_issue_list
    ON knowledge_quality_issue (tenant_id, scene_id, status, severity, updated_at);
CREATE INDEX IF NOT EXISTS idx_knowledge_quality_issue_document
    ON knowledge_quality_issue (tenant_id, scene_id, document_id);

INSERT INTO schema_migrations (version) VALUES ('086')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
