-- 080_o5_knowledge_scenes.sql — O5 knowledge scene and binding metadata (PostgreSQL)
BEGIN;
CREATE TABLE IF NOT EXISTS o5_knowledge_scene (
  scene_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'draft',
  created_by TEXT NOT NULL DEFAULT '', created_at TIMESTAMPTZ NOT NULL, updated_at TIMESTAMPTZ NOT NULL,
  CONSTRAINT uq_o5_scene_tenant_name UNIQUE (tenant_id, name)
);
CREATE INDEX IF NOT EXISTS idx_o5_scene_tenant_status ON o5_knowledge_scene(tenant_id,status,updated_at);
CREATE TABLE IF NOT EXISTS o5_knowledge_base (
  knowledge_base_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '', storage_scope TEXT NOT NULL DEFAULT 'employee_legacy',
  owner_employee_id TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'active',
  created_by TEXT NOT NULL DEFAULT '', created_at TIMESTAMPTZ NOT NULL, updated_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_o5_kb_tenant_status ON o5_knowledge_base(tenant_id,status,updated_at);
CREATE TABLE IF NOT EXISTS o5_scene_knowledge_base (
  tenant_id TEXT NOT NULL, scene_id TEXT NOT NULL, knowledge_base_id TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL, PRIMARY KEY(tenant_id,scene_id,knowledge_base_id)
);
CREATE INDEX IF NOT EXISTS idx_o5_scene_kb_base ON o5_scene_knowledge_base(tenant_id,knowledge_base_id);
CREATE TABLE IF NOT EXISTS o5_scene_agent_binding (
  tenant_id TEXT NOT NULL, scene_id TEXT NOT NULL, employee_id TEXT NOT NULL,
  knowledge_access_mode TEXT NOT NULL DEFAULT 'scene', status TEXT NOT NULL DEFAULT 'active',
  created_at TIMESTAMPTZ NOT NULL, updated_at TIMESTAMPTZ NOT NULL,
  PRIMARY KEY(tenant_id,scene_id,employee_id)
);
CREATE INDEX IF NOT EXISTS idx_o5_scene_agent_employee ON o5_scene_agent_binding(tenant_id,employee_id,status);
INSERT INTO schema_migrations(version) VALUES ('094') ON CONFLICT(version) DO NOTHING;
COMMIT;