-- 048_channel_outbox.sql — 渠道主动出站队列（状态机 + 幂等 + 退避重试）
BEGIN;

CREATE TABLE IF NOT EXISTS channel_outbox (
    id              TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL DEFAULT 'default',
    channel_name    TEXT NOT NULL,
    account_id      TEXT,
    chat_id         TEXT NOT NULL,
    reply_to        TEXT,
    content         TEXT NOT NULL DEFAULT '',
    attachments     TEXT NOT NULL DEFAULT '[]',
    status          TEXT NOT NULL DEFAULT 'pending',
    attempts        INTEGER NOT NULL DEFAULT 0,
    max_attempts    INTEGER NOT NULL DEFAULT 3,
    next_attempt_at TEXT,
    last_error      TEXT,
    idempotency_key TEXT,
    source          TEXT NOT NULL DEFAULT 'api',
    source_id       TEXT,
    created_by      TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    sent_at         TEXT
);

CREATE INDEX IF NOT EXISTS idx_channel_outbox_due
    ON channel_outbox (tenant_id, status, next_attempt_at);
CREATE INDEX IF NOT EXISTS idx_channel_outbox_created
    ON channel_outbox (tenant_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_channel_outbox_idem
    ON channel_outbox (tenant_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

INSERT INTO schema_migrations (version) VALUES ('048')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
