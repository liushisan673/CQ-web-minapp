-- 030_memory_subject.sql — 长期记忆按主体隔离：user 区按用户、learned 区按员工
-- 旧行 subject_id 回填为 employee_id（兼容单用户时期数据）。
BEGIN;

ALTER TABLE memory_official ADD COLUMN IF NOT EXISTS subject_id TEXT NOT NULL DEFAULT '';
UPDATE memory_official SET subject_id = employee_id WHERE subject_id = '';
ALTER TABLE memory_official DROP CONSTRAINT IF EXISTS memory_official_pkey;
ALTER TABLE memory_official ADD PRIMARY KEY (employee_id, subject_id, key);

ALTER TABLE memory_learned ADD COLUMN IF NOT EXISTS subject_id TEXT NOT NULL DEFAULT '';
UPDATE memory_learned SET subject_id = employee_id WHERE subject_id = '';
ALTER TABLE memory_learned DROP CONSTRAINT IF EXISTS memory_learned_pkey;
ALTER TABLE memory_learned ADD PRIMARY KEY (employee_id, subject_id, key);

ALTER TABLE memory_user ADD COLUMN IF NOT EXISTS subject_id TEXT NOT NULL DEFAULT '';
UPDATE memory_user SET subject_id = employee_id WHERE subject_id = '';
ALTER TABLE memory_user DROP CONSTRAINT IF EXISTS memory_user_pkey;
ALTER TABLE memory_user ADD PRIMARY KEY (employee_id, subject_id, key);

INSERT INTO schema_migrations (version) VALUES ('030')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
