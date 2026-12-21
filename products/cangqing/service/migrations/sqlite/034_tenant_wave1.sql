-- 034_tenant_wave1.sql — 租户 Wave1/2（SQLite）
-- 所有业务行归入 default；全局目录/控制面表保持原样。
-- SQLite 不支持 ADD COLUMN IF NOT EXISTS；migration 由 schema_migrations 保证只执行一次。
PRAGMA foreign_keys=OFF;
PRAGMA legacy_alter_table=ON;
BEGIN;

-- 仅加列、无需重建主键的表。
ALTER TABLE project_file ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE project_file_version ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE project_member ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE session_message ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE team_run ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE team_task ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE team_handoff ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE project_team ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE knowledge_document ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE schedule_run ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE channel_account ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE connector_config ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';

-- employee：允许不同租户使用相同员工 id；子表在下方同步重建。
CREATE TABLE employee_034 (
    id            TEXT NOT NULL,
    name          TEXT NOT NULL,
    pack_id       TEXT NOT NULL,
    pack_version  TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'active',
    config        TEXT NOT NULL DEFAULT '{}',
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
    capability    TEXT NOT NULL DEFAULT '',
    tenant_id     TEXT NOT NULL DEFAULT 'default',
    PRIMARY KEY (tenant_id, id)
);
INSERT INTO employee_034
    (id, name, pack_id, pack_version, status, config, created_at, updated_at, capability, tenant_id)
SELECT id, name, pack_id, pack_version, status, config, created_at, updated_at, capability, 'default'
FROM employee;
DROP TABLE employee;
ALTER TABLE employee_034 RENAME TO employee;

-- session：旧 (channel,chat,user,employee) 唯一键加入 tenant。
CREATE TABLE session_034 (
    id            TEXT PRIMARY KEY,
    employee_id   TEXT NOT NULL,
    channel       TEXT NOT NULL,
    chat_id       TEXT NOT NULL,
    user_id       TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
    project_id    TEXT,
    title         TEXT,
    pinned_at     TEXT,
    tenant_id     TEXT NOT NULL DEFAULT 'default',
    UNIQUE (tenant_id, channel, chat_id, user_id, employee_id),
    FOREIGN KEY (tenant_id, employee_id) REFERENCES employee(tenant_id, id)
);
INSERT INTO session_034
    (id, employee_id, channel, chat_id, user_id, created_at, updated_at,
     project_id, title, pinned_at, tenant_id)
SELECT id, employee_id, channel, chat_id, user_id, created_at, updated_at,
       project_id, title, pinned_at, 'default'
FROM session;
DROP TABLE session;
ALTER TABLE session_034 RENAME TO session;
CREATE INDEX IF NOT EXISTS idx_session_employee ON session (employee_id);
CREATE INDEX IF NOT EXISTS idx_session_project ON session (project_id);
CREATE INDEX IF NOT EXISTS idx_session_pinned ON session (project_id, pinned_at);
CREATE INDEX IF NOT EXISTS idx_session_tenant ON session (tenant_id, project_id);

-- project：保留全局唯一 id，员工外键改为租户复合外键。
CREATE TABLE project_034 (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    employee_id   TEXT NOT NULL,
    owner_id      TEXT NOT NULL,
    workspace_dir TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'active',
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
    pinned_at     TEXT,
    tenant_id     TEXT NOT NULL DEFAULT 'default',
    FOREIGN KEY (tenant_id, employee_id) REFERENCES employee(tenant_id, id)
);
INSERT INTO project_034
    (id, name, description, employee_id, owner_id, workspace_dir, status,
     created_at, updated_at, pinned_at, tenant_id)
SELECT id, name, description, employee_id, owner_id, workspace_dir, status,
       created_at, updated_at, pinned_at, 'default'
FROM project;
DROP TABLE project;
ALTER TABLE project_034 RENAME TO project;
CREATE INDEX IF NOT EXISTS idx_project_pinned ON project (pinned_at);
CREATE INDEX IF NOT EXISTS idx_project_tenant ON project (tenant_id, status, updated_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_project_member_tenant
    ON project_member (tenant_id, project_id, user_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_project_file_tenant_path
    ON project_file (tenant_id, project_id, path);
CREATE INDEX IF NOT EXISTS idx_project_file_tenant
    ON project_file (tenant_id, project_id, path);
CREATE INDEX IF NOT EXISTS idx_session_message_tenant
    ON session_message (tenant_id, session_id, created_at);

-- skill 及其员工子表。
CREATE TABLE skill_034 (
    id            TEXT PRIMARY KEY,
    employee_id   TEXT NOT NULL,
    name          TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    instruction   TEXT NOT NULL DEFAULT '',
    enabled       INTEGER NOT NULL DEFAULT 1,
    scope         TEXT NOT NULL DEFAULT 'official',
    version       TEXT NOT NULL DEFAULT '1',
    source        TEXT NOT NULL DEFAULT 'manual',
    token_estimate INTEGER NOT NULL DEFAULT 0,
    created_by    TEXT NOT NULL DEFAULT 'system',
    updated_by    TEXT NOT NULL DEFAULT 'system',
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
    execution_type TEXT NOT NULL DEFAULT 'instruction',
    execution_code TEXT NOT NULL DEFAULT '',
    tenant_id     TEXT NOT NULL DEFAULT 'default',
    UNIQUE (tenant_id, employee_id, name, scope),
    FOREIGN KEY (tenant_id, employee_id) REFERENCES employee(tenant_id, id)
);
INSERT INTO skill_034
    (id, employee_id, name, description, instruction, enabled, scope, version, source,
     token_estimate, created_by, updated_by, created_at, updated_at,
     execution_type, execution_code, tenant_id)
SELECT id, employee_id, name, description, instruction, enabled, scope, version, source,
       token_estimate, created_by, updated_by, created_at, updated_at,
       execution_type, execution_code, 'default'
FROM skill;
DROP TABLE skill;
ALTER TABLE skill_034 RENAME TO skill;
CREATE INDEX IF NOT EXISTS idx_skill_employee ON skill (employee_id, enabled);
CREATE INDEX IF NOT EXISTS idx_skill_tenant_employee ON skill (tenant_id, employee_id, enabled);

CREATE TABLE skill_revision_034 (
    id          TEXT PRIMARY KEY,
    skill_id    TEXT NOT NULL,
    employee_id TEXT NOT NULL,
    name        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    instruction TEXT NOT NULL,
    version     TEXT NOT NULL,
    created_by  TEXT NOT NULL DEFAULT 'admin',
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    tenant_id   TEXT NOT NULL DEFAULT 'default'
);
INSERT INTO skill_revision_034
    (id, skill_id, employee_id, name, description, instruction, version,
     created_by, created_at, tenant_id)
SELECT id, skill_id, employee_id, name, description, instruction, version,
       created_by, created_at, 'default'
FROM skill_revision;
DROP TABLE skill_revision;
ALTER TABLE skill_revision_034 RENAME TO skill_revision;
CREATE INDEX IF NOT EXISTS idx_skill_revision_skill ON skill_revision (skill_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_skill_revision_tenant ON skill_revision (tenant_id, employee_id, skill_id);

CREATE TABLE skill_test_run_034 (
    id          TEXT PRIMARY KEY,
    employee_id TEXT NOT NULL,
    skill_id    TEXT NOT NULL,
    input       TEXT NOT NULL DEFAULT '',
    output      TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'completed',
    error       TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    created_by  TEXT NOT NULL DEFAULT 'admin',
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    tenant_id   TEXT NOT NULL DEFAULT 'default'
);
INSERT INTO skill_test_run_034
    (id, employee_id, skill_id, input, output, status, error, duration_ms,
     created_by, created_at, tenant_id)
SELECT id, employee_id, skill_id, input, output, status, error, duration_ms,
       created_by, created_at, 'default'
FROM skill_test_run;
DROP TABLE skill_test_run;
ALTER TABLE skill_test_run_034 RENAME TO skill_test_run;
CREATE INDEX IF NOT EXISTS idx_skill_test_run_skill
    ON skill_test_run (employee_id, skill_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_skill_test_run_tenant
    ON skill_test_run (tenant_id, employee_id, skill_id, created_at DESC);

CREATE TABLE skill_dependency_034 (
    id                   TEXT PRIMARY KEY,
    employee_id          TEXT NOT NULL,
    skill_id             TEXT NOT NULL,
    depends_on_skill_id  TEXT NOT NULL,
    created_at           TEXT NOT NULL DEFAULT (datetime('now')),
    tenant_id            TEXT NOT NULL DEFAULT 'default',
    UNIQUE (tenant_id, employee_id, skill_id, depends_on_skill_id)
);
INSERT INTO skill_dependency_034
    (id, employee_id, skill_id, depends_on_skill_id, created_at, tenant_id)
SELECT id, employee_id, skill_id, depends_on_skill_id, created_at, 'default'
FROM skill_dependency;
DROP TABLE skill_dependency;
ALTER TABLE skill_dependency_034 RENAME TO skill_dependency;
CREATE INDEX IF NOT EXISTS idx_skill_dependency_skill
    ON skill_dependency (employee_id, skill_id);
CREATE INDEX IF NOT EXISTS idx_skill_dependency_tenant
    ON skill_dependency (tenant_id, employee_id, skill_id);

CREATE TABLE skill_user_override_034 (
    id          TEXT PRIMARY KEY,
    employee_id TEXT NOT NULL,
    skill_id    TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    enabled     INTEGER,
    instruction TEXT,
    updated_by  TEXT NOT NULL DEFAULT 'admin',
    updated_at  TEXT NOT NULL DEFAULT (datetime('now')),
    tenant_id   TEXT NOT NULL DEFAULT 'default',
    UNIQUE (tenant_id, employee_id, skill_id, user_id)
);
INSERT INTO skill_user_override_034
    (id, employee_id, skill_id, user_id, enabled, instruction, updated_by, updated_at, tenant_id)
SELECT id, employee_id, skill_id, user_id, enabled, instruction, updated_by, updated_at, 'default'
FROM skill_user_override;
DROP TABLE skill_user_override;
ALTER TABLE skill_user_override_034 RENAME TO skill_user_override;
CREATE INDEX IF NOT EXISTS idx_skill_user_override_user
    ON skill_user_override (employee_id, user_id);
CREATE INDEX IF NOT EXISTS idx_skill_user_override_tenant
    ON skill_user_override (tenant_id, employee_id, user_id);

CREATE TABLE skill_generation_034 (
    id           TEXT PRIMARY KEY,
    employee_id  TEXT NOT NULL,
    source_text  TEXT NOT NULL,
    name         TEXT NOT NULL DEFAULT '',
    description  TEXT NOT NULL DEFAULT '',
    instruction  TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'draft',
    error        TEXT NOT NULL DEFAULT '',
    skill_id     TEXT,
    created_by   TEXT NOT NULL DEFAULT 'admin',
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    reviewed_by  TEXT,
    reviewed_at  TEXT,
    tenant_id    TEXT NOT NULL DEFAULT 'default'
);
INSERT INTO skill_generation_034
    (id, employee_id, source_text, name, description, instruction, status, error,
     skill_id, created_by, created_at, reviewed_by, reviewed_at, tenant_id)
SELECT id, employee_id, source_text, name, description, instruction, status, error,
       skill_id, created_by, created_at, reviewed_by, reviewed_at, 'default'
FROM skill_generation;
DROP TABLE skill_generation;
ALTER TABLE skill_generation_034 RENAME TO skill_generation;
CREATE INDEX IF NOT EXISTS idx_skill_generation_employee
    ON skill_generation (employee_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_skill_generation_tenant
    ON skill_generation (tenant_id, employee_id, created_at DESC);

-- 向量表：旧 PK(collection,id) 必须替换为 (tenant,collection,id)，
-- 否则新代码 ON CONFLICT(tenant_id,collection,id) 无法匹配。
CREATE TABLE knowledge_vector_034 (
    collection TEXT NOT NULL,
    id TEXT NOT NULL,
    vector TEXT NOT NULL,
    payload TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    PRIMARY KEY (tenant_id, collection, id)
);
INSERT INTO knowledge_vector_034
    (collection, id, vector, payload, updated_at, tenant_id)
SELECT collection, id, vector, payload, updated_at, 'default'
FROM knowledge_vector;
DROP TABLE knowledge_vector;
ALTER TABLE knowledge_vector_034 RENAME TO knowledge_vector;
CREATE INDEX IF NOT EXISTS idx_knowledge_vector_collection
    ON knowledge_vector(collection);

-- 记忆三区：主键加入 tenant。
CREATE TABLE memory_official_034 (
    employee_id TEXT NOT NULL, subject_id TEXT NOT NULL DEFAULT '', key TEXT NOT NULL,
    value TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    tenant_id TEXT NOT NULL DEFAULT 'default',
    PRIMARY KEY (tenant_id, employee_id, subject_id, key)
);
INSERT INTO memory_official_034 (employee_id, subject_id, key, value, updated_at, tenant_id)
SELECT employee_id, subject_id, key, value, updated_at, 'default' FROM memory_official;
DROP TABLE memory_official;
ALTER TABLE memory_official_034 RENAME TO memory_official;

CREATE TABLE memory_learned_034 (
    employee_id TEXT NOT NULL, subject_id TEXT NOT NULL DEFAULT '', key TEXT NOT NULL,
    value TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    tenant_id TEXT NOT NULL DEFAULT 'default',
    PRIMARY KEY (tenant_id, employee_id, subject_id, key)
);
INSERT INTO memory_learned_034 (employee_id, subject_id, key, value, updated_at, tenant_id)
SELECT employee_id, subject_id, key, value, updated_at, 'default' FROM memory_learned;
DROP TABLE memory_learned;
ALTER TABLE memory_learned_034 RENAME TO memory_learned;

CREATE TABLE memory_user_034 (
    employee_id TEXT NOT NULL, subject_id TEXT NOT NULL DEFAULT '', key TEXT NOT NULL,
    value TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    tenant_id TEXT NOT NULL DEFAULT 'default',
    PRIMARY KEY (tenant_id, employee_id, subject_id, key)
);
INSERT INTO memory_user_034 (employee_id, subject_id, key, value, updated_at, tenant_id)
SELECT employee_id, subject_id, key, value, updated_at, 'default' FROM memory_user;
DROP TABLE memory_user;
ALTER TABLE memory_user_034 RENAME TO memory_user;

-- 定时任务：员工外键改为逻辑关联（应用层按 tenant+id 校验），其余列原样保留。
CREATE TABLE schedule_034 (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    project_id    TEXT NOT NULL,
    employee_id   TEXT,
    prompt        TEXT NOT NULL,
    cron          TEXT NOT NULL,
    timezone      TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    enabled       INTEGER NOT NULL DEFAULT 1,
    session_id    TEXT,
    next_run_at   TEXT,
    last_run_at   TEXT,
    last_status   TEXT,
    last_error    TEXT,
    created_by    TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    tenant_id     TEXT NOT NULL DEFAULT 'default'
);
INSERT INTO schedule_034
    (id, name, project_id, employee_id, prompt, cron, timezone, enabled, session_id,
     next_run_at, last_run_at, last_status, last_error, created_by, created_at, updated_at, tenant_id)
SELECT id, name, project_id, employee_id, prompt, cron, timezone, enabled, session_id,
       next_run_at, last_run_at, last_status, last_error, created_by, created_at, updated_at, 'default'
FROM schedule;
DROP TABLE schedule;
ALTER TABLE schedule_034 RENAME TO schedule;
CREATE INDEX IF NOT EXISTS idx_schedule_due ON schedule(enabled, next_run_at);
CREATE INDEX IF NOT EXISTS idx_schedule_tenant_due ON schedule(tenant_id, enabled, next_run_at);
CREATE INDEX IF NOT EXISTS idx_schedule_run_schedule ON schedule_run(schedule_id, started_at);
CREATE INDEX IF NOT EXISTS idx_schedule_run_tenant ON schedule_run(tenant_id, schedule_id, started_at);

-- 用户与外部身份。
CREATE TABLE app_user_034 (
    id TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    dept TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    PRIMARY KEY (tenant_id, id)
);
INSERT INTO app_user_034 (id, display_name, dept, status, created_at, updated_at, tenant_id)
SELECT id, display_name, dept, status, created_at, updated_at, 'default' FROM app_user;
DROP TABLE app_user;
ALTER TABLE app_user_034 RENAME TO app_user;

CREATE TABLE channel_identity_034 (
    channel TEXT NOT NULL,
    external_user_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    PRIMARY KEY (tenant_id, channel, external_user_id)
);
INSERT INTO channel_identity_034
    (channel, external_user_id, user_id, display_name, created_at, updated_at, tenant_id)
SELECT channel, external_user_id, user_id, display_name, created_at, updated_at, 'default'
FROM channel_identity;
DROP TABLE channel_identity;
ALTER TABLE channel_identity_034 RENAME TO channel_identity;
CREATE INDEX IF NOT EXISTS idx_channel_identity_user ON channel_identity(user_id);
CREATE INDEX IF NOT EXISTS idx_channel_identity_tenant_user
    ON channel_identity(tenant_id, user_id);

-- 其他带全局自然键的业务/配置表。
CREATE TABLE pack_instance_034 (
    id TEXT NOT NULL,
    version TEXT NOT NULL,
    checksum TEXT NOT NULL,
    imported_at TEXT NOT NULL DEFAULT (datetime('now')),
    factory_test TEXT,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    PRIMARY KEY (tenant_id, id, version)
);
DROP INDEX IF EXISTS uq_pack_instance_legacy;
INSERT INTO pack_instance_034 (id, version, checksum, imported_at, factory_test, tenant_id)
SELECT id, version, checksum, imported_at, factory_test, 'default' FROM pack_instance;
DROP TABLE pack_instance;
ALTER TABLE pack_instance_034 RENAME TO pack_instance;

CREATE TABLE permission_acl_034 (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject TEXT NOT NULL,
    resource TEXT NOT NULL,
    rows TEXT,
    fields TEXT,
    effect TEXT NOT NULL CHECK (effect IN ('allow', 'deny')),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    tenant_id TEXT NOT NULL DEFAULT 'default',
    UNIQUE (tenant_id, subject, resource)
);
INSERT INTO permission_acl_034 (id, subject, resource, rows, fields, effect, created_at, tenant_id)
SELECT id, subject, resource, rows, fields, effect, created_at, 'default' FROM permission_acl;
DROP TABLE permission_acl;
ALTER TABLE permission_acl_034 RENAME TO permission_acl;
CREATE INDEX IF NOT EXISTS idx_acl_subject ON permission_acl(subject);
CREATE INDEX IF NOT EXISTS idx_acl_tenant_subject ON permission_acl(tenant_id, subject);

CREATE TABLE channel_config_034 (
    channel_name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0,
    credentials TEXT,
    extra TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    tenant_id TEXT NOT NULL DEFAULT 'default',
    PRIMARY KEY (tenant_id, channel_name)
);
DROP INDEX IF EXISTS uq_channel_config_legacy;
INSERT INTO channel_config_034 (channel_name, enabled, credentials, extra, updated_at, tenant_id)
SELECT channel_name, enabled, credentials, extra, updated_at, 'default' FROM channel_config;
DROP TABLE channel_config;
ALTER TABLE channel_config_034 RENAME TO channel_config;

CREATE TABLE connector_config_034 (
    server_name TEXT NOT NULL,
    type TEXT NOT NULL,
    endpoints TEXT NOT NULL DEFAULT '[]',
    mode TEXT NOT NULL DEFAULT 'read-only',
    enabled INTEGER NOT NULL DEFAULT 1,
    extra TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    tenant_id TEXT NOT NULL DEFAULT 'default',
    PRIMARY KEY (tenant_id, server_name)
);
DROP INDEX IF EXISTS uq_connector_config_legacy;
INSERT INTO connector_config_034 (server_name, type, endpoints, mode, enabled, extra, updated_at, tenant_id)
SELECT server_name, type, endpoints, mode, enabled, extra, updated_at, 'default' FROM connector_config;
DROP TABLE connector_config;
ALTER TABLE connector_config_034 RENAME TO connector_config;

CREATE TABLE mcp_connector_034 (
    name TEXT NOT NULL,
    command TEXT NOT NULL,
    args_json TEXT NOT NULL DEFAULT '[]',
    env_cipher TEXT,
    cwd TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    timeout_seconds REAL NOT NULL DEFAULT 30,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    tenant_id TEXT NOT NULL DEFAULT 'default',
    PRIMARY KEY (tenant_id, name)
);
DROP INDEX IF EXISTS uq_mcp_connector_legacy;
INSERT INTO mcp_connector_034
    (name, command, args_json, env_cipher, cwd, enabled, timeout_seconds,
     created_at, updated_at, tenant_id)
SELECT name, command, args_json, env_cipher, cwd, enabled, timeout_seconds,
       created_at, updated_at, 'default'
FROM mcp_connector;
DROP TABLE mcp_connector;
ALTER TABLE mcp_connector_034 RENAME TO mcp_connector;

CREATE TABLE llm_provider_034 (
    id TEXT NOT NULL,
    name TEXT NOT NULL,
    template_id TEXT NOT NULL,
    protocol TEXT NOT NULL DEFAULT 'openai_compatible',
    base_url TEXT NOT NULL,
    api_key_cipher TEXT,
    models_json TEXT NOT NULL DEFAULT '[]',
    default_model TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    is_default INTEGER NOT NULL DEFAULT 0,
    extra_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    tenant_id TEXT NOT NULL DEFAULT 'default',
    PRIMARY KEY (tenant_id, id)
);
INSERT INTO llm_provider_034
    (id, name, template_id, protocol, base_url, api_key_cipher, models_json,
     default_model, enabled, is_default, extra_json, created_at, updated_at, tenant_id)
SELECT id, name, template_id, protocol, base_url, api_key_cipher, models_json,
       default_model, enabled, is_default, extra_json, created_at, updated_at, 'default'
FROM llm_provider;
DROP TABLE llm_provider;
ALTER TABLE llm_provider_034 RENAME TO llm_provider;
CREATE UNIQUE INDEX IF NOT EXISTS uq_llm_provider_default
    ON llm_provider (tenant_id) WHERE is_default;

-- 通用租户索引（已在上方建的复合索引不重复）。
CREATE INDEX IF NOT EXISTS idx_project_file_version_tenant
    ON project_file_version (tenant_id, project_id, path, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_team_run_tenant_project
    ON team_run (tenant_id, project_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_team_task_tenant_run ON team_task (tenant_id, run_id, position);
CREATE INDEX IF NOT EXISTS idx_project_team_tenant ON project_team (tenant_id, project_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_document_tenant
    ON knowledge_document (tenant_id, employee_id, created_at);
CREATE INDEX IF NOT EXISTS idx_knowledge_vector_tenant
    ON knowledge_vector (tenant_id, collection);
CREATE INDEX IF NOT EXISTS idx_channel_account_tenant
    ON channel_account (tenant_id, channel_name, enabled);

UPDATE employee SET tenant_id='default' WHERE tenant_id IS NULL OR tenant_id='';
UPDATE session SET tenant_id='default' WHERE tenant_id IS NULL OR tenant_id='';
UPDATE project SET tenant_id='default' WHERE tenant_id IS NULL OR tenant_id='';
UPDATE skill SET tenant_id='default' WHERE tenant_id IS NULL OR tenant_id='';

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('034');
COMMIT;
PRAGMA legacy_alter_table=OFF;
PRAGMA foreign_keys=ON;
