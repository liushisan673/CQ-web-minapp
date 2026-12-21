-- =====================================================================
-- 001_init.sql（SQLite 降级版）— 苍擎数据库初始化（设计文档 §7 表清单）
-- 与 PG 版（../001_init.sql）同表清单、同语义；差异点（已记录 docs/03-M1开发记录.md）：
--   1. audit_event 无原生分区：降级为单表 + (employee_id, ts) / (event_type, ts) 索引
--   2. JSONB → TEXT（存 JSON 字符串）；TIMESTAMPTZ → TEXT（ISO 8601）
--   3. PG 专属语法（partition / generated identity）替换为 SQLite 等价物
-- 恢复路径：CQ_DB_URL 指向真实 PG 后 `python -m cangqing.storage.cli init` 即建终态结构。
-- =====================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    applied_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- employee：多员工结构，一档 license 锁 1（§7）
CREATE TABLE IF NOT EXISTS employee (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    pack_id       TEXT NOT NULL,
    pack_version  TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'active',
    config        TEXT NOT NULL DEFAULT '{}',
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

-- session：渠道会话配对（§7）
CREATE TABLE IF NOT EXISTS session (
    id            TEXT PRIMARY KEY,
    employee_id   TEXT NOT NULL REFERENCES employee(id),
    channel       TEXT NOT NULL,
    chat_id       TEXT NOT NULL,
    user_id       TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (channel, chat_id, user_id, employee_id)
);
CREATE INDEX IF NOT EXISTS idx_session_employee ON session (employee_id);

-- audit_event：只追加事件流（§2.3）。【降级偏差】无 partition by ts，
-- 以 (tenant_id, employee_id, ts)/(event_type, ts) 索引近似分区裁剪效果。
CREATE TABLE IF NOT EXISTS audit_event (
    event_id           TEXT NOT NULL,               -- UUID 字符串
    ts                 TEXT NOT NULL DEFAULT (datetime('now')),
    tenant_id          TEXT NOT NULL,
    employee_id        TEXT NOT NULL,
    session_id         TEXT,
    channel            TEXT,
    actor              TEXT NOT NULL,
    event_type         TEXT NOT NULL,
    payload_schema_ver TEXT NOT NULL,
    payload            TEXT NOT NULL DEFAULT '{}',  -- JSON 字符串
    redactions         TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (event_id, ts)
);
CREATE INDEX IF NOT EXISTS idx_audit_event_employee ON audit_event (tenant_id, employee_id, ts);
CREATE INDEX IF NOT EXISTS idx_audit_event_session  ON audit_event (session_id);
CREATE INDEX IF NOT EXISTS idx_audit_event_type     ON audit_event (event_type, ts);

-- append-only 强约束（§2.3）：UPDATE/DELETE 一律 ABORT
--（SQLite 触发器不支持 UPDATE OR DELETE 联写，拆两条，语义与 PG 版单触发器等价）
CREATE TRIGGER IF NOT EXISTS trg_audit_event_no_update
BEFORE UPDATE ON audit_event
BEGIN
    SELECT RAISE(ABORT, 'audit_event is append-only (设计文档 §2.3)');
END;

CREATE TRIGGER IF NOT EXISTS trg_audit_event_no_delete
BEFORE DELETE ON audit_event
BEGIN
    SELECT RAISE(ABORT, 'audit_event is append-only (设计文档 §2.3)');
END;

-- permission_acl（§2.4）：fields NULL=全量；'[]'=拒绝
CREATE TABLE IF NOT EXISTS permission_acl (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    subject     TEXT NOT NULL,
    resource    TEXT NOT NULL,
    rows        TEXT,                               -- FilterExpr JSON | null（语法【待定】）
    fields      TEXT,                               -- JSON array | null
    effect      TEXT NOT NULL CHECK (effect IN ('allow', 'deny')),
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (subject, resource)
);
CREATE INDEX IF NOT EXISTS idx_acl_subject ON permission_acl (subject);

-- 记忆三区（§3.2）：三表物理隔离
CREATE TABLE IF NOT EXISTS memory_official (
    employee_id  TEXT NOT NULL,
    key          TEXT NOT NULL,
    value        TEXT NOT NULL DEFAULT '{}',
    updated_at   TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (employee_id, key)
);

CREATE TABLE IF NOT EXISTS memory_learned (
    employee_id  TEXT NOT NULL,
    key          TEXT NOT NULL,
    value        TEXT NOT NULL DEFAULT '{}',
    updated_at   TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (employee_id, key)
);

CREATE TABLE IF NOT EXISTS memory_user (
    employee_id  TEXT NOT NULL,
    key          TEXT NOT NULL,
    value        TEXT NOT NULL DEFAULT '{}',
    updated_at   TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (employee_id, key)
);

-- channel_config（§7）：凭据加密方案【待定】（§11）
CREATE TABLE IF NOT EXISTS channel_config (
    channel_name  TEXT PRIMARY KEY,
    enabled       INTEGER NOT NULL DEFAULT 0,
    credentials   TEXT,
    extra         TEXT NOT NULL DEFAULT '{}',
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

-- connector_config（§7/§4）：read-only first
CREATE TABLE IF NOT EXISTS connector_config (
    server_name  TEXT PRIMARY KEY,
    type         TEXT NOT NULL,
    endpoints    TEXT NOT NULL DEFAULT '[]',
    mode         TEXT NOT NULL DEFAULT 'read-only',
    enabled      INTEGER NOT NULL DEFAULT 1,
    extra        TEXT NOT NULL DEFAULT '{}',
    updated_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

-- entity_ref / entity_link：【待定】只建不冻，一档可空（§7/§10）
CREATE TABLE IF NOT EXISTS entity_ref (
    id               TEXT PRIMARY KEY,
    entity_type      TEXT NOT NULL,
    external_system  TEXT,
    external_id      TEXT,
    properties       TEXT NOT NULL DEFAULT '{}',
    created_at       TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS entity_link (
    id           TEXT PRIMARY KEY,
    source_ref   TEXT NOT NULL,
    target_ref   TEXT NOT NULL,
    link_type    TEXT NOT NULL DEFAULT 'related',
    properties   TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_entity_link_src ON entity_link (source_ref);
CREATE INDEX IF NOT EXISTS idx_entity_link_dst ON entity_link (target_ref);

-- license_record（§7）
CREATE TABLE IF NOT EXISTS license_record (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    claims       TEXT NOT NULL,
    verified_at  TEXT,
    imported_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- pack_instance（§7）
CREATE TABLE IF NOT EXISTS pack_instance (
    id            TEXT NOT NULL,
    version       TEXT NOT NULL,
    checksum      TEXT NOT NULL,
    imported_at   TEXT NOT NULL DEFAULT (datetime('now')),
    factory_test  TEXT,
    PRIMARY KEY (id, version)
);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('001');

COMMIT;
