-- =====================================================================
-- 081_user_feedback_minor_mode.sql — W5/B6 收尾：用户反馈与未成年人模式配置结构（PostgreSQL）
-- 反馈状态流转/乐观锁/补偿关联；未成年人模式 P-01 未确认前仅结构/版本化占位
-- =====================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS ops_feedback (
    feedback_id        TEXT PRIMARY KEY,
    tenant_id          TEXT NOT NULL DEFAULT 'default',
    user_id            TEXT NOT NULL,
    client_type        TEXT NOT NULL DEFAULT 'web',
    category           TEXT NOT NULL DEFAULT 'other', -- other | bug | suggestion | complaint | ...
    content            TEXT NOT NULL,
    contact_masked     TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL DEFAULT 'pending', -- pending | in_progress | resolved | rejected
    version            INTEGER NOT NULL DEFAULT 1,     -- 乐观锁，流转时校验
    assignee_id        TEXT NOT NULL DEFAULT '',
    handling_note      TEXT NOT NULL DEFAULT '',
    compensation_tx_id TEXT NOT NULL DEFAULT '',       -- 补偿联动回写 B5-1 流水/批次 ID
    created_at         TIMESTAMPTZ NOT NULL,
    updated_at         TIMESTAMPTZ NOT NULL,
    handled_at         TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_ops_feedback_list ON ops_feedback (tenant_id, status, created_at);
CREATE INDEX IF NOT EXISTS idx_ops_feedback_user ON ops_feedback (user_id, created_at);

-- 未成年人模式受限功能配置结构：P-01 未确认前 rules_json 为空结构、不生效、不绕过限制
CREATE TABLE IF NOT EXISTS minor_mode_policy (
    policy_id      TEXT PRIMARY KEY,
    tenant_id      TEXT NOT NULL DEFAULT 'default',
    status         TEXT NOT NULL DEFAULT 'draft', -- draft | published
    rules_json     TEXT NOT NULL DEFAULT '{}',    -- 受限功能模块/范围/时长/付费限制，待 P-01 定稿
    change_summary TEXT NOT NULL DEFAULT '',
    version        INTEGER NOT NULL DEFAULT 0,
    p01_confirmed  BOOLEAN NOT NULL DEFAULT FALSE,
    created_by     TEXT NOT NULL DEFAULT '',
    updated_by     TEXT NOT NULL DEFAULT '',
    created_at     TIMESTAMPTZ NOT NULL,
    updated_at     TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS minor_mode_policy_version (
    version_id     TEXT PRIMARY KEY,
    policy_id      TEXT NOT NULL,
    version        INTEGER NOT NULL,
    rules_json     TEXT NOT NULL DEFAULT '{}',
    change_summary TEXT NOT NULL DEFAULT '',
    published_by   TEXT NOT NULL DEFAULT '',
    published_at   TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_minor_mode_policy_version UNIQUE (policy_id, version)
);
CREATE INDEX IF NOT EXISTS idx_minor_mode_policy_ver ON minor_mode_policy_version (policy_id, version DESC);

-- 初始占位策略行（P-01 未确认：p01_confirmed=false、rules_json 空、status draft）
INSERT INTO minor_mode_policy
    (policy_id, tenant_id, status, rules_json, change_summary, version, p01_confirmed,
     created_by, updated_by, created_at, updated_at)
VALUES
    ('default', 'default', 'draft', '{}', 'P-01 未确认，仅结构占位', 0, FALSE,
     'system', 'system', NOW(), NOW())
ON CONFLICT (policy_id) DO NOTHING;

INSERT INTO schema_migrations (version) VALUES ('081')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
