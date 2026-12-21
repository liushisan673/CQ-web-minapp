-- =====================================================================
-- 001_init.sql — 苍擎数据库初始化（设计文档 §7 表清单）
-- 原则：三档终态结构，一档即建；schema 与档位无关（§1.2）。
-- 后端：PostgreSQL（audit_event 按 ts RANGE 分区 + append-only 触发器）。
-- 运行：python -m cangqing.storage.cli init（CQ_DB_URL=postgresql://...）
-- =====================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------
-- employee（§7）：多员工结构，一档 license 锁 1（seats=1，§2.5）
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS employee (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    pack_id       TEXT NOT NULL,
    pack_version  TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'active',   -- active | offboarded | suspended
    config        JSONB NOT NULL DEFAULT '{}',      -- EmployeeInstance 配置（§3.1）
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
COMMENT ON TABLE employee IS '多员工结构，一档 license 锁 1（§7）';

-- ---------------------------------------------------------------------
-- session（§7）：渠道会话配对
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS session (
    id            TEXT PRIMARY KEY,
    employee_id   TEXT NOT NULL REFERENCES employee(id),
    channel       TEXT NOT NULL,                    -- web | wecom | feishu | console | scheduler
    chat_id       TEXT NOT NULL,
    user_id       TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (channel, chat_id, user_id, employee_id)
);
COMMENT ON TABLE session IS '渠道会话配对（§7）';
CREATE INDEX IF NOT EXISTS idx_session_employee ON session (employee_id);

-- ---------------------------------------------------------------------
-- audit_event（§2.3/§7）：只追加事件流，partition by ts
-- - 矩阵交接 / 中台审批事件 event_type 枚举位一档留好（值可后补）
-- - 控制台检索走本表索引（只读副本/索引表为后续优化项，不改变写入路径）
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS audit_event (
    event_id           UUID NOT NULL,
    ts                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    tenant_id          TEXT NOT NULL,
    employee_id        TEXT NOT NULL,
    session_id         TEXT,
    channel            TEXT,                        -- 渠道名 / console / scheduler
    actor              TEXT NOT NULL,               -- human:user_id / employee:emp_id / system
    event_type         TEXT NOT NULL,               -- audit.event_types 枚举机制，值可后补
    payload_schema_ver TEXT NOT NULL,
    payload            JSONB NOT NULL DEFAULT '{}', -- 按 event_type 分 schema 版本
    redactions         JSONB NOT NULL DEFAULT '[]', -- 落库前已脱敏字段路径
    PRIMARY KEY (event_id, ts)
) PARTITION BY RANGE (ts);
COMMENT ON TABLE audit_event IS '留痕事件流：只追加不修改，无双写路径（§2.3）';

-- 分区策略：default 分区兜底保证不丢事件；按月分区由运维脚本/后续任务滚动创建
--（M1 骨架阶段先建 default + 当月分区样例，检索索引挂父表自动传播）。
CREATE TABLE IF NOT EXISTS audit_event_default PARTITION OF audit_event DEFAULT;

CREATE INDEX IF NOT EXISTS idx_audit_event_employee ON audit_event (tenant_id, employee_id, ts);
CREATE INDEX IF NOT EXISTS idx_audit_event_session  ON audit_event (session_id);
CREATE INDEX IF NOT EXISTS idx_audit_event_type     ON audit_event (event_type, ts);

-- append-only 强约束（§2.3 只追加）：UPDATE/DELETE 一律拒绝
CREATE OR REPLACE FUNCTION cq_audit_event_block_mutations() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'audit_event is append-only (设计文档 §2.3)';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_audit_event_no_update ON audit_event;
CREATE TRIGGER trg_audit_event_no_update
    BEFORE UPDATE OR DELETE ON audit_event
    FOR EACH ROW EXECUTE FUNCTION cq_audit_event_block_mutations();

-- ---------------------------------------------------------------------
-- permission_acl（§2.4/§7）：数据出口过滤的唯一依据
-- fields: NULL = 全量；'[]' = 拒绝（严格区分，与 M0 PermissionACL 语义一致）
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS permission_acl (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    subject     TEXT NOT NULL,                      -- user_id / role / employee_id
    resource    TEXT NOT NULL,                      -- connector.tool / kb.collection / entity_type
    rows        JSONB,                              -- FilterExpr | null（语法【待定】）
    fields      JSONB,                              -- list[str] | null
    effect      TEXT NOT NULL CHECK (effect IN ('allow', 'deny')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (subject, resource)
);
COMMENT ON TABLE permission_acl IS '权限模型：执行点唯一在数据出口（§2.4）';
CREATE INDEX IF NOT EXISTS idx_acl_subject ON permission_acl (subject);

-- ---------------------------------------------------------------------
-- 记忆三区（§3.2）：三表物理隔离；升级包只触碰 official，learned/memory 不动
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS memory_official (
    employee_id  TEXT NOT NULL,
    key          TEXT NOT NULL,                     -- 技能 id / 上岗知识条目
    value        JSONB NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (employee_id, key)
);
COMMENT ON TABLE memory_official IS 'official 区：场景包内容，升级整体替换（§3.2）';

CREATE TABLE IF NOT EXISTS memory_learned (
    employee_id  TEXT NOT NULL,
    key          TEXT NOT NULL,
    value        JSONB NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (employee_id, key)
);
COMMENT ON TABLE memory_learned IS 'learned 区：员工运行沉淀，升级包不触碰（§3.2）';

CREATE TABLE IF NOT EXISTS memory_user (
    employee_id  TEXT NOT NULL,
    key          TEXT NOT NULL,                     -- user 偏好键（含 user 维度时可编码进 key）
    value        JSONB NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (employee_id, key)
);
COMMENT ON TABLE memory_user IS 'memory 区：会话记忆/用户偏好，不触碰（§3.2）';

-- ---------------------------------------------------------------------
-- channel_config（§7）：渠道启用与凭据
-- 凭据加密方案【待定】：倾向应用层 AES-GCM + 主密钥环境变量（§11）
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS channel_config (
    channel_name  TEXT PRIMARY KEY,                 -- web | wecom | feishu
    enabled       BOOLEAN NOT NULL DEFAULT false,
    credentials   TEXT,                             -- 加密后凭据（方案【待定】）
    extra         JSONB NOT NULL DEFAULT '{}',
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
COMMENT ON COLUMN channel_config.credentials IS '加密存储；方案【待定】AES-GCM+主密钥（§11）';

-- ---------------------------------------------------------------------
-- connector_config（§7/§4）：连接器注册（MCP 客户端池 + 只读白名单执行点）
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS connector_config (
    server_name  TEXT PRIMARY KEY,
    type         TEXT NOT NULL,                     -- mcp | ...
    endpoints    JSONB NOT NULL DEFAULT '[]',       -- endpoint 列表
    mode         TEXT NOT NULL DEFAULT 'read-only', -- 白名单模式，默认只读
    enabled      BOOLEAN NOT NULL DEFAULT true,
    extra        JSONB NOT NULL DEFAULT '{}',
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
COMMENT ON TABLE connector_config IS '连接器注册：read-only first（§4）';

-- ---------------------------------------------------------------------
-- entity_ref / entity_link（§2.2/§7）
-- 【待定】建表但一档可空，格式不冻结——所有本体相关变更必须挂【待定】标签评审（§10）
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS entity_ref (
    id               TEXT PRIMARY KEY,
    entity_type      TEXT NOT NULL,
    external_system  TEXT,                          -- 来源系统（ERP/CRM/OA，可空=内部实体）
    external_id      TEXT,                          -- 来源系统主键
    properties       JSONB NOT NULL DEFAULT '{}',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
COMMENT ON TABLE entity_ref IS '【待定】EntityRouter 候选实现用：只建不冻，一档可空（§7）';

CREATE TABLE IF NOT EXISTS entity_link (
    id           TEXT PRIMARY KEY,
    source_ref   TEXT NOT NULL,
    target_ref   TEXT NOT NULL,
    link_type    TEXT NOT NULL DEFAULT 'related',
    properties   JSONB NOT NULL DEFAULT '{}',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
COMMENT ON TABLE entity_link IS '【待定】实体关系：只建不冻（§7）';
CREATE INDEX IF NOT EXISTS idx_entity_link_src ON entity_link (source_ref);
CREATE INDEX IF NOT EXISTS idx_entity_link_dst ON entity_link (target_ref);

-- ---------------------------------------------------------------------
-- license_record（§2.5/§7）：导入历史（claims 原文 + 验签时间）
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS license_record (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    claims       TEXT NOT NULL,                     -- 原文（JSON 文本）
    verified_at  TIMESTAMPTZ,
    imported_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
COMMENT ON TABLE license_record IS 'license 导入历史（§7）';

-- ---------------------------------------------------------------------
-- pack_instance（§7）：场景包导入台账
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pack_instance (
    id            TEXT NOT NULL,                    -- pack_id（如 contract-reviewer）
    version       TEXT NOT NULL,                    -- semver
    checksum      TEXT NOT NULL,
    imported_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    factory_test  TEXT,                             -- 出厂实测凭证（无实测不上架，§2.1）
    PRIMARY KEY (id, version)
);
COMMENT ON TABLE pack_instance IS '场景包导入台账（§7）';

-- ---------------------------------------------------------------------
INSERT INTO schema_migrations (version) VALUES ('001')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
