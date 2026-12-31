-- 081_o5_knowledge_base_owner_guard.sql
BEGIN;
CREATE UNIQUE INDEX IF NOT EXISTS uq_o5_legacy_kb_owner
ON o5_knowledge_base(tenant_id, owner_employee_id)
WHERE storage_scope='employee_legacy' AND owner_employee_id <> '';
INSERT INTO schema_migrations(version) VALUES ('081') ON CONFLICT(version) DO NOTHING;
COMMIT;