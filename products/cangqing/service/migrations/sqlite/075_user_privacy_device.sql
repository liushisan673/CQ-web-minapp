-- 075_user_privacy_device.sql — B9-1 隐私协议、接受记录、设备与活跃事件（SQLite）

BEGIN;

CREATE TABLE IF NOT EXISTS privacy_document (
    doc_id TEXT NOT NULL PRIMARY KEY,
    doc_type TEXT NOT NULL,
    version TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    content_format TEXT NOT NULL DEFAULT 'markdown',
    effective_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    change_summary TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    published_by TEXT NOT NULL DEFAULT '',
    published_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_privacy_document_type_version
    ON privacy_document (doc_type, version);
CREATE INDEX IF NOT EXISTS idx_privacy_document_current
    ON privacy_document (doc_type, status, effective_at);

CREATE TABLE IF NOT EXISTS privacy_consent_record (
    consent_id TEXT NOT NULL PRIMARY KEY,
    user_id TEXT NOT NULL,
    doc_type TEXT NOT NULL,
    doc_version TEXT NOT NULL,
    client_type TEXT NOT NULL DEFAULT 'web',
    accepted_at TEXT NOT NULL,
    ip_masked TEXT NOT NULL DEFAULT '',
    user_agent_summary TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL DEFAULT 'accept',
    created_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_privacy_consent_user_doc
    ON privacy_consent_record (user_id, doc_type, doc_version);
CREATE INDEX IF NOT EXISTS idx_privacy_consent_user
    ON privacy_consent_record (user_id, accepted_at);

CREATE TABLE IF NOT EXISTS user_device (
    device_id TEXT NOT NULL PRIMARY KEY,
    user_id TEXT NOT NULL,
    device_key_hash TEXT NOT NULL,
    client_type TEXT NOT NULL DEFAULT 'web',
    device_type TEXT NOT NULL DEFAULT '',
    device_model TEXT NOT NULL DEFAULT '',
    os_name TEXT NOT NULL DEFAULT '',
    os_version TEXT NOT NULL DEFAULT '',
    browser_name TEXT NOT NULL DEFAULT '',
    browser_version TEXT NOT NULL DEFAULT '',
    app_version TEXT NOT NULL DEFAULT '',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_ip_masked TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    consent_version TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_user_device_key
    ON user_device (user_id, client_type, device_key_hash);
CREATE INDEX IF NOT EXISTS idx_user_device_user_status
    ON user_device (user_id, status, last_seen_at);

CREATE TABLE IF NOT EXISTS user_activity_event (
    event_id TEXT NOT NULL PRIMARY KEY,
    user_id TEXT NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    run_id TEXT NOT NULL DEFAULT '',
    device_id TEXT NOT NULL DEFAULT '',
    client_type TEXT NOT NULL DEFAULT 'web',
    event_type TEXT NOT NULL,
    active_seconds INTEGER NOT NULL DEFAULT 0,
    occurred_at TEXT NOT NULL,
    idempotency_key TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_user_activity_event_user_time
    ON user_activity_event (user_id, occurred_at);
CREATE INDEX IF NOT EXISTS idx_user_activity_event_client_time
    ON user_activity_event (client_type, occurred_at);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('075');

COMMIT;
