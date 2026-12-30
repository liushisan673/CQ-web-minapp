-- 081_user_feedback_minor_mode.sql — W5/B6 收尾：用户反馈与未成年人模式配置结构（SQLite）

BEGIN;

CREATE TABLE IF NOT EXISTS ops_feedback (
    feedback_id        TEXT NOT NULL PRIMARY KEY,
    tenant_id          TEXT NOT NULL DEFAULT 'default',
    user_id            TEXT NOT NULL,
    client_type        TEXT NOT NULL DEFAULT 'web',
    category           TEXT NOT NULL DEFAULT 'other',
    content            TEXT NOT NULL,
    contact_masked     TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL DEFAULT 'pending',
    version            INTEGER NOT NULL DEFAULT 1,
    assignee_id        TEXT NOT NULL DEFAULT '',
    handling_note      TEXT NOT NULL DEFAULT '',
    compensation_tx_id TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    handled_at         TEXT
);
CREATE INDEX IF NOT EXISTS idx_ops_feedback_list ON ops_feedback (tenant_id, status, created_at);
CREATE INDEX IF NOT EXISTS idx_ops_feedback_user ON ops_feedback (user_id, created_at);

CREATE TABLE IF NOT EXISTS minor_mode_policy (
    policy_id      TEXT NOT NULL PRIMARY KEY,
    tenant_id      TEXT NOT NULL DEFAULT 'default',
    status         TEXT NOT NULL DEFAULT 'draft',
    rules_json     TEXT NOT NULL DEFAULT '{}',
    change_summary TEXT NOT NULL DEFAULT '',
    version        INTEGER NOT NULL DEFAULT 0,
    p01_confirmed  INTEGER NOT NULL DEFAULT 0,
    created_by     TEXT NOT NULL DEFAULT '',
    updated_by     TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS minor_mode_policy_version (
    version_id     TEXT NOT NULL PRIMARY KEY,
    policy_id      TEXT NOT NULL,
    version        INTEGER NOT NULL,
    rules_json     TEXT NOT NULL DEFAULT '{}',
    change_summary TEXT NOT NULL DEFAULT '',
    published_by   TEXT NOT NULL DEFAULT '',
    published_at   TEXT NOT NULL,
    CONSTRAINT uq_minor_mode_policy_version UNIQUE (policy_id, version)
);
CREATE INDEX IF NOT EXISTS idx_minor_mode_policy_ver ON minor_mode_policy_version (policy_id, version DESC);

INSERT OR IGNORE INTO minor_mode_policy
    (policy_id, tenant_id, status, rules_json, change_summary, version, p01_confirmed,
     created_by, updated_by, created_at, updated_at)
VALUES
    ('default', 'default', 'draft', '{}', 'P-01 未确认，仅结构占位', 0, 0,
     'system', 'system', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('081');

COMMIT;
