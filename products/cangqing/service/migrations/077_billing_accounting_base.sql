-- =====================================================================
-- 077_billing_accounting_base.sql — W4/B5-1 个人账户账务底座（PostgreSQL）
-- 一人一账户一钱包；流水 append-only；预授权为 available -> frozen 的冻结占用。
-- =====================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS billing_account (
    account_id  TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL DEFAULT 'default',
    user_id     TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'active', -- active | frozen | closed
    created_at  TIMESTAMPTZ NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_billing_account_user UNIQUE (user_id)
);
CREATE INDEX IF NOT EXISTS idx_billing_account_status ON billing_account (tenant_id, status);

CREATE TABLE IF NOT EXISTS credit_wallet (
    wallet_id                  TEXT PRIMARY KEY,
    account_id                 TEXT NOT NULL,
    user_id                    TEXT NOT NULL,
    available_micro            BIGINT NOT NULL DEFAULT 0,
    frozen_micro               BIGINT NOT NULL DEFAULT 0,
    lifetime_topup_micro       BIGINT NOT NULL DEFAULT 0,
    lifetime_consumed_micro    BIGINT NOT NULL DEFAULT 0,
    lifetime_refund_micro      BIGINT NOT NULL DEFAULT 0,
    lifetime_compensation_micro BIGINT NOT NULL DEFAULT 0,
    status                     TEXT NOT NULL DEFAULT 'active', -- active | frozen
    updated_at                 TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_credit_wallet_account UNIQUE (account_id),
    CONSTRAINT uq_credit_wallet_user UNIQUE (user_id),
    CONSTRAINT ck_credit_wallet_available CHECK (available_micro >= 0),
    CONSTRAINT ck_credit_wallet_frozen CHECK (frozen_micro >= 0)
);
CREATE INDEX IF NOT EXISTS idx_credit_wallet_user ON credit_wallet (user_id);

CREATE TABLE IF NOT EXISTS credit_lot (
    lot_id         TEXT PRIMARY KEY,
    wallet_id      TEXT NOT NULL,
    account_id     TEXT NOT NULL,
    user_id        TEXT NOT NULL,
    source         TEXT NOT NULL, -- REGISTER | CHECKIN | PACKAGE | ADJUST_GRANT | ADJUST_COMPENSATION | ...
    source_ref     TEXT NOT NULL DEFAULT '',
    granted_micro  BIGINT NOT NULL DEFAULT 0,
    remaining_micro BIGINT NOT NULL DEFAULT 0,
    frozen_micro   BIGINT NOT NULL DEFAULT 0,
    consumed_micro BIGINT NOT NULL DEFAULT 0,
    expired_micro  BIGINT NOT NULL DEFAULT 0,
    expires_at     TIMESTAMPTZ,
    expired_at     TIMESTAMPTZ,
    status         TEXT NOT NULL DEFAULT 'active', -- active | expired | depleted
    created_at     TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_credit_lot_source UNIQUE (wallet_id, source, source_ref),
    CONSTRAINT ck_credit_lot_remaining CHECK (remaining_micro >= 0),
    CONSTRAINT ck_credit_lot_frozen CHECK (frozen_micro >= 0)
);
CREATE INDEX IF NOT EXISTS idx_credit_lot_wallet ON credit_lot (wallet_id, status, expires_at);

CREATE TABLE IF NOT EXISTS credit_transaction (
    tx_id                TEXT PRIMARY KEY,
    wallet_id            TEXT NOT NULL,
    account_id           TEXT NOT NULL,
    user_id              TEXT NOT NULL,
    lot_id               TEXT NOT NULL DEFAULT '',
    reservation_id       TEXT NOT NULL DEFAULT '',
    type                 TEXT NOT NULL, -- GRANT | RESERVE | RELEASE | SETTLE | DEDUCT | EXPIRE | REVERSAL
    amount_micro         BIGINT NOT NULL DEFAULT 0,
    available_delta_micro BIGINT NOT NULL DEFAULT 0,
    frozen_delta_micro   BIGINT NOT NULL DEFAULT 0,
    balance_after_micro  BIGINT NOT NULL DEFAULT 0,
    frozen_after_micro   BIGINT NOT NULL DEFAULT 0,
    ref_type             TEXT NOT NULL DEFAULT '',
    ref_id               TEXT NOT NULL DEFAULT '',
    reversal_of_tx_id    TEXT NOT NULL DEFAULT '',
    idempotency_key      TEXT NOT NULL,
    actor                TEXT NOT NULL DEFAULT '',
    reason               TEXT NOT NULL DEFAULT '',
    created_at           TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_credit_transaction_idem UNIQUE (idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_credit_transaction_wallet ON credit_transaction (wallet_id, created_at);
CREATE INDEX IF NOT EXISTS idx_credit_transaction_ref ON credit_transaction (ref_type, ref_id);

CREATE TABLE IF NOT EXISTS billing_context (
    context_id            TEXT PRIMARY KEY,
    context_type          TEXT NOT NULL DEFAULT 'ROOT', -- ROOT | CHILD | SYSTEM
    root_context_id       TEXT NOT NULL DEFAULT '',
    user_id               TEXT NOT NULL,
    account_id            TEXT NOT NULL,
    wallet_id             TEXT NOT NULL,
    run_id                TEXT NOT NULL DEFAULT '',
    round_id              TEXT NOT NULL DEFAULT '',
    session_id            TEXT NOT NULL DEFAULT '',
    employee_id           TEXT NOT NULL DEFAULT '',
    project_id            TEXT NOT NULL DEFAULT '',
    client_type           TEXT NOT NULL DEFAULT 'web', -- web | miniapp
    billing_mode          TEXT NOT NULL DEFAULT 'off', -- off | shadow | enforce（创建时快照）
    pricing_version_id    TEXT NOT NULL DEFAULT '',
    pricing_snapshot_json TEXT NOT NULL DEFAULT '{}',
    reserved_micro        BIGINT NOT NULL DEFAULT 0,
    actual_micro          BIGINT NOT NULL DEFAULT 0,
    consumed_micro        BIGINT NOT NULL DEFAULT 0,
    shortfall_micro       BIGINT NOT NULL DEFAULT 0,
    status                TEXT NOT NULL DEFAULT 'created', -- created|active|waiting_approval|quota_exhausted|closing|settling|settled|released|expired
    expires_at            TIMESTAMPTZ,
    settled_at            TIMESTAMPTZ,
    created_at            TIMESTAMPTZ NOT NULL,
    updated_at            TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_billing_context_user ON billing_context (user_id, status, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_billing_context_run ON billing_context (run_id) WHERE run_id <> '';

CREATE TABLE IF NOT EXISTS credit_reservation (
    reservation_id   TEXT PRIMARY KEY,
    context_id       TEXT NOT NULL,
    wallet_id        TEXT NOT NULL,
    user_id          TEXT NOT NULL,
    amount_micro     BIGINT NOT NULL DEFAULT 0,
    settled_micro    BIGINT NOT NULL DEFAULT 0,
    released_micro   BIGINT NOT NULL DEFAULT 0,
    expired_micro    BIGINT NOT NULL DEFAULT 0,
    outstanding_micro BIGINT NOT NULL DEFAULT 0,
    status           TEXT NOT NULL DEFAULT 'ACTIVE', -- ACTIVE | SETTLED | RELEASED | EXPIRED
    expires_at       TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL,
    updated_at       TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_credit_reservation_context ON credit_reservation (context_id, status);

CREATE TABLE IF NOT EXISTS credit_reservation_lot (
    reservation_lot_id TEXT PRIMARY KEY,
    reservation_id     TEXT NOT NULL,
    lot_id             TEXT NOT NULL,
    amount_micro       BIGINT NOT NULL DEFAULT 0,
    settled_micro      BIGINT NOT NULL DEFAULT 0,
    released_micro     BIGINT NOT NULL DEFAULT 0,
    expired_micro      BIGINT NOT NULL DEFAULT 0,
    created_at         TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_credit_reservation_lot_res ON credit_reservation_lot (reservation_id);

CREATE TABLE IF NOT EXISTS billing_settlement (
    settlement_id   TEXT PRIMARY KEY,
    root_context_id TEXT NOT NULL,
    amount_micro    BIGINT NOT NULL DEFAULT 0,
    simulated_micro BIGINT NOT NULL DEFAULT 0,
    shortfall_micro BIGINT NOT NULL DEFAULT 0,
    status          TEXT NOT NULL DEFAULT 'settled', -- settled | shadow_computed
    settled_at      TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_billing_settlement_root UNIQUE (root_context_id)
);

CREATE TABLE IF NOT EXISTS pricing_version (
    pricing_version_id   TEXT PRIMARY KEY,
    version_no           INTEGER NOT NULL,
    base_tokens_per_credit BIGINT NOT NULL DEFAULT 0,
    rounding_mode        TEXT NOT NULL DEFAULT 'ceil', -- ceil | round | floor
    status               TEXT NOT NULL DEFAULT 'draft', -- draft | active | archived
    effective_at         TIMESTAMPTZ,
    created_by           TEXT NOT NULL DEFAULT '',
    created_at           TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_pricing_version_no UNIQUE (version_no)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_pricing_version_active ON pricing_version (status) WHERE status = 'active';

CREATE TABLE IF NOT EXISTS model_pricing (
    model_pricing_id       TEXT PRIMARY KEY,
    pricing_version_id     TEXT NOT NULL,
    model_name             TEXT NOT NULL,
    input_multiplier       TEXT NOT NULL DEFAULT '1',
    output_multiplier      TEXT NOT NULL DEFAULT '1',
    cache_read_multiplier  TEXT NOT NULL DEFAULT '1',
    cache_write_multiplier TEXT NOT NULL DEFAULT '1',
    reasoning_multiplier   TEXT NOT NULL DEFAULT '1',
    cost_input_micro       BIGINT NOT NULL DEFAULT 0,
    cost_output_micro      BIGINT NOT NULL DEFAULT 0,
    created_at             TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_model_pricing UNIQUE (pricing_version_id, model_name)
);

CREATE TABLE IF NOT EXISTS resource_pricing (
    resource_pricing_id TEXT PRIMARY KEY,
    pricing_version_id  TEXT NOT NULL,
    resource_key        TEXT NOT NULL,
    unit_price_micro    BIGINT NOT NULL DEFAULT 0,
    created_at          TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_resource_pricing UNIQUE (pricing_version_id, resource_key)
);

CREATE TABLE IF NOT EXISTS billing_rule (
    rule_id    TEXT PRIMARY KEY,
    rule_key   TEXT NOT NULL,
    value_json TEXT NOT NULL DEFAULT '{}',
    status     TEXT NOT NULL DEFAULT 'active',
    updated_by TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_billing_rule_key UNIQUE (rule_key)
);

CREATE TABLE IF NOT EXISTS billing_outbox (
    outbox_id       TEXT PRIMARY KEY,
    event_type      TEXT NOT NULL,
    biz_key         TEXT NOT NULL,
    payload_json    TEXT NOT NULL DEFAULT '{}',
    status          TEXT NOT NULL DEFAULT 'pending', -- pending | processing | succeeded | failed | dead_letter
    attempts        INTEGER NOT NULL DEFAULT 0,
    max_attempts    INTEGER NOT NULL DEFAULT 5,
    lease_owner     TEXT NOT NULL DEFAULT '',
    lease_expires_at TIMESTAMPTZ,
    last_error      TEXT NOT NULL DEFAULT '',
    run_at          TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL,
    updated_at      TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_billing_outbox_biz UNIQUE (event_type, biz_key)
);
CREATE INDEX IF NOT EXISTS idx_billing_outbox_due ON billing_outbox (status, run_at);

CREATE TABLE IF NOT EXISTS billing_audit_log (
    audit_id          TEXT PRIMARY KEY,
    action            TEXT NOT NULL,
    target_type       TEXT NOT NULL DEFAULT '',
    target_id         TEXT NOT NULL DEFAULT '',
    actor_account_id  TEXT NOT NULL DEFAULT '',
    actor_name        TEXT NOT NULL DEFAULT '',
    reason            TEXT NOT NULL DEFAULT '',
    before_json       TEXT NOT NULL DEFAULT '',
    after_json        TEXT NOT NULL DEFAULT '',
    result            TEXT NOT NULL DEFAULT 'success',
    request_id        TEXT NOT NULL DEFAULT '',
    created_at        TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_billing_audit_time ON billing_audit_log (created_at);
CREATE INDEX IF NOT EXISTS idx_billing_audit_action ON billing_audit_log (action, target_type, target_id);

-- append-only：流水与计费审计不可改删
CREATE OR REPLACE FUNCTION billing_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'billing ledger is append-only';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_credit_transaction_append_only ON credit_transaction;
CREATE TRIGGER trg_credit_transaction_append_only
BEFORE UPDATE OR DELETE ON credit_transaction
FOR EACH ROW EXECUTE FUNCTION billing_append_only();

DROP TRIGGER IF EXISTS trg_billing_audit_log_append_only ON billing_audit_log;
CREATE TRIGGER trg_billing_audit_log_append_only
BEFORE UPDATE OR DELETE ON billing_audit_log
FOR EACH ROW EXECUTE FUNCTION billing_append_only();

INSERT INTO schema_migrations (version) VALUES ('077')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
