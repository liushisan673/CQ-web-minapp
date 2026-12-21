-- =====================================================================
-- 066_file_versioning_review.sql — 智能体文件版本管理与变更审查（PostgreSQL）
-- 仅加列/建表，不做有风险的数据归并；存量文件身份由运行时 ensure_baseline 幂等补齐。
-- =====================================================================

BEGIN;

-- 1) project_file：文件身份与当前版本号
ALTER TABLE project_file ADD COLUMN IF NOT EXISTS file_id TEXT;
ALTER TABLE project_file ADD COLUMN IF NOT EXISTS revision_no INTEGER NOT NULL DEFAULT 1;
ALTER TABLE project_file ADD COLUMN IF NOT EXISTS updated_at TEXT;

CREATE UNIQUE INDEX IF NOT EXISTS uq_project_file_file_id
    ON project_file (tenant_id, project_id, file_id);
CREATE INDEX IF NOT EXISTS idx_project_file_sha
    ON project_file (tenant_id, project_id, sha256);

-- 2) project_file_version：版本链扩展
ALTER TABLE project_file_version ADD COLUMN IF NOT EXISTS file_id TEXT;
ALTER TABLE project_file_version ADD COLUMN IF NOT EXISTS revision_no INTEGER;
ALTER TABLE project_file_version ADD COLUMN IF NOT EXISTS previous_path TEXT;
ALTER TABLE project_file_version ADD COLUMN IF NOT EXISTS deleted INTEGER NOT NULL DEFAULT 0;
ALTER TABLE project_file_version ADD COLUMN IF NOT EXISTS change_type TEXT NOT NULL DEFAULT 'legacy';
ALTER TABLE project_file_version ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'legacy';
ALTER TABLE project_file_version ADD COLUMN IF NOT EXISTS legacy_unlinked INTEGER NOT NULL DEFAULT 0;
ALTER TABLE project_file_version ADD COLUMN IF NOT EXISTS change_set_id TEXT;
ALTER TABLE project_file_version ADD COLUMN IF NOT EXISTS actor TEXT;
ALTER TABLE project_file_version ADD COLUMN IF NOT EXISTS employee_id TEXT;
ALTER TABLE project_file_version ADD COLUMN IF NOT EXISTS session_id TEXT;
ALTER TABLE project_file_version ADD COLUMN IF NOT EXISTS summary TEXT;

CREATE UNIQUE INDEX IF NOT EXISTS uq_project_file_version_file_rev
    ON project_file_version (tenant_id, project_id, file_id, revision_no);
CREATE INDEX IF NOT EXISTS idx_project_file_version_storage
    ON project_file_version (storage_rel);
CREATE INDEX IF NOT EXISTS idx_project_file_version_file
    ON project_file_version (tenant_id, project_id, file_id, revision_no);

-- 3) artifact_change_set
CREATE TABLE IF NOT EXISTS artifact_change_set (
    id                      TEXT PRIMARY KEY,
    tenant_id               TEXT NOT NULL DEFAULT 'default',
    project_id              TEXT NOT NULL,
    origin_type             TEXT NOT NULL DEFAULT 'unknown',
    origin_id               TEXT NOT NULL DEFAULT '',
    origin_meta             TEXT NOT NULL DEFAULT '{}',
    session_id              TEXT,
    employee_id             TEXT,
    parent_change_set_id    TEXT,
    turn_key                TEXT NOT NULL,
    title                   TEXT NOT NULL DEFAULT '',
    summary                 TEXT NOT NULL DEFAULT '',
    status                  TEXT NOT NULL DEFAULT 'pending',
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL,
    reviewed_at             TEXT,
    reviewed_by             TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_artifact_change_set_turn
    ON artifact_change_set (tenant_id, project_id, turn_key);
CREATE INDEX IF NOT EXISTS idx_artifact_change_set_status
    ON artifact_change_set (tenant_id, project_id, status);
CREATE INDEX IF NOT EXISTS idx_artifact_change_set_parent
    ON artifact_change_set (tenant_id, project_id, parent_change_set_id);

-- 4) artifact_file_change
CREATE TABLE IF NOT EXISTS artifact_file_change (
    id                      TEXT PRIMARY KEY,
    tenant_id               TEXT NOT NULL DEFAULT 'default',
    project_id              TEXT NOT NULL,
    change_set_id           TEXT NOT NULL,
    file_id                 TEXT NOT NULL,
    change_type             TEXT NOT NULL,
    old_path                TEXT,
    new_path                TEXT,
    base_sha                TEXT,
    base_revision_no        INTEGER NOT NULL DEFAULT 0,
    new_sha                 TEXT,
    new_size                INTEGER,
    new_content_type        TEXT,
    storage_rel             TEXT,
    status                  TEXT NOT NULL DEFAULT 'pending',
    conflict_reason         TEXT,
    lock_version            INTEGER NOT NULL DEFAULT 1,
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_artifact_file_change_file
    ON artifact_file_change (change_set_id, file_id);
CREATE INDEX IF NOT EXISTS idx_artifact_file_change_status
    ON artifact_file_change (tenant_id, project_id, status);
CREATE INDEX IF NOT EXISTS idx_artifact_file_change_cs_status
    ON artifact_file_change (change_set_id, status);
CREATE INDEX IF NOT EXISTS idx_artifact_file_change_storage
    ON artifact_file_change (storage_rel);

-- 5) artifact_review
CREATE TABLE IF NOT EXISTS artifact_review (
    id                      TEXT PRIMARY KEY,
    tenant_id               TEXT NOT NULL DEFAULT 'default',
    project_id              TEXT NOT NULL,
    change_set_id           TEXT NOT NULL,
    file_change_id          TEXT,
    scope                   TEXT NOT NULL,
    actor_type              TEXT NOT NULL,
    actor                   TEXT NOT NULL,
    action                  TEXT NOT NULL,
    reason_code             TEXT,
    comment                 TEXT NOT NULL DEFAULT '',
    created_at              TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_artifact_review_cs
    ON artifact_review (tenant_id, change_set_id, created_at);
CREATE INDEX IF NOT EXISTS idx_artifact_review_reason
    ON artifact_review (tenant_id, project_id, reason_code);

-- 6) project_revision
CREATE TABLE IF NOT EXISTS project_revision (
    id                      TEXT PRIMARY KEY,
    tenant_id               TEXT NOT NULL DEFAULT 'default',
    project_id              TEXT NOT NULL,
    seq                     INTEGER NOT NULL,
    source                  TEXT NOT NULL,
    change_set_id           TEXT,
    apply_id                TEXT,
    actor                   TEXT,
    summary                 TEXT NOT NULL DEFAULT '',
    manifest_sha256         TEXT NOT NULL DEFAULT '',
    file_count              INTEGER NOT NULL DEFAULT 0,
    parent_revision_id      TEXT,
    created_at              TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_project_revision_seq
    ON project_revision (tenant_id, project_id, seq);
CREATE INDEX IF NOT EXISTS idx_project_revision_created
    ON project_revision (tenant_id, project_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_project_revision_apply
    ON project_revision (apply_id);

-- 7) project_revision_item
CREATE TABLE IF NOT EXISTS project_revision_item (
    id                  TEXT PRIMARY KEY,
    tenant_id           TEXT NOT NULL DEFAULT 'default',
    project_id          TEXT NOT NULL,
    revision_id         TEXT NOT NULL,
    file_id             TEXT NOT NULL,
    path                TEXT NOT NULL,
    sha256              TEXT NOT NULL,
    size                INTEGER NOT NULL DEFAULT 0,
    content_type        TEXT NOT NULL DEFAULT 'application/octet-stream',
    file_revision_no    INTEGER NOT NULL DEFAULT 1,
    storage_rel         TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_project_revision_item_path
    ON project_revision_item (revision_id, path);
CREATE UNIQUE INDEX IF NOT EXISTS uq_project_revision_item_file
    ON project_revision_item (revision_id, file_id);
CREATE INDEX IF NOT EXISTS idx_project_revision_item_storage
    ON project_revision_item (storage_rel);
CREATE INDEX IF NOT EXISTS idx_project_revision_item_path
    ON project_revision_item (revision_id, path);

-- 8) artifact_apply_log（Apply Journal）
CREATE TABLE IF NOT EXISTS artifact_apply_log (
    id                  TEXT PRIMARY KEY,
    tenant_id           TEXT NOT NULL DEFAULT 'default',
    project_id          TEXT NOT NULL,
    change_set_id       TEXT,
    scope               TEXT NOT NULL,
    apply_status        TEXT NOT NULL DEFAULT 'prepared',
    cleanup_status      TEXT NOT NULL DEFAULT 'pending',
    recovery_state      TEXT NOT NULL DEFAULT 'none',
    plan                TEXT NOT NULL DEFAULT '{}',
    progress            TEXT NOT NULL DEFAULT '{}',
    lock_token          TEXT,
    fence_token         INTEGER,
    result              TEXT NOT NULL DEFAULT '{}',
    error               TEXT NOT NULL DEFAULT '',
    cleanup_error       TEXT NOT NULL DEFAULT '',
    cleanup_attempts    INTEGER NOT NULL DEFAULT 0,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    finished_at         TEXT,
    cleaned_at          TEXT
);

CREATE INDEX IF NOT EXISTS idx_artifact_apply_log_status
    ON artifact_apply_log (tenant_id, project_id, apply_status);
CREATE INDEX IF NOT EXISTS idx_artifact_apply_log_apply_status
    ON artifact_apply_log (apply_status);
CREATE INDEX IF NOT EXISTS idx_artifact_apply_log_cleanup
    ON artifact_apply_log (cleanup_status);
CREATE INDEX IF NOT EXISTS idx_artifact_apply_log_recovery
    ON artifact_apply_log (tenant_id, project_id, recovery_state);

-- 9) project_lock（项目锁门户 + fencing 计数）
CREATE TABLE IF NOT EXISTS project_lock (
    tenant_id           TEXT NOT NULL DEFAULT 'default',
    project_id          TEXT NOT NULL,
    fence_token         BIGINT NOT NULL DEFAULT 0,
    updated_at          TEXT NOT NULL,
    PRIMARY KEY (tenant_id, project_id)
);

-- 10) project_lock_lease
CREATE TABLE IF NOT EXISTS project_lock_lease (
    id                  TEXT PRIMARY KEY,
    tenant_id           TEXT NOT NULL DEFAULT 'default',
    project_id          TEXT NOT NULL,
    mode                TEXT NOT NULL,
    token               TEXT NOT NULL,
    fence_token         BIGINT,
    owner               TEXT NOT NULL DEFAULT '',
    expires_at          TEXT NOT NULL,
    last_heartbeat_at   TEXT NOT NULL,
    created_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_project_lock_lease_active
    ON project_lock_lease (tenant_id, project_id, mode, expires_at);
CREATE INDEX IF NOT EXISTS idx_project_lock_lease_token
    ON project_lock_lease (token);

-- 11) api_idempotency
CREATE TABLE IF NOT EXISTS api_idempotency (
    id                      TEXT PRIMARY KEY,
    tenant_id               TEXT NOT NULL DEFAULT 'default',
    project_id              TEXT NOT NULL,
    idempotency_key         TEXT NOT NULL,
    operation               TEXT NOT NULL,
    change_set_id           TEXT,
    scope_digest            TEXT NOT NULL DEFAULT '',
    request_fingerprint     TEXT NOT NULL,
    status                  TEXT NOT NULL DEFAULT 'processing',
    response_status         INTEGER,
    response_json           TEXT,
    apply_id                TEXT,
    review_id               TEXT,
    created_at              TEXT NOT NULL,
    expires_at              TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_api_idempotency_key
    ON api_idempotency (tenant_id, project_id, idempotency_key);
CREATE INDEX IF NOT EXISTS idx_api_idempotency_expires
    ON api_idempotency (expires_at);

INSERT INTO schema_migrations (version) VALUES ('066')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
