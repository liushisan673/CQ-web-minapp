-- 034_tenant_wave1.sql — 租户 Wave1/2（PostgreSQL）
-- default 是旧数据兼容键；不转换为 UUID。
BEGIN;

ALTER TABLE employee ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE session ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE project ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE project_file ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE project_file_version ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE project_member ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE session_message ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE team_run ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE team_task ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE team_handoff ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE project_team ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE knowledge_document ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE knowledge_vector ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE skill ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE skill_revision ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE skill_test_run ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE skill_dependency ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE skill_user_override ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE skill_generation ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE memory_official ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE memory_learned ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE memory_user ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE schedule ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE schedule_run ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE channel_config ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE channel_account ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE channel_identity ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE app_user ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE connector_config ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE mcp_connector ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE permission_acl ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE pack_instance ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE llm_provider ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';

-- 清理旧的 employee 单值外键，随后由应用层和少量复合外键保证租户一致。
DO $$
DECLARE r RECORD;
BEGIN
    FOR r IN
        SELECT conname, conrelid::regclass AS table_name
        FROM pg_constraint
        WHERE contype = 'f' AND confrelid = 'employee'::regclass
    LOOP
        EXECUTE format('ALTER TABLE %s DROP CONSTRAINT IF EXISTS %I', r.table_name, r.conname);
    END LOOP;
END $$;

ALTER TABLE employee DROP CONSTRAINT IF EXISTS employee_pkey;
ALTER TABLE employee ADD CONSTRAINT employee_pkey PRIMARY KEY (tenant_id, id);

-- session_message 的外键依赖旧 session_pkey；先显式删除并在其后恢复。
ALTER TABLE session_message DROP CONSTRAINT IF EXISTS session_message_session_id_fkey;
ALTER TABLE session DROP CONSTRAINT IF EXISTS session_channel_chat_id_user_id_employee_id_key;
ALTER TABLE session DROP CONSTRAINT IF EXISTS session_pkey;
ALTER TABLE session ADD CONSTRAINT session_pkey PRIMARY KEY (id);
ALTER TABLE session ADD CONSTRAINT session_tenant_chat_uq
    UNIQUE (tenant_id, channel, chat_id, user_id, employee_id);
ALTER TABLE session ADD CONSTRAINT session_employee_tenant_fkey
    FOREIGN KEY (tenant_id, employee_id) REFERENCES employee(tenant_id, id);
ALTER TABLE session_message ADD CONSTRAINT session_message_session_id_fkey
    FOREIGN KEY (session_id) REFERENCES session(id);

ALTER TABLE project ADD CONSTRAINT project_employee_tenant_fkey
    FOREIGN KEY (tenant_id, employee_id) REFERENCES employee(tenant_id, id);
ALTER TABLE skill DROP CONSTRAINT IF EXISTS skill_employee_id_name_scope_key;
ALTER TABLE skill ADD CONSTRAINT skill_tenant_employee_name_scope_uq
    UNIQUE (tenant_id, employee_id, name, scope);
ALTER TABLE skill ADD CONSTRAINT skill_employee_tenant_fkey
    FOREIGN KEY (tenant_id, employee_id) REFERENCES employee(tenant_id, id);

ALTER TABLE project_member DROP CONSTRAINT IF EXISTS project_member_pkey;
ALTER TABLE project_member ADD CONSTRAINT project_member_pkey
    PRIMARY KEY (tenant_id, project_id, user_id);

ALTER TABLE project_team DROP CONSTRAINT IF EXISTS project_team_pkey;
ALTER TABLE project_team ADD CONSTRAINT project_team_pkey
    PRIMARY KEY (tenant_id, project_id, employee_id);

ALTER TABLE project_file DROP CONSTRAINT IF EXISTS project_file_project_id_path_key;
ALTER TABLE project_file ADD CONSTRAINT project_file_tenant_project_path_uq
    UNIQUE (tenant_id, project_id, path);

ALTER TABLE skill_dependency DROP CONSTRAINT IF EXISTS skill_dependency_employee_id_skill_id_depends_on_skill_id_key;
ALTER TABLE skill_dependency ADD CONSTRAINT skill_dependency_tenant_uq
    UNIQUE (tenant_id, employee_id, skill_id, depends_on_skill_id);
ALTER TABLE skill_user_override DROP CONSTRAINT IF EXISTS skill_user_override_employee_id_skill_id_user_id_key;
ALTER TABLE skill_user_override ADD CONSTRAINT skill_user_override_tenant_uq
    UNIQUE (tenant_id, employee_id, skill_id, user_id);

ALTER TABLE memory_official DROP CONSTRAINT IF EXISTS memory_official_pkey;
ALTER TABLE memory_official ADD CONSTRAINT memory_official_pkey
    PRIMARY KEY (tenant_id, employee_id, subject_id, key);
ALTER TABLE memory_learned DROP CONSTRAINT IF EXISTS memory_learned_pkey;
ALTER TABLE memory_learned ADD CONSTRAINT memory_learned_pkey
    PRIMARY KEY (tenant_id, employee_id, subject_id, key);
ALTER TABLE memory_user DROP CONSTRAINT IF EXISTS memory_user_pkey;
ALTER TABLE memory_user ADD CONSTRAINT memory_user_pkey
    PRIMARY KEY (tenant_id, employee_id, subject_id, key);

ALTER TABLE app_user DROP CONSTRAINT IF EXISTS app_user_pkey;
ALTER TABLE app_user ADD CONSTRAINT app_user_pkey PRIMARY KEY (tenant_id, id);
ALTER TABLE channel_identity DROP CONSTRAINT IF EXISTS channel_identity_pkey;
ALTER TABLE channel_identity ADD CONSTRAINT channel_identity_pkey
    PRIMARY KEY (tenant_id, channel, external_user_id);

ALTER TABLE pack_instance DROP CONSTRAINT IF EXISTS pack_instance_pkey;
ALTER TABLE pack_instance ADD CONSTRAINT pack_instance_pkey
    PRIMARY KEY (tenant_id, id, version);
ALTER TABLE permission_acl DROP CONSTRAINT IF EXISTS permission_acl_subject_resource_key;
ALTER TABLE permission_acl ADD CONSTRAINT permission_acl_tenant_subject_resource_uq
    UNIQUE (tenant_id, subject, resource);
ALTER TABLE channel_config DROP CONSTRAINT IF EXISTS channel_config_pkey;
ALTER TABLE channel_config ADD CONSTRAINT channel_config_pkey
    PRIMARY KEY (tenant_id, channel_name);
ALTER TABLE connector_config DROP CONSTRAINT IF EXISTS connector_config_pkey;
ALTER TABLE connector_config ADD CONSTRAINT connector_config_pkey
    PRIMARY KEY (tenant_id, server_name);
ALTER TABLE mcp_connector DROP CONSTRAINT IF EXISTS mcp_connector_pkey;
ALTER TABLE mcp_connector ADD CONSTRAINT mcp_connector_pkey
    PRIMARY KEY (tenant_id, name);
ALTER TABLE llm_provider DROP CONSTRAINT IF EXISTS llm_provider_pkey;
ALTER TABLE llm_provider ADD CONSTRAINT llm_provider_pkey PRIMARY KEY (tenant_id, id);
DROP INDEX IF EXISTS uq_llm_provider_default;
CREATE UNIQUE INDEX IF NOT EXISTS uq_llm_provider_default
    ON llm_provider (tenant_id) WHERE is_default;

ALTER TABLE knowledge_vector DROP CONSTRAINT IF EXISTS knowledge_vector_pkey;
ALTER TABLE knowledge_vector ADD CONSTRAINT knowledge_vector_pkey
    PRIMARY KEY (tenant_id, collection, id);

CREATE INDEX IF NOT EXISTS idx_session_tenant_project ON session (tenant_id, project_id);
CREATE INDEX IF NOT EXISTS idx_project_tenant ON project (tenant_id, status, updated_at);
CREATE INDEX IF NOT EXISTS idx_project_file_tenant ON project_file (tenant_id, project_id, path);
CREATE INDEX IF NOT EXISTS idx_project_file_version_tenant
    ON project_file_version (tenant_id, project_id, path, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_session_message_tenant
    ON session_message (tenant_id, session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_team_run_tenant_project
    ON team_run (tenant_id, project_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_team_task_tenant_run ON team_task (tenant_id, run_id, position);
CREATE INDEX IF NOT EXISTS idx_project_team_tenant ON project_team (tenant_id, project_id);
CREATE INDEX IF NOT EXISTS idx_knowledge_document_tenant
    ON knowledge_document (tenant_id, employee_id, created_at);
CREATE INDEX IF NOT EXISTS idx_knowledge_vector_tenant
    ON knowledge_vector (tenant_id, collection);
CREATE INDEX IF NOT EXISTS idx_skill_tenant_employee ON skill (tenant_id, employee_id, enabled);
CREATE INDEX IF NOT EXISTS idx_skill_revision_tenant
    ON skill_revision (tenant_id, employee_id, skill_id);
CREATE INDEX IF NOT EXISTS idx_skill_test_run_tenant
    ON skill_test_run (tenant_id, employee_id, skill_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_skill_dependency_tenant
    ON skill_dependency (tenant_id, employee_id, skill_id);
CREATE INDEX IF NOT EXISTS idx_skill_user_override_tenant
    ON skill_user_override (tenant_id, employee_id, user_id);
CREATE INDEX IF NOT EXISTS idx_skill_generation_tenant
    ON skill_generation (tenant_id, employee_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_schedule_tenant_due ON schedule (tenant_id, enabled, next_run_at);
CREATE INDEX IF NOT EXISTS idx_schedule_run_tenant
    ON schedule_run (tenant_id, schedule_id, started_at);
CREATE INDEX IF NOT EXISTS idx_channel_account_tenant
    ON channel_account (tenant_id, channel_name, enabled);
CREATE INDEX IF NOT EXISTS idx_channel_identity_tenant_user
    ON channel_identity (tenant_id, user_id);
CREATE INDEX IF NOT EXISTS idx_acl_tenant_subject ON permission_acl (tenant_id, subject);

INSERT INTO schema_migrations (version) VALUES ('034')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
