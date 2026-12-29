-- =====================================================================
-- 072_consumer_workspace_execution.sql — B2 消费端个人工作区与执行归属
-- 知题 AI 三端联合开发 W1（02 号文档 B2：consumer_workspace_execution）。
-- 范围：project/session owner 隔离与两阶段删除字段、回收站、输出文件
-- 软删除；agent_version/快照/Run 绑定（T-09）；cleanup_job 通用清理任务
-- （T-13/T-04 基础，仅清理消费端数据，不触达 Core）。
-- =====================================================================

BEGIN;

-- --------------------------------------------------------------- project
ALTER TABLE project ADD COLUMN IF NOT EXISTS owner_user_id TEXT NOT NULL DEFAULT '';
ALTER TABLE project ADD COLUMN IF NOT EXISTS project_kind TEXT NOT NULL DEFAULT 'standard';
ALTER TABLE project ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;
ALTER TABLE project ADD COLUMN IF NOT EXISTS purge_at TIMESTAMPTZ;
ALTER TABLE project ADD COLUMN IF NOT EXISTS delete_requested_by TEXT NOT NULL DEFAULT '';
ALTER TABLE project ADD COLUMN IF NOT EXISTS delete_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE project ADD COLUMN IF NOT EXISTS delete_job_id TEXT NOT NULL DEFAULT '';

-- 默认项目：每用户最多一个（T-12；部分唯一索引，PG/SQLite 双支持）
CREATE UNIQUE INDEX IF NOT EXISTS uq_project_default_owner
    ON project (tenant_id, owner_user_id) WHERE project_kind = 'default';
CREATE INDEX IF NOT EXISTS idx_project_owner_user ON project (tenant_id, owner_user_id);

-- --------------------------------------------------------------- session
ALTER TABLE session ADD COLUMN IF NOT EXISTS owner_user_id TEXT NOT NULL DEFAULT '';
ALTER TABLE session ADD COLUMN IF NOT EXISTS agent_version_id TEXT;
ALTER TABLE session ADD COLUMN IF NOT EXISTS client_type TEXT NOT NULL DEFAULT '';
ALTER TABLE session ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_session_owner_user ON session (tenant_id, owner_user_id);

-- ------------------------------------------------------- session_message
ALTER TABLE session_message ADD COLUMN IF NOT EXISTS run_id TEXT;

-- ---------------------------------------------------- artifact_change_set
ALTER TABLE artifact_change_set ADD COLUMN IF NOT EXISTS run_id TEXT;

-- ----------------------------------------------------------- project_file
-- 回收站软删除（消费端删除文件先入回收站，到期由 cleanup_job 物理清理）
ALTER TABLE project_file ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;
ALTER TABLE project_file ADD COLUMN IF NOT EXISTS deleted_by TEXT NOT NULL DEFAULT '';

-- ------------------------------------------------------ T-09 版本与快照
CREATE TABLE IF NOT EXISTS agent_version (
    id            TEXT PRIMARY KEY,
    tenant_id     TEXT NOT NULL DEFAULT 'default',
    employee_id   TEXT NOT NULL,
    version_no    INTEGER NOT NULL DEFAULT 1,
    snapshot_hash TEXT NOT NULL DEFAULT '',
    config_hash   TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'active',
    created_by    TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_version_snapshot
    ON agent_version (tenant_id, employee_id, snapshot_hash);
CREATE INDEX IF NOT EXISTS idx_agent_version_employee
    ON agent_version (tenant_id, employee_id, version_no);

CREATE TABLE IF NOT EXISTS agent_snapshot_content (
    snapshot_hash TEXT PRIMARY KEY,
    content       TEXT NOT NULL,
    byte_size     INTEGER NOT NULL DEFAULT 0,
    created_at    TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_execution_snapshot (
    id               TEXT PRIMARY KEY,
    tenant_id        TEXT NOT NULL DEFAULT 'default',
    run_id           TEXT NOT NULL,
    agent_version_id TEXT NOT NULL,
    snapshot_hash    TEXT NOT NULL DEFAULT '',
    created_at       TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_exec_snapshot_run
    ON agent_execution_snapshot (tenant_id, run_id);

CREATE TABLE IF NOT EXISTS agent_run_binding (
    id               TEXT PRIMARY KEY,
    tenant_id        TEXT NOT NULL DEFAULT 'default',
    run_id           TEXT NOT NULL,
    user_id          TEXT NOT NULL DEFAULT '',
    session_id       TEXT NOT NULL DEFAULT '',
    project_id       TEXT NOT NULL DEFAULT '',
    employee_id      TEXT NOT NULL DEFAULT '',
    agent_version_id TEXT NOT NULL DEFAULT '',
    snapshot_id      TEXT NOT NULL DEFAULT '',
    client_type      TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'active',
    created_at       TIMESTAMPTZ NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_run_binding_run
    ON agent_run_binding (tenant_id, run_id);

-- ------------------------------------------------- cleanup_job（T-13/T-04）
CREATE TABLE IF NOT EXISTS cleanup_job (
    id               TEXT PRIMARY KEY,
    tenant_id        TEXT NOT NULL DEFAULT 'default',
    job_type         TEXT NOT NULL,            -- project_purge | session_purge | file_purge
    biz_key          TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'pending', -- pending|running|succeeded|failed|cancelled
    run_at           TIMESTAMPTZ,
    attempts         INTEGER NOT NULL DEFAULT 0,
    max_attempts     INTEGER NOT NULL DEFAULT 5,
    last_error       TEXT NOT NULL DEFAULT '',
    lease_owner      TEXT NOT NULL DEFAULT '',
    lease_expires_at TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL,
    updated_at       TIMESTAMPTZ NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_cleanup_job_biz
    ON cleanup_job (tenant_id, job_type, biz_key);
CREATE INDEX IF NOT EXISTS idx_cleanup_job_due
    ON cleanup_job (tenant_id, status, run_at);

CREATE TABLE IF NOT EXISTS cleanup_job_step (
    id          TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL DEFAULT 'default',
    job_id      TEXT NOT NULL,
    step_no     INTEGER NOT NULL,
    name        TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending', -- pending|running|succeeded|failed
    detail      TEXT NOT NULL DEFAULT '',
    started_at  TIMESTAMPTZ,
    finished_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_cleanup_job_step_job
    ON cleanup_job_step (tenant_id, job_id, step_no);

-- ------------------------------------------------------ recycle_entry 回收站
CREATE TABLE IF NOT EXISTS recycle_entry (
    id            TEXT PRIMARY KEY,
    tenant_id     TEXT NOT NULL DEFAULT 'default',
    owner_user_id TEXT NOT NULL,
    entry_type    TEXT NOT NULL,               -- project | session | file
    ref_id        TEXT NOT NULL,
    project_id    TEXT NOT NULL DEFAULT '',
    title         TEXT NOT NULL DEFAULT '',
    meta          TEXT NOT NULL DEFAULT '{}',
    deleted_at    TIMESTAMPTZ NOT NULL,
    purge_at      TIMESTAMPTZ NOT NULL,
    restored_at   TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_recycle_entry_owner
    ON recycle_entry (tenant_id, owner_user_id, entry_type, deleted_at);
CREATE INDEX IF NOT EXISTS idx_recycle_entry_due
    ON recycle_entry (tenant_id, entry_type, purge_at);

INSERT INTO schema_migrations (version) VALUES ('072')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
