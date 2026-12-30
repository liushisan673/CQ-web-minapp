-- =====================================================================
-- 083_w6_capability_deepening.sql — W6 能力深化（自动路由 / 平台 MCP / 微信 AI 渠道 / 文件水印）
-- 知题 AI 三端联合开发 W6（02 号文档 B8-1/B8-2/B8-3 + O8 水印策略）。
-- 范围：
--   B8-1 agent_route_policy / agent_route_policy_revision / agent_route_decision
--        + agent_run_binding 路由归属列
--   B8-2 ops_mcp_profile / ops_mcp_profile_revision / user_mcp_grant / mcp_invocation_log
--   B8-3 wechat_channel_config / wechat_channel_binding / wechat_channel_inbound
--        + channel_outbox.channel_type/binding_id
--   O4   ops_agent_profile 运营元数据列（摘要/适用端/路由可见性元数据）
--   O8   ops_file_watermark_policy / ops_file_watermark_version /
--        ops_file_watermark_apply_log / ops_file_policy
-- 边界：凭证列只存密文；不保存明文密钥/渠道 Secret；不改 Core。
-- =====================================================================

BEGIN;

-- ===================================================== B8-1 自动路由
CREATE TABLE IF NOT EXISTS agent_route_policy (
    policy_id                TEXT PRIMARY KEY,
    tenant_id                TEXT NOT NULL DEFAULT 'default',
    name                     TEXT NOT NULL,
    priority                 INTEGER NOT NULL DEFAULT 100,
    match_json               TEXT NOT NULL DEFAULT '{}',
    target_type              TEXT NOT NULL DEFAULT 'agent',   -- agent | workflow | team
    target_ref               TEXT NOT NULL DEFAULT '',
    target_agent_version_id  TEXT NOT NULL DEFAULT '',
    enabled                  BOOLEAN NOT NULL DEFAULT FALSE,
    version                  INTEGER NOT NULL DEFAULT 1,
    route_mode               TEXT NOT NULL DEFAULT 'single_agent', -- single_agent | multi_agent
    created_by               TEXT NOT NULL DEFAULT '',
    updated_by               TEXT NOT NULL DEFAULT '',
    created_at               TIMESTAMPTZ NOT NULL,
    updated_at               TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_route_policy_match
    ON agent_route_policy (tenant_id, enabled, priority, created_at);

CREATE TABLE IF NOT EXISTS agent_route_policy_revision (
    revision_id  TEXT PRIMARY KEY,
    policy_id    TEXT NOT NULL,
    tenant_id    TEXT NOT NULL DEFAULT 'default',
    version_no   INTEGER NOT NULL,
    action       TEXT NOT NULL DEFAULT 'update',
    snapshot_json TEXT NOT NULL DEFAULT '{}',
    operator     TEXT NOT NULL DEFAULT '',
    reason       TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_route_policy_rev
    ON agent_route_policy_revision (tenant_id, policy_id, version_no DESC);

CREATE TABLE IF NOT EXISTS agent_route_decision (
    decision_id               TEXT PRIMARY KEY,
    tenant_id                 TEXT NOT NULL DEFAULT 'default',
    logical_request_id        TEXT NOT NULL DEFAULT '',
    root_billing_context_id   TEXT NOT NULL DEFAULT '',
    user_id                   TEXT NOT NULL DEFAULT '',
    session_id                TEXT NOT NULL DEFAULT '',
    run_id                    TEXT NOT NULL DEFAULT '',
    client_type               TEXT NOT NULL DEFAULT '',
    channel_type              TEXT NOT NULL DEFAULT '',
    intent_key                TEXT NOT NULL DEFAULT '',
    route_mode                TEXT NOT NULL DEFAULT 'single_agent',
    decision_source           TEXT NOT NULL DEFAULT 'fallback', -- rule|policy|classifier|fallback|clarify
    selected_employee_id      TEXT NOT NULL DEFAULT '',
    selected_agent_version_id TEXT NOT NULL DEFAULT '',
    candidates_summary_json   TEXT NOT NULL DEFAULT '[]',
    status                    TEXT NOT NULL DEFAULT 'selected', -- selected|clarify|no_match|fallback|failed
    fallback_reason           TEXT NOT NULL DEFAULT '',
    risk_flags_json           TEXT NOT NULL DEFAULT '[]',
    latency_ms                INTEGER NOT NULL DEFAULT 0,
    created_at                TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_route_decision_user
    ON agent_route_decision (tenant_id, user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_agent_route_decision_run
    ON agent_route_decision (tenant_id, run_id);
CREATE INDEX IF NOT EXISTS idx_agent_route_decision_created
    ON agent_route_decision (tenant_id, created_at DESC);

ALTER TABLE agent_run_binding ADD COLUMN IF NOT EXISTS logical_request_id TEXT NOT NULL DEFAULT '';
ALTER TABLE agent_run_binding ADD COLUMN IF NOT EXISTS root_billing_context_id TEXT NOT NULL DEFAULT '';
ALTER TABLE agent_run_binding ADD COLUMN IF NOT EXISTS route_decision_id TEXT NOT NULL DEFAULT '';
ALTER TABLE agent_run_binding ADD COLUMN IF NOT EXISTS route_mode TEXT NOT NULL DEFAULT '';

-- J-06：每次正式发布/新会话绑定生成独立 agent_version 行，不因 snapshot_hash 相同合并版本行
DROP INDEX IF EXISTS uq_agent_version_snapshot;
CREATE INDEX IF NOT EXISTS idx_agent_version_snapshot_hash
    ON agent_version (tenant_id, employee_id, snapshot_hash);

-- ===================================================== B8-2 平台 MCP
CREATE TABLE IF NOT EXISTS ops_mcp_profile (
    profile_id             TEXT PRIMARY KEY,
    tenant_id              TEXT NOT NULL DEFAULT 'default',
    connector_name         TEXT NOT NULL,
    display_name           TEXT NOT NULL,
    description            TEXT NOT NULL DEFAULT '',
    category               TEXT NOT NULL DEFAULT '',
    transport_type         TEXT NOT NULL DEFAULT 'sse',   -- 第一版仅 http | sse
    endpoint_url           TEXT NOT NULL DEFAULT '',
    auth_mode              TEXT NOT NULL DEFAULT 'none',  -- none | header | env
    allowed_domains_json   TEXT NOT NULL DEFAULT '[]',
    visible_clients_json   TEXT NOT NULL DEFAULT '[]',
    allowed_tools_json     TEXT NOT NULL DEFAULT '[]',
    tool_policy_json       TEXT NOT NULL DEFAULT '{}',
    listing_status         TEXT NOT NULL DEFAULT 'draft', -- draft|published|paused|delisted
    safety_status          TEXT NOT NULL DEFAULT 'normal', -- normal|emergency_suspended
    version                INTEGER NOT NULL DEFAULT 1,
    published_by           TEXT NOT NULL DEFAULT '',
    published_at           TIMESTAMPTZ,
    suspended_at           TIMESTAMPTZ,
    suspended_reason       TEXT NOT NULL DEFAULT '',
    created_by             TEXT NOT NULL DEFAULT '',
    updated_by             TEXT NOT NULL DEFAULT '',
    created_at             TIMESTAMPTZ NOT NULL,
    updated_at             TIMESTAMPTZ NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_ops_mcp_profile_connector
    ON ops_mcp_profile (tenant_id, connector_name);
CREATE INDEX IF NOT EXISTS idx_ops_mcp_profile_listing
    ON ops_mcp_profile (tenant_id, listing_status, safety_status);

CREATE TABLE IF NOT EXISTS ops_mcp_profile_revision (
    revision_id   TEXT PRIMARY KEY,
    profile_id    TEXT NOT NULL,
    tenant_id     TEXT NOT NULL DEFAULT 'default',
    version_no    INTEGER NOT NULL,
    action        TEXT NOT NULL DEFAULT 'update',
    snapshot_json TEXT NOT NULL DEFAULT '{}',
    operator      TEXT NOT NULL DEFAULT '',
    reason        TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ops_mcp_profile_rev
    ON ops_mcp_profile_revision (tenant_id, profile_id, version_no DESC);

CREATE TABLE IF NOT EXISTS user_mcp_grant (
    grant_id    TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL DEFAULT 'default',
    user_id     TEXT NOT NULL,
    profile_id  TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'active', -- active | revoked
    granted_at  TIMESTAMPTZ NOT NULL,
    revoked_at  TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_user_mcp_grant_active
    ON user_mcp_grant (tenant_id, user_id, profile_id) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_user_mcp_grant_user
    ON user_mcp_grant (tenant_id, user_id, status);

CREATE TABLE IF NOT EXISTS mcp_invocation_log (
    invocation_id            TEXT PRIMARY KEY,
    tenant_id                TEXT NOT NULL DEFAULT 'default',
    user_id                  TEXT NOT NULL DEFAULT '',
    source_type              TEXT NOT NULL DEFAULT 'platform', -- platform | personal
    source_id                TEXT NOT NULL DEFAULT '',
    root_billing_context_id  TEXT NOT NULL DEFAULT '',
    route_decision_id        TEXT NOT NULL DEFAULT '',
    agent_run_binding_id     TEXT NOT NULL DEFAULT '',
    session_id               TEXT NOT NULL DEFAULT '',
    run_id                   TEXT NOT NULL DEFAULT '',
    channel_type             TEXT NOT NULL DEFAULT '',
    tool_name                TEXT NOT NULL DEFAULT '',
    args_digest              TEXT NOT NULL DEFAULT '',
    decision                 TEXT NOT NULL DEFAULT 'deny', -- allow | deny | need_confirm
    status                   TEXT NOT NULL DEFAULT 'failed',
    duration_ms              INTEGER NOT NULL DEFAULT 0,
    error_code               TEXT NOT NULL DEFAULT '',
    created_at               TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mcp_invocation_user
    ON mcp_invocation_log (tenant_id, user_id, created_at DESC);

-- ===================================================== B8-3 微信 AI 渠道
CREATE TABLE IF NOT EXISTS wechat_channel_config (
    channel_id            TEXT PRIMARY KEY,
    tenant_id             TEXT NOT NULL DEFAULT 'default',
    channel_type          TEXT NOT NULL DEFAULT 'wechat_official_account',
    name                  TEXT NOT NULL,
    provider_id           TEXT NOT NULL DEFAULT '',
    app_id                TEXT NOT NULL DEFAULT '',
    app_secret_cipher     TEXT,
    token_cipher          TEXT,
    aes_key_cipher        TEXT,
    callback_url          TEXT NOT NULL DEFAULT '',
    status                TEXT NOT NULL DEFAULT 'draft', -- draft | enabled | disabled
    version               INTEGER NOT NULL DEFAULT 1,
    created_by            TEXT NOT NULL DEFAULT '',
    updated_by            TEXT NOT NULL DEFAULT '',
    created_at            TIMESTAMPTZ NOT NULL,
    updated_at            TIMESTAMPTZ NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_wechat_channel_app
    ON wechat_channel_config (tenant_id, app_id);
CREATE INDEX IF NOT EXISTS idx_wechat_channel_status
    ON wechat_channel_config (tenant_id, status, updated_at DESC);

CREATE TABLE IF NOT EXISTS wechat_channel_binding (
    binding_id      TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL DEFAULT 'default',
    user_id         TEXT NOT NULL,
    channel_id      TEXT NOT NULL,
    open_id         TEXT NOT NULL DEFAULT '',
    union_id        TEXT NOT NULL DEFAULT '',
    wechat_nickname TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'active', -- active | unbound | revoked
    bound_at        TIMESTAMPTZ NOT NULL,
    unbound_at      TIMESTAMPTZ,
    last_inbound_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_wechat_binding_active_open
    ON wechat_channel_binding (tenant_id, channel_id, open_id) WHERE status = 'active';
CREATE UNIQUE INDEX IF NOT EXISTS uq_wechat_binding_active_user
    ON wechat_channel_binding (tenant_id, user_id, channel_id) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_wechat_binding_user
    ON wechat_channel_binding (tenant_id, user_id, channel_id, status);

CREATE TABLE IF NOT EXISTS wechat_channel_inbound (
    inbound_id       TEXT PRIMARY KEY,
    tenant_id        TEXT NOT NULL DEFAULT 'default',
    channel_id       TEXT NOT NULL,
    open_id          TEXT NOT NULL DEFAULT '',
    external_msg_id  TEXT NOT NULL DEFAULT '',
    msg_type         TEXT NOT NULL DEFAULT 'text',
    content_digest   TEXT NOT NULL DEFAULT '',
    content_cipher   TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'received', -- received|processed|duplicate|ignored|failed
    binding_id       TEXT NOT NULL DEFAULT '',
    user_id          TEXT NOT NULL DEFAULT '',
    session_id       TEXT NOT NULL DEFAULT '',
    run_id           TEXT NOT NULL DEFAULT '',
    error_code       TEXT NOT NULL DEFAULT '',
    received_at      TIMESTAMPTZ NOT NULL,
    processed_at     TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_wechat_inbound_msg
    ON wechat_channel_inbound (tenant_id, channel_id, external_msg_id);
CREATE INDEX IF NOT EXISTS idx_wechat_inbound_open
    ON wechat_channel_inbound (tenant_id, channel_id, open_id, received_at DESC);

ALTER TABLE channel_outbox ADD COLUMN IF NOT EXISTS channel_type TEXT NOT NULL DEFAULT '';
ALTER TABLE channel_outbox ADD COLUMN IF NOT EXISTS binding_id TEXT NOT NULL DEFAULT '';

-- ===================================================== O4 运营元数据列
ALTER TABLE ops_agent_profile ADD COLUMN IF NOT EXISTS summary TEXT NOT NULL DEFAULT '';
ALTER TABLE ops_agent_profile ADD COLUMN IF NOT EXISTS visible_clients_json TEXT NOT NULL DEFAULT '["web","miniapp","wechat_channel"]';
ALTER TABLE ops_agent_profile ADD COLUMN IF NOT EXISTS route_visibility_meta_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE ops_agent_profile ADD COLUMN IF NOT EXISTS updated_by TEXT NOT NULL DEFAULT '';

-- ===================================================== O8 文件水印与文件策略
CREATE TABLE IF NOT EXISTS ops_file_watermark_policy (
    policy_id           TEXT PRIMARY KEY,
    tenant_id           TEXT NOT NULL DEFAULT 'default',
    name                TEXT NOT NULL,
    scope_type          TEXT NOT NULL DEFAULT 'global', -- global|scenario|client|file_type
    scope_value_json    TEXT NOT NULL DEFAULT '{}',
    client_types_json   TEXT NOT NULL DEFAULT '[]',
    file_types_json     TEXT NOT NULL DEFAULT '[]',
    priority            INTEGER NOT NULL DEFAULT 100,
    status              TEXT NOT NULL DEFAULT 'draft',  -- draft|active|disabled|archived
    active_version_id   TEXT NOT NULL DEFAULT '',
    created_by          TEXT NOT NULL DEFAULT '',
    updated_by          TEXT NOT NULL DEFAULT '',
    created_at          TIMESTAMPTZ NOT NULL,
    updated_at          TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ops_file_wm_policy
    ON ops_file_watermark_policy (tenant_id, status, priority, updated_at DESC);

CREATE TABLE IF NOT EXISTS ops_file_watermark_version (
    version_id       TEXT PRIMARY KEY,
    policy_id        TEXT NOT NULL,
    tenant_id        TEXT NOT NULL DEFAULT 'default',
    version_no       INTEGER NOT NULL,
    content_template TEXT NOT NULL DEFAULT '',
    style_json       TEXT NOT NULL DEFAULT '{}',
    status           TEXT NOT NULL DEFAULT 'draft', -- draft|published|archived
    effective_at     TIMESTAMPTZ,
    published_by     TEXT NOT NULL DEFAULT '',
    published_at     TIMESTAMPTZ,
    note             TEXT NOT NULL DEFAULT '',
    created_by       TEXT NOT NULL DEFAULT '',
    created_at       TIMESTAMPTZ NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_ops_file_wm_version
    ON ops_file_watermark_version (tenant_id, policy_id, version_no);
CREATE INDEX IF NOT EXISTS idx_ops_file_wm_version_policy
    ON ops_file_watermark_version (tenant_id, policy_id, version_no DESC);

CREATE TABLE IF NOT EXISTS ops_file_watermark_apply_log (
    id            TEXT PRIMARY KEY,
    tenant_id     TEXT NOT NULL DEFAULT 'default',
    policy_id     TEXT NOT NULL DEFAULT '',
    version_id    TEXT NOT NULL DEFAULT '',
    user_id_hash  TEXT NOT NULL DEFAULT '',
    file_type     TEXT NOT NULL DEFAULT '',
    client_type   TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ops_file_wm_apply
    ON ops_file_watermark_apply_log (tenant_id, created_at DESC);

CREATE TABLE IF NOT EXISTS ops_file_policy (
    policy_key   TEXT NOT NULL,
    tenant_id    TEXT NOT NULL DEFAULT 'default',
    value_json   TEXT NOT NULL DEFAULT 'null',
    version      INTEGER NOT NULL DEFAULT 1,
    status       TEXT NOT NULL DEFAULT 'active',
    updated_by   TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, policy_key)
);

INSERT INTO schema_migrations (version) VALUES ('083')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
