-- =====================================================================
-- 091_refund_workflow.sql — 退款业务闭环（SQLite）
-- 与 PostgreSQL 版本字段/索引/表保持一致。
-- =====================================================================

BEGIN;

ALTER TABLE refund_order ADD COLUMN origin TEXT NOT NULL DEFAULT 'user';
ALTER TABLE refund_order ADD COLUMN initiator TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN review_status TEXT NOT NULL DEFAULT 'pending';
ALTER TABLE refund_order ADD COLUMN review_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN reviewed_account_id TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN executed_by TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN executed_account_id TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN executed_at TEXT;
ALTER TABLE refund_order ADD COLUMN execute_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN freeze_id TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN idempotency_key TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN expires_at TEXT;
ALTER TABLE refund_order ADD COLUMN closed_at TEXT;
ALTER TABLE refund_order ADD COLUMN close_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN active_lock TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN channel TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN channel_refund_no TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN channel_refund_status TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN channel_error_code TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN channel_error_message TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN channel_error_recoverable INTEGER NOT NULL DEFAULT 1;
ALTER TABLE refund_order ADD COLUMN channel_raw_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE refund_order ADD COLUMN query_attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE refund_order ADD COLUMN next_query_at TEXT;
ALTER TABLE refund_order ADD COLUMN recovery_attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE refund_order ADD COLUMN last_recovery_error TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN recovery_exhausted INTEGER NOT NULL DEFAULT 0;
ALTER TABLE refund_order ADD COLUMN calc_base_granted_micro INTEGER NOT NULL DEFAULT 0;
ALTER TABLE refund_order ADD COLUMN calc_base_remaining_micro INTEGER NOT NULL DEFAULT 0;
ALTER TABLE refund_order ADD COLUMN calc_gift_remaining_micro INTEGER NOT NULL DEFAULT 0;
ALTER TABLE refund_order ADD COLUMN calc_paid_cents INTEGER NOT NULL DEFAULT 0;
ALTER TABLE refund_order ADD COLUMN calc_refundable_cents INTEGER NOT NULL DEFAULT 0;
ALTER TABLE refund_order ADD COLUMN calc_digest TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN calc_snapshot_json TEXT NOT NULL DEFAULT '{}';

UPDATE refund_order SET review_status = 'rejected' WHERE status = 'rejected' AND review_status = 'pending';
UPDATE refund_order SET review_status = 'approved'
 WHERE status IN ('approved', 'processing', 'completed') AND review_status = 'pending';
UPDATE refund_order SET expires_at = datetime(created_at, '+7 days') WHERE expires_at IS NULL;
UPDATE refund_order SET idempotency_key = refund_no WHERE idempotency_key = '';
UPDATE refund_order SET active_lock = order_id
 WHERE status IN ('pending_review', 'approved', 'processing', 'pending_confirm', 'failed', 'reclaim_failed')
   AND active_lock = '';

CREATE UNIQUE INDEX IF NOT EXISTS uq_refund_order_active_order
    ON refund_order (active_lock) WHERE active_lock <> '';
CREATE UNIQUE INDEX IF NOT EXISTS uq_refund_order_idem
    ON refund_order (idempotency_key) WHERE idempotency_key <> '';

ALTER TABLE credit_lot ADD COLUMN credit_kind TEXT NOT NULL DEFAULT '';
UPDATE credit_lot SET credit_kind = 'base' WHERE source = 'PACKAGE' AND credit_kind = '';

CREATE TABLE IF NOT EXISTS refund_credit_freeze (
    freeze_id     TEXT NOT NULL PRIMARY KEY,
    refund_id     TEXT NOT NULL,
    order_id      TEXT NOT NULL,
    user_id       TEXT NOT NULL,
    wallet_id     TEXT NOT NULL,
    lot_id        TEXT NOT NULL,
    base_micro    INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL DEFAULT 'frozen',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    released_at   TEXT,
    reclaimed_at  TEXT,
    CONSTRAINT uq_refund_credit_freeze_refund UNIQUE (refund_id),
    CONSTRAINT ck_refund_credit_freeze_micro CHECK (base_micro >= 0)
);
CREATE INDEX IF NOT EXISTS idx_refund_credit_freeze_lot ON refund_credit_freeze (lot_id, status);

CREATE TABLE IF NOT EXISTS refund_event (
    event_id      TEXT NOT NULL PRIMARY KEY,
    refund_id     TEXT NOT NULL,
    event_type    TEXT NOT NULL,
    from_status   TEXT NOT NULL DEFAULT '',
    to_status     TEXT NOT NULL DEFAULT '',
    actor         TEXT NOT NULL DEFAULT '',
    reason        TEXT NOT NULL DEFAULT '',
    detail_json   TEXT NOT NULL DEFAULT '{}',
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_refund_event_refund ON refund_event (refund_id, created_at);

CREATE TABLE IF NOT EXISTS credit_consumption_allocation (
    allocation_id TEXT NOT NULL PRIMARY KEY,
    wallet_id     TEXT NOT NULL,
    user_id       TEXT NOT NULL,
    lot_id        TEXT NOT NULL,
    order_id      TEXT NOT NULL DEFAULT '',
    tx_id         TEXT NOT NULL DEFAULT '',
    ref_type      TEXT NOT NULL DEFAULT '',
    ref_id        TEXT NOT NULL DEFAULT '',
    amount_micro  INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_credit_consumption_lot ON credit_consumption_allocation (lot_id, created_at);
CREATE INDEX IF NOT EXISTS idx_credit_consumption_ref ON credit_consumption_allocation (ref_type, ref_id);

CREATE TABLE IF NOT EXISTS billing_dead_letter_ack (
    ack_id        TEXT NOT NULL PRIMARY KEY,
    source_type   TEXT NOT NULL,
    source_id     TEXT NOT NULL,
    reason        TEXT NOT NULL DEFAULT '',
    handled_by    TEXT NOT NULL DEFAULT '',
    handled_at    TEXT NOT NULL,
    CONSTRAINT uq_billing_dead_letter_ack UNIQUE (source_type, source_id)
);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('091');

COMMIT;
