-- =====================================================================
-- 079_billing_commerce.sql — W4/B5-3 套餐/订单/支付/退款/对账/渠道/签到（PostgreSQL）
-- =====================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS billing_package (
    package_id               TEXT PRIMARY KEY,
    code                     TEXT NOT NULL,
    version                  INTEGER NOT NULL DEFAULT 1,
    name                     TEXT NOT NULL,
    type                     TEXT NOT NULL DEFAULT 'member', -- member | credits
    description              TEXT NOT NULL DEFAULT '',
    price_cents              INTEGER NOT NULL DEFAULT 0,
    currency                 TEXT NOT NULL DEFAULT 'CNY',
    credits_micro            BIGINT NOT NULL DEFAULT 0,
    validity_days            INTEGER NOT NULL DEFAULT 0,
    member_days              INTEGER NOT NULL DEFAULT 0,
    purchase_limit           INTEGER NOT NULL DEFAULT 0,
    purchase_limit_window_days INTEGER NOT NULL DEFAULT 0,
    benefits_json            TEXT NOT NULL DEFAULT '{}',
    applicable_clients_json  TEXT NOT NULL DEFAULT '["web","miniapp"]',
    sort_order               INTEGER NOT NULL DEFAULT 0,
    status                   TEXT NOT NULL DEFAULT 'draft', -- draft | on_sale | off_sale
    created_by               TEXT NOT NULL DEFAULT '',
    created_at               TIMESTAMPTZ NOT NULL,
    updated_at               TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_billing_package_code_version UNIQUE (code, version),
    CONSTRAINT ck_billing_package_price CHECK (price_cents >= 0),
    CONSTRAINT ck_billing_package_credits CHECK (credits_micro >= 0)
);
CREATE INDEX IF NOT EXISTS idx_billing_package_sale ON billing_package (status, type, sort_order);

CREATE TABLE IF NOT EXISTS billing_subscription (
    subscription_id TEXT PRIMARY KEY,
    user_id         TEXT NOT NULL,
    package_id      TEXT NOT NULL DEFAULT '',
    package_code    TEXT NOT NULL DEFAULT '',
    period_days     INTEGER NOT NULL DEFAULT 0,
    status          TEXT NOT NULL DEFAULT 'active', -- active | expired
    started_at      TIMESTAMPTZ NOT NULL,
    expires_at      TIMESTAMPTZ NOT NULL,
    source_order_id TEXT NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ NOT NULL,
    updated_at      TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_billing_subscription_user ON billing_subscription (user_id, status, expires_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_billing_subscription_order ON billing_subscription (source_order_id) WHERE source_order_id <> '';

CREATE TABLE IF NOT EXISTS commerce_order (
    order_id             TEXT PRIMARY KEY,
    out_trade_no         TEXT NOT NULL,
    buyer_user_id        TEXT NOT NULL,
    account_id           TEXT NOT NULL DEFAULT '',
    client_type          TEXT NOT NULL DEFAULT 'web',
    channel              TEXT NOT NULL DEFAULT '',
    package_id           TEXT NOT NULL DEFAULT '',
    package_snapshot_json TEXT NOT NULL DEFAULT '{}',
    amount_cents         INTEGER NOT NULL DEFAULT 0,
    currency             TEXT NOT NULL DEFAULT 'CNY',
    status               TEXT NOT NULL DEFAULT 'created', -- created|pending_payment|paid|fulfilled|closed|partially_refunded|refunded
    merchant_scope       TEXT NOT NULL DEFAULT 'PLATFORM',
    idempotency_key      TEXT NOT NULL,
    created_at           TIMESTAMPTZ NOT NULL,
    paid_at              TIMESTAMPTZ,
    fulfilled_at         TIMESTAMPTZ,
    closed_at            TIMESTAMPTZ,
    updated_at           TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_commerce_order_trade_no UNIQUE (out_trade_no),
    CONSTRAINT uq_commerce_order_idem UNIQUE (idempotency_key),
    CONSTRAINT ck_commerce_order_amount CHECK (amount_cents >= 0)
);
CREATE INDEX IF NOT EXISTS idx_commerce_order_user ON commerce_order (buyer_user_id, created_at);

CREATE TABLE IF NOT EXISTS payment_transaction (
    transaction_id   TEXT PRIMARY KEY,
    order_id         TEXT NOT NULL,
    channel          TEXT NOT NULL,
    channel_trade_no TEXT NOT NULL DEFAULT '',
    amount_cents     INTEGER NOT NULL DEFAULT 0,
    status           TEXT NOT NULL DEFAULT 'created', -- created | pending | success | failed | closed
    pay_params_json  TEXT NOT NULL DEFAULT '{}',
    raw_summary_json TEXT NOT NULL DEFAULT '{}',
    idempotency_key  TEXT NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL,
    updated_at       TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_payment_transaction_idem UNIQUE (idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_payment_transaction_order ON payment_transaction (order_id, status);

CREATE TABLE IF NOT EXISTS payment_callback_log (
    callback_id    TEXT PRIMARY KEY,
    channel        TEXT NOT NULL,
    order_id       TEXT NOT NULL DEFAULT '',
    out_trade_no   TEXT NOT NULL DEFAULT '',
    amount_cents   INTEGER NOT NULL DEFAULT 0,
    verify_result  TEXT NOT NULL DEFAULT '', -- ok | bad_signature | amount_mismatch | unknown_order | duplicate | channel_unavailable
    processed      BOOLEAN NOT NULL DEFAULT FALSE,
    payload_digest TEXT NOT NULL DEFAULT '',
    created_at     TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_payment_callback_order ON payment_callback_log (order_id, created_at);

CREATE TABLE IF NOT EXISTS refund_order (
    refund_id                  TEXT PRIMARY KEY,
    refund_no                  TEXT NOT NULL,
    out_refund_no              TEXT NOT NULL,
    order_id                   TEXT NOT NULL,
    payment_transaction_id     TEXT NOT NULL DEFAULT '',
    user_id                    TEXT NOT NULL,
    amount_cents               INTEGER NOT NULL DEFAULT 0,
    status                     TEXT NOT NULL DEFAULT 'pending_review', -- pending_review|approved|rejected|processing|completed|failed
    payment_refund_status      TEXT NOT NULL DEFAULT 'pending', -- pending | succeeded | failed
    credit_reclaim_status      TEXT NOT NULL DEFAULT 'pending', -- pending | succeeded | skipped | failed
    credit_reclaim_expected_micro BIGINT NOT NULL DEFAULT 0,
    credit_reclaim_actual_micro BIGINT NOT NULL DEFAULT 0,
    credit_reclaim_skipped_micro BIGINT NOT NULL DEFAULT 0,
    credit_reclaim_tx_id       TEXT NOT NULL DEFAULT '',
    credit_reclaim_error       TEXT NOT NULL DEFAULT '',
    reason                     TEXT NOT NULL DEFAULT '',
    reviewed_by                TEXT NOT NULL DEFAULT '',
    reviewed_at                TIMESTAMPTZ,
    created_at                 TIMESTAMPTZ NOT NULL,
    updated_at                 TIMESTAMPTZ NOT NULL,
    completed_at               TIMESTAMPTZ,
    CONSTRAINT uq_refund_order_no UNIQUE (refund_no),
    CONSTRAINT uq_refund_order_out_no UNIQUE (out_refund_no),
    CONSTRAINT ck_refund_order_amount CHECK (amount_cents > 0)
);
CREATE INDEX IF NOT EXISTS idx_refund_order_user ON refund_order (user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_refund_order_order ON refund_order (order_id, status);

CREATE TABLE IF NOT EXISTS payment_reconciliation (
    reconciliation_id TEXT PRIMARY KEY,
    batch_no          TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'open', -- open | closed
    source            TEXT NOT NULL DEFAULT 'internal',
    imported_count    INTEGER NOT NULL DEFAULT 0,
    matched_count     INTEGER NOT NULL DEFAULT 0,
    diff_count        INTEGER NOT NULL DEFAULT 0,
    summary_json      TEXT NOT NULL DEFAULT '{}',
    created_by        TEXT NOT NULL DEFAULT '',
    created_at        TIMESTAMPTZ NOT NULL,
    closed_at         TIMESTAMPTZ,
    CONSTRAINT uq_payment_reconciliation_batch UNIQUE (batch_no)
);

CREATE TABLE IF NOT EXISTS payment_reconciliation_diff (
    diff_id             TEXT PRIMARY KEY,
    reconciliation_id   TEXT NOT NULL,
    order_id            TEXT NOT NULL DEFAULT '',
    payment_transaction_id TEXT NOT NULL DEFAULT '',
    diff_type           TEXT NOT NULL DEFAULT '', -- amount_mismatch | missing_transaction | missing_order | status_mismatch
    expected_json       TEXT NOT NULL DEFAULT '{}',
    actual_json         TEXT NOT NULL DEFAULT '{}',
    status              TEXT NOT NULL DEFAULT 'open', -- open | resolved
    resolution          TEXT NOT NULL DEFAULT '',
    resolved_by         TEXT NOT NULL DEFAULT '',
    created_at          TIMESTAMPTZ NOT NULL,
    updated_at          TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_payment_reconciliation_diff ON payment_reconciliation_diff (reconciliation_id, status);

CREATE TABLE IF NOT EXISTS billing_payment_channel (
    channel         TEXT PRIMARY KEY,
    name            TEXT NOT NULL DEFAULT '',
    enabled         BOOLEAN NOT NULL DEFAULT FALSE,
    available       BOOLEAN NOT NULL DEFAULT FALSE,
    merchant_scope  TEXT NOT NULL DEFAULT 'PLATFORM',
    schema_json     TEXT NOT NULL DEFAULT '{}',
    config_cipher   TEXT NOT NULL DEFAULT '',
    change_log_json TEXT NOT NULL DEFAULT '[]',
    updated_by      TEXT NOT NULL DEFAULT '',
    updated_at      TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS user_checkin (
    checkin_id     TEXT PRIMARY KEY,
    user_id        TEXT NOT NULL,
    checkin_date   TEXT NOT NULL,
    reward_micro   BIGINT NOT NULL DEFAULT 0,
    is_member      BOOLEAN NOT NULL DEFAULT FALSE,
    idempotency_key TEXT NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_user_checkin_date UNIQUE (user_id, checkin_date),
    CONSTRAINT uq_user_checkin_idem UNIQUE (idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_user_checkin_user ON user_checkin (user_id, created_at);

-- 默认渠道行（真实渠道未开通资质：available=false；mock 仅非生产测试替身）
INSERT INTO billing_payment_channel (channel, name, enabled, available, merchant_scope, schema_json, updated_at)
VALUES
    ('wechat_web', '微信支付（Web）', FALSE, FALSE, 'PLATFORM', '{"type":"object","fields":["app_id","mch_id","api_v3_key"]}', NOW()),
    ('alipay_web', '支付宝（Web）', FALSE, FALSE, 'PLATFORM', '{"type":"object","fields":["app_id","private_key","public_key"]}', NOW()),
    ('wechat_miniapp', '微信支付（小程序）', FALSE, FALSE, 'PLATFORM', '{"type":"object","fields":["app_id","mch_id","api_v3_key"]}', NOW()),
    ('mock', '测试替身（仅非生产验证）', FALSE, FALSE, 'PLATFORM', '{"type":"object","fields":["mock_secret"]}', NOW())
ON CONFLICT (channel) DO NOTHING;

-- 回调日志与计费审计追加语义：回调日志不可改删（审计链）
CREATE OR REPLACE FUNCTION payment_callback_log_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'payment_callback_log is append-only';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_payment_callback_log_append_only ON payment_callback_log;
CREATE TRIGGER trg_payment_callback_log_append_only
BEFORE UPDATE OR DELETE ON payment_callback_log
FOR EACH ROW EXECUTE FUNCTION payment_callback_log_append_only();

INSERT INTO schema_migrations (version) VALUES ('079')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
