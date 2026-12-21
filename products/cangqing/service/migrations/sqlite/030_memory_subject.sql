-- 030_memory_subject.sql — 长期记忆主体维度（SQLite 需重建表改主键）
BEGIN;

CREATE TABLE memory_official_new (
    employee_id  TEXT NOT NULL,
    subject_id   TEXT NOT NULL DEFAULT '',
    key          TEXT NOT NULL,
    value        TEXT NOT NULL DEFAULT '{}',
    updated_at   TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (employee_id, subject_id, key)
);
INSERT INTO memory_official_new (employee_id, subject_id, key, value, updated_at)
    SELECT employee_id, employee_id, key, value, updated_at FROM memory_official;
DROP TABLE memory_official;
ALTER TABLE memory_official_new RENAME TO memory_official;

CREATE TABLE memory_learned_new (
    employee_id  TEXT NOT NULL,
    subject_id   TEXT NOT NULL DEFAULT '',
    key          TEXT NOT NULL,
    value        TEXT NOT NULL DEFAULT '{}',
    updated_at   TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (employee_id, subject_id, key)
);
INSERT INTO memory_learned_new (employee_id, subject_id, key, value, updated_at)
    SELECT employee_id, employee_id, key, value, updated_at FROM memory_learned;
DROP TABLE memory_learned;
ALTER TABLE memory_learned_new RENAME TO memory_learned;

CREATE TABLE memory_user_new (
    employee_id  TEXT NOT NULL,
    subject_id   TEXT NOT NULL DEFAULT '',
    key          TEXT NOT NULL,
    value        TEXT NOT NULL DEFAULT '{}',
    updated_at   TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (employee_id, subject_id, key)
);
INSERT INTO memory_user_new (employee_id, subject_id, key, value, updated_at)
    SELECT employee_id, employee_id, key, value, updated_at FROM memory_user;
DROP TABLE memory_user;
ALTER TABLE memory_user_new RENAME TO memory_user;

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('030');

COMMIT;
