-- 061_channel_weixin_state.sql — 微信个人号状态与引用缓存（PostgreSQL）
BEGIN;

-- 微信个人号渠道持久化状态：长轮询游标 get_updates_buf、按 peer 的 context_token 等。
CREATE TABLE IF NOT EXISTS channel_weixin_state (
    tenant_id  TEXT NOT NULL DEFAULT 'default',
    account_id TEXT NOT NULL DEFAULT '',
    state_key  TEXT NOT NULL,
    value      TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, account_id, state_key)
);

-- 微信个人号引用缓存：入站/出站消息正文与媒体路径，供引用回复还原原文。
CREATE TABLE IF NOT EXISTS channel_weixin_quote (
    tenant_id       TEXT NOT NULL DEFAULT 'default',
    account_id      TEXT NOT NULL DEFAULT '',
    conversation_id TEXT NOT NULL DEFAULT '',
    message_id      TEXT NOT NULL,
    direction       TEXT NOT NULL DEFAULT 'inbound',
    body            TEXT NOT NULL DEFAULT '',
    media_path      TEXT NOT NULL DEFAULT '',
    media_mime      TEXT NOT NULL DEFAULT '',
    media_name      TEXT NOT NULL DEFAULT '',
    raw_item        TEXT NOT NULL DEFAULT '',
    created_at      BIGINT NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant_id, account_id, message_id)
);

CREATE INDEX IF NOT EXISTS idx_channel_weixin_quote_conv
    ON channel_weixin_quote (tenant_id, account_id, conversation_id, created_at);

INSERT INTO schema_migrations (version) VALUES ('061')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
