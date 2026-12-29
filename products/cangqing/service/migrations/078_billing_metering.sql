-- =====================================================================
-- 078_billing_metering.sql — W4/B5-2 计量接入（PostgreSQL）
-- =====================================================================

BEGIN;

-- 幂等键：同一请求重放不重复创建 Root Context / 预扣
ALTER TABLE billing_context ADD COLUMN IF NOT EXISTS idempotency_key TEXT NOT NULL DEFAULT '';
CREATE UNIQUE INDEX IF NOT EXISTS uq_billing_context_idem
    ON billing_context (idempotency_key) WHERE idempotency_key <> '';

CREATE TABLE IF NOT EXISTS billing_execution (
    execution_id       TEXT PRIMARY KEY,
    user_id            TEXT NOT NULL,
    root_context_id    TEXT NOT NULL,
    parent_execution_id TEXT NOT NULL DEFAULT '',
    kind               TEXT NOT NULL DEFAULT 'ROOT', -- ROOT | CHILD | SYSTEM
    run_id             TEXT NOT NULL DEFAULT '',
    team_run_id        TEXT NOT NULL DEFAULT '',
    session_id         TEXT NOT NULL DEFAULT '',
    employee_id        TEXT NOT NULL DEFAULT '',
    created_at         TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_billing_execution_root ON billing_execution (root_context_id, created_at);

CREATE TABLE IF NOT EXISTS usage_event (
    usage_event_id        TEXT PRIMARY KEY,
    user_id               TEXT NOT NULL,
    account_id            TEXT NOT NULL DEFAULT '',
    wallet_id             TEXT NOT NULL DEFAULT '',
    root_context_id       TEXT NOT NULL,
    execution_id          TEXT NOT NULL DEFAULT '',
    run_id                TEXT NOT NULL DEFAULT '',
    event_type            TEXT NOT NULL DEFAULT 'MODEL', -- MODEL | TOOL | RESOURCE
    logical_call_id       TEXT NOT NULL DEFAULT '',
    attempt_id            TEXT NOT NULL DEFAULT '',
    provider_request_id   TEXT NOT NULL DEFAULT '',
    chargeable_key        TEXT NOT NULL,
    model                 TEXT NOT NULL DEFAULT '',
    input_tokens          BIGINT NOT NULL DEFAULT 0,
    output_tokens         BIGINT NOT NULL DEFAULT 0,
    cache_read_tokens     BIGINT NOT NULL DEFAULT 0,
    cache_write_tokens    BIGINT NOT NULL DEFAULT 0,
    reasoning_tokens      BIGINT NOT NULL DEFAULT 0,
    total_tokens          BIGINT NOT NULL DEFAULT 0,
    usage_source          TEXT NOT NULL DEFAULT 'provider', -- provider | estimated | tool
    usage_invalid         BOOLEAN NOT NULL DEFAULT FALSE,
    chargeable            BOOLEAN NOT NULL DEFAULT FALSE,
    pricing_version_id    TEXT NOT NULL DEFAULT '',
    pricing_snapshot_json TEXT NOT NULL DEFAULT '{}',
    amount_micro          BIGINT NOT NULL DEFAULT 0,
    billing_mode          TEXT NOT NULL DEFAULT 'off',
    duration_ms           INTEGER NOT NULL DEFAULT 0,
    error_kind            TEXT NOT NULL DEFAULT '',
    created_at            TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_usage_event_chargeable_key UNIQUE (chargeable_key)
);
CREATE INDEX IF NOT EXISTS idx_usage_event_context ON usage_event (root_context_id, chargeable, created_at);
CREATE INDEX IF NOT EXISTS idx_usage_event_user ON usage_event (user_id, created_at);

CREATE TABLE IF NOT EXISTS billing_detail (
    detail_id            TEXT PRIMARY KEY,
    settlement_id        TEXT NOT NULL DEFAULT '',
    usage_event_id       TEXT NOT NULL,
    amount_micro         BIGINT NOT NULL DEFAULT 0,
    settled_micro        BIGINT NOT NULL DEFAULT 0,
    unpaid_micro         BIGINT NOT NULL DEFAULT 0,
    pricing_snapshot_json TEXT NOT NULL DEFAULT '{}',
    created_at           TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_billing_detail_usage UNIQUE (usage_event_id)
);

CREATE TABLE IF NOT EXISTS provider_cost_record (
    cost_id        TEXT PRIMARY KEY,
    usage_event_id TEXT NOT NULL DEFAULT '',
    provider       TEXT NOT NULL DEFAULT '',
    cost_micro     BIGINT NOT NULL DEFAULT 0,
    currency       TEXT NOT NULL DEFAULT 'CNY',
    created_at     TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_provider_cost_usage ON provider_cost_record (usage_event_id);

-- 计量事件与明细同样 append-only（D16：不改历史事件）
DROP TRIGGER IF EXISTS trg_usage_event_append_only ON usage_event;
CREATE TRIGGER trg_usage_event_append_only
BEFORE UPDATE OR DELETE ON usage_event
FOR EACH ROW EXECUTE FUNCTION billing_append_only();

DROP TRIGGER IF EXISTS trg_billing_detail_append_only ON billing_detail;
CREATE TRIGGER trg_billing_detail_append_only
BEFORE UPDATE OR DELETE ON billing_detail
FOR EACH ROW EXECUTE FUNCTION billing_append_only();

INSERT INTO schema_migrations (version) VALUES ('078')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
