-- =====================================================================
-- 091_refund_workflow.sql — 退款业务闭环（PostgreSQL）
-- 退款状态机字段、积分冻结关联、退款事件、消费批次分配、死信处置记录。
-- =====================================================================

BEGIN;

ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS origin TEXT NOT NULL DEFAULT 'user';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS initiator TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS review_status TEXT NOT NULL DEFAULT 'pending';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS review_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS reviewed_account_id TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS executed_by TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS executed_account_id TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS executed_at TIMESTAMPTZ;
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS execute_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS freeze_id TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS idempotency_key TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS closed_at TIMESTAMPTZ;
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS close_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS active_lock TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS channel TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS channel_refund_no TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS channel_refund_status TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS channel_error_code TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS channel_error_message TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS channel_error_recoverable INTEGER NOT NULL DEFAULT 1;
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS channel_raw_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS query_attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS next_query_at TIMESTAMPTZ;
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS recovery_attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS last_recovery_error TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS recovery_exhausted INTEGER NOT NULL DEFAULT 0;
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS calc_base_granted_micro BIGINT NOT NULL DEFAULT 0;
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS calc_base_remaining_micro BIGINT NOT NULL DEFAULT 0;
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS calc_gift_remaining_micro BIGINT NOT NULL DEFAULT 0;
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS calc_paid_cents INTEGER NOT NULL DEFAULT 0;
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS calc_refundable_cents INTEGER NOT NULL DEFAULT 0;
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS calc_digest TEXT NOT NULL DEFAULT '';
ALTER TABLE refund_order ADD COLUMN IF NOT EXISTS calc_snapshot_json TEXT NOT NULL DEFAULT '{}';

-- 旧数据回填：审核状态、有效期、幂等键、同订单唯一有效申请锁
UPDATE refund_order SET review_status = 'rejected' WHERE status = 'rejected' AND review_status = 'pending';
UPDATE refund_order SET review_status = 'approved'
 WHERE status IN ('approved', 'processing', 'completed') AND review_status = 'pending';
UPDATE refund_order SET expires_at = created_at + INTERVAL '7 days' WHERE expires_at IS NULL;
UPDATE refund_order SET idempotency_key = refund_no WHERE idempotency_key = '';
UPDATE refund_order SET active_lock = order_id
 WHERE status IN ('pending_review', 'approved', 'processing', 'pending_confirm', 'failed', 'reclaim_failed')
   AND active_lock = '';

CREATE UNIQUE INDEX IF NOT EXISTS uq_refund_order_active_order
    ON refund_order (active_lock) WHERE active_lock <> '';
CREATE UNIQUE INDEX IF NOT EXISTS uq_refund_order_idem
    ON refund_order (idempotency_key) WHERE idempotency_key <> '';

ALTER TABLE credit_lot ADD COLUMN IF NOT EXISTS credit_kind TEXT NOT NULL DEFAULT '';
UPDATE credit_lot SET credit_kind = 'base' WHERE source = 'PACKAGE' AND credit_kind = '';

CREATE TABLE IF NOT EXISTS refund_credit_freeze (
    freeze_id     TEXT PRIMARY KEY,
    refund_id     TEXT NOT NULL,
    order_id      TEXT NOT NULL,
    user_id       TEXT NOT NULL,
    wallet_id     TEXT NOT NULL,
    lot_id        TEXT NOT NULL,
    base_micro    BIGINT NOT NULL DEFAULT 0,
    status        TEXT NOT NULL DEFAULT 'frozen', -- frozen | reclaimed | released
    created_at    TIMESTAMPTZ NOT NULL,
    updated_at    TIMESTAMPTZ NOT NULL,
    released_at   TIMESTAMPTZ,
    reclaimed_at  TIMESTAMPTZ,
    CONSTRAINT uq_refund_credit_freeze_refund UNIQUE (refund_id),
    CONSTRAINT ck_refund_credit_freeze_micro CHECK (base_micro >= 0)
);
CREATE INDEX IF NOT EXISTS idx_refund_credit_freeze_lot ON refund_credit_freeze (lot_id, status);

CREATE TABLE IF NOT EXISTS refund_event (
    event_id     TEXT PRIMARY KEY,
    refund_id    TEXT NOT NULL,
    event_type   TEXT NOT NULL,
    from_status  TEXT NOT NULL DEFAULT '',
    to_status    TEXT NOT NULL DEFAULT '',
    actor        TEXT NOT NULL DEFAULT '',
    reason       TEXT NOT NULL DEFAULT '',
    detail_json  TEXT NOT NULL DEFAULT '{}',
    created_at   TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_refund_event_refund ON refund_event (refund_id, created_at);

CREATE TABLE IF NOT EXISTS credit_consumption_allocation (
    allocation_id TEXT PRIMARY KEY,
    wallet_id     TEXT NOT NULL,
    user_id       TEXT NOT NULL,
    lot_id        TEXT NOT NULL,
    order_id      TEXT NOT NULL DEFAULT '',
    tx_id         TEXT NOT NULL DEFAULT '',
    ref_type      TEXT NOT NULL DEFAULT '',
    ref_id        TEXT NOT NULL DEFAULT '',
    amount_micro  BIGINT NOT NULL DEFAULT 0,
    created_at    TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_credit_consumption_lot ON credit_consumption_allocation (lot_id, created_at);
CREATE INDEX IF NOT EXISTS idx_credit_consumption_ref ON credit_consumption_allocation (ref_type, ref_id);

CREATE TABLE IF NOT EXISTS billing_dead_letter_ack (
    ack_id        TEXT PRIMARY KEY,
    source_type   TEXT NOT NULL,
    source_id     TEXT NOT NULL,
    reason        TEXT NOT NULL DEFAULT '',
    handled_by    TEXT NOT NULL DEFAULT '',
    handled_at    TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_billing_dead_letter_ack UNIQUE (source_type, source_id)
);

INSERT INTO schema_migrations (version) VALUES ('091')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
