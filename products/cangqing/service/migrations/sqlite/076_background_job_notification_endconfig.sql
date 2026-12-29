-- 076_background_job_notification_endconfig.sql — W3/B7-2 任务治理 + B4 通知公告 + B3-2 端配置/智能体治理（SQLite）

BEGIN;

-- ------------------------------------------------------ B7-2 后台任务治理
CREATE TABLE IF NOT EXISTS background_job (
    job_id             TEXT NOT NULL PRIMARY KEY,
    tenant_id          TEXT NOT NULL DEFAULT 'default',
    job_type           TEXT NOT NULL,
    biz_key            TEXT NOT NULL,
    status             TEXT NOT NULL DEFAULT 'pending',
    payload_json       TEXT NOT NULL DEFAULT '{}',
    run_at             TEXT,
    lease_owner        TEXT NOT NULL DEFAULT '',
    lease_expires_at   TEXT,
    attempts           INTEGER NOT NULL DEFAULT 0,
    max_attempts       INTEGER NOT NULL DEFAULT 5,
    last_error         TEXT NOT NULL DEFAULT '',
    dead_letter_at     TEXT,
    dead_letter_reason TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_background_job_biz
    ON background_job (tenant_id, job_type, biz_key);
CREATE INDEX IF NOT EXISTS idx_background_job_due
    ON background_job (tenant_id, status, run_at);
CREATE INDEX IF NOT EXISTS idx_background_job_lease
    ON background_job (tenant_id, status, lease_expires_at);

CREATE TABLE IF NOT EXISTS background_job_event (
    event_id    TEXT NOT NULL PRIMARY KEY,
    job_id      TEXT NOT NULL,
    tenant_id   TEXT NOT NULL DEFAULT 'default',
    from_status TEXT NOT NULL DEFAULT '',
    to_status   TEXT NOT NULL,
    attempts    INTEGER NOT NULL DEFAULT 0,
    worker      TEXT NOT NULL DEFAULT '',
    detail      TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_background_job_event_job
    ON background_job_event (job_id, created_at);

-- ------------------------------------------------------ B3-2 端配置版本化
CREATE TABLE IF NOT EXISTS ops_end_config (
    client            TEXT NOT NULL PRIMARY KEY,
    draft_json        TEXT NOT NULL DEFAULT '{}',
    draft_version     INTEGER NOT NULL DEFAULT 0,
    active_version_id TEXT NOT NULL DEFAULT '',
    updated_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ops_end_config_version (
    version_id     TEXT NOT NULL PRIMARY KEY,
    client         TEXT NOT NULL,
    version_no     INTEGER NOT NULL,
    snapshot_json  TEXT NOT NULL DEFAULT '{}',
    change_summary TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'archived',
    created_by     TEXT NOT NULL DEFAULT '',
    published_at   TEXT NOT NULL,
    created_at     TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_ops_end_config_version
    ON ops_end_config_version (client, version_no);
CREATE INDEX IF NOT EXISTS idx_ops_end_config_active
    ON ops_end_config_version (client, status, published_at);

-- ------------------------------------------------------ B3-2 内部智能体治理 T-10
CREATE TABLE IF NOT EXISTS ops_agent_profile (
    employee_id       TEXT NOT NULL PRIMARY KEY,
    tenant_id         TEXT NOT NULL DEFAULT 'default',
    listing_status    TEXT NOT NULL DEFAULT 'draft',
    safety_status     TEXT NOT NULL DEFAULT 'normal',
    active_version_id TEXT NOT NULL DEFAULT '',
    published_at      TEXT,
    suspended_at      TEXT,
    suspended_reason  TEXT NOT NULL DEFAULT '',
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ops_agent_profile_listing
    ON ops_agent_profile (tenant_id, listing_status, safety_status);

-- ------------------------------------------------------ B4 公告（T-01）
CREATE TABLE IF NOT EXISTS ops_announcement (
    announcement_id             TEXT NOT NULL PRIMARY KEY,
    title                       TEXT NOT NULL,
    body                        TEXT NOT NULL DEFAULT '',
    content_format              TEXT NOT NULL DEFAULT 'markdown',
    level                       TEXT NOT NULL DEFAULT 'info',
    clients_json                TEXT NOT NULL DEFAULT '["web","miniapp"]',
    target_scope                TEXT NOT NULL DEFAULT 'all',
    target_grades_json          TEXT NOT NULL DEFAULT '[]',
    popup_enabled               INTEGER NOT NULL DEFAULT 0,
    pinned                      INTEGER NOT NULL DEFAULT 0,
    start_at                    TEXT,
    end_at                      TEXT,
    status                      TEXT NOT NULL DEFAULT 'draft',
    published_at                TEXT,
    archived_at                 TEXT,
    copied_from_announcement_id TEXT NOT NULL DEFAULT '',
    created_by                  TEXT NOT NULL DEFAULT '',
    created_at                  TEXT NOT NULL,
    updated_at                  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ops_announcement_visible
    ON ops_announcement (status, start_at, end_at, published_at);

-- ------------------------------------------------------ B4 通知批次/投递/通知主体（T-02/T-03）
CREATE TABLE IF NOT EXISTS notification_batch (
    batch_id           TEXT NOT NULL PRIMARY KEY,
    title              TEXT NOT NULL,
    body               TEXT NOT NULL DEFAULT '',
    content_format     TEXT NOT NULL DEFAULT 'plain',
    level              TEXT NOT NULL DEFAULT 'info',
    type               TEXT NOT NULL DEFAULT 'system',
    target_scope       TEXT NOT NULL DEFAULT 'all',
    target_filter_json TEXT NOT NULL DEFAULT '{}',
    dedupe_key         TEXT NOT NULL DEFAULT '',
    idempotency_key    TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL DEFAULT 'draft',
    target_count       INTEGER NOT NULL DEFAULT 0,
    resolved_count     INTEGER NOT NULL DEFAULT 0,
    delivered_count    INTEGER NOT NULL DEFAULT 0,
    failed_count       INTEGER NOT NULL DEFAULT 0,
    target_resolved_at TEXT,
    created_by         TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_notification_batch_dedupe
    ON notification_batch (dedupe_key) WHERE dedupe_key <> '';
CREATE UNIQUE INDEX IF NOT EXISTS uq_notification_batch_idem
    ON notification_batch (idempotency_key) WHERE idempotency_key <> '';

CREATE TABLE IF NOT EXISTS notification (
    notification_id TEXT NOT NULL PRIMARY KEY,
    user_id         TEXT NOT NULL,
    batch_id        TEXT NOT NULL DEFAULT '',
    type            TEXT NOT NULL DEFAULT 'system',
    title           TEXT NOT NULL,
    body            TEXT NOT NULL DEFAULT '',
    content_format  TEXT NOT NULL DEFAULT 'plain',
    level           TEXT NOT NULL DEFAULT 'info',
    link            TEXT NOT NULL DEFAULT '',
    related_ref     TEXT NOT NULL DEFAULT '',
    mandatory       INTEGER NOT NULL DEFAULT 0,
    dedupe_key      TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'active',
    expires_at      TEXT,
    archived_at     TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_notification_user_dedupe
    ON notification (user_id, dedupe_key) WHERE dedupe_key <> '';
CREATE INDEX IF NOT EXISTS idx_notification_user_status
    ON notification (user_id, status, created_at);

CREATE TABLE IF NOT EXISTS notification_delivery (
    delivery_id     TEXT NOT NULL PRIMARY KEY,
    batch_id        TEXT NOT NULL,
    notification_id TEXT NOT NULL DEFAULT '',
    user_id         TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending',
    attempts        INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_notification_delivery_target
    ON notification_delivery (batch_id, user_id);
CREATE INDEX IF NOT EXISTS idx_notification_delivery_status
    ON notification_delivery (batch_id, status);

CREATE TABLE IF NOT EXISTS notification_read_state (
    read_id     TEXT NOT NULL PRIMARY KEY,
    user_id     TEXT NOT NULL,
    item_type   TEXT NOT NULL,
    item_id     TEXT NOT NULL,
    client_type TEXT NOT NULL DEFAULT 'web',
    read_at     TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_notification_read_state
    ON notification_read_state (user_id, item_type, item_id);
CREATE INDEX IF NOT EXISTS idx_notification_read_state_user
    ON notification_read_state (user_id, item_type, read_at);

CREATE TABLE IF NOT EXISTS notification_preference (
    preference_id TEXT NOT NULL PRIMARY KEY,
    user_id       TEXT NOT NULL,
    type          TEXT NOT NULL,
    enabled       INTEGER NOT NULL DEFAULT 1,
    updated_at    TEXT NOT NULL,
    CONSTRAINT uq_notification_preference_user_type UNIQUE (user_id, type)
);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('076');

COMMIT;
