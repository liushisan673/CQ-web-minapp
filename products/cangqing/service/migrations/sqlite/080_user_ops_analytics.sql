-- 080_user_ops_analytics.sql — W5/B9-2 用户运营与经营聚合（SQLite）
-- 日聚合表 + 活跃事件幂等索引 + 运营用户写操作幂等表

BEGIN;

CREATE UNIQUE INDEX IF NOT EXISTS uq_user_activity_event_idem
    ON user_activity_event (idempotency_key) WHERE idempotency_key <> '';
CREATE INDEX IF NOT EXISTS idx_user_activity_event_date
    ON user_activity_event (occurred_at, user_id);

CREATE TABLE IF NOT EXISTS user_daily_stat (
    stat_date        TEXT NOT NULL,
    user_id          TEXT NOT NULL,
    client_type      TEXT NOT NULL DEFAULT 'web',
    active_seconds   INTEGER NOT NULL DEFAULT 0,
    session_count    INTEGER NOT NULL DEFAULT 0,
    message_count    INTEGER NOT NULL DEFAULT 0,
    run_count        INTEGER NOT NULL DEFAULT 0,
    credits_consumed INTEGER NOT NULL DEFAULT 0,
    recharge_cents   INTEGER NOT NULL DEFAULT 0,
    refund_cents     INTEGER NOT NULL DEFAULT 0,
    first_active_at  TEXT,
    last_active_at   TEXT,
    updated_at       TEXT NOT NULL,
    PRIMARY KEY (stat_date, user_id, client_type)
);
CREATE INDEX IF NOT EXISTS idx_user_daily_stat_date ON user_daily_stat (stat_date);
CREATE INDEX IF NOT EXISTS idx_user_daily_stat_user ON user_daily_stat (user_id, stat_date);

CREATE TABLE IF NOT EXISTS ops_metric_daily (
    stat_date     TEXT NOT NULL,
    metric_key    TEXT NOT NULL,
    dimension_key TEXT NOT NULL DEFAULT '',
    metric_value  REAL NOT NULL DEFAULT 0,
    extra_json    TEXT NOT NULL DEFAULT '{}',
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (stat_date, metric_key, dimension_key)
);
CREATE INDEX IF NOT EXISTS idx_ops_metric_daily_key ON ops_metric_daily (metric_key, stat_date);

CREATE TABLE IF NOT EXISTS client_daily_stat (
    stat_date      TEXT NOT NULL,
    client_type    TEXT NOT NULL,
    active_users   INTEGER NOT NULL DEFAULT 0,
    session_count  INTEGER NOT NULL DEFAULT 0,
    active_seconds INTEGER NOT NULL DEFAULT 0,
    updated_at     TEXT NOT NULL,
    PRIMARY KEY (stat_date, client_type)
);
CREATE INDEX IF NOT EXISTS idx_client_daily_stat_date ON client_daily_stat (stat_date);

CREATE TABLE IF NOT EXISTS device_stat_daily (
    stat_date       TEXT NOT NULL,
    client_type     TEXT NOT NULL,
    device_model    TEXT NOT NULL DEFAULT '',
    os_name         TEXT NOT NULL DEFAULT '',
    os_version      TEXT NOT NULL DEFAULT '',
    browser_name    TEXT NOT NULL DEFAULT '',
    browser_version TEXT NOT NULL DEFAULT '',
    app_version     TEXT NOT NULL DEFAULT '',
    active_users    INTEGER NOT NULL DEFAULT 0,
    session_count   INTEGER NOT NULL DEFAULT 0,
    active_seconds  INTEGER NOT NULL DEFAULT 0,
    updated_at      TEXT NOT NULL,
    PRIMARY KEY (stat_date, client_type, device_model, os_name, os_version,
                 browser_name, browser_version, app_version)
);
CREATE INDEX IF NOT EXISTS idx_device_stat_daily_date ON device_stat_daily (stat_date);

CREATE TABLE IF NOT EXISTS ops_action_idempotency (
    idem_key      TEXT NOT NULL PRIMARY KEY,
    action        TEXT NOT NULL,
    target_id     TEXT NOT NULL DEFAULT '',
    response_json TEXT NOT NULL DEFAULT '{}',
    created_at    TEXT NOT NULL
);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('080');

COMMIT;
