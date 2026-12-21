-- 041_skill_local_trusted.sql — 技能本地可信执行（docs/43）
BEGIN;

ALTER TABLE skill ADD COLUMN IF NOT EXISTS skill_dir TEXT NOT NULL DEFAULT '';
ALTER TABLE skill ADD COLUMN IF NOT EXISTS entrypoint TEXT NOT NULL DEFAULT '';
ALTER TABLE skill ADD COLUMN IF NOT EXISTS requirements TEXT NOT NULL DEFAULT '';
ALTER TABLE skill ADD COLUMN IF NOT EXISTS trust_level TEXT NOT NULL DEFAULT 'local-trusted';
ALTER TABLE skill ADD COLUMN IF NOT EXISTS install_status TEXT NOT NULL DEFAULT 'pending';
ALTER TABLE skill ADD COLUMN IF NOT EXISTS installed_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS skill_run_log (
    id            TEXT PRIMARY KEY,
    tenant_id     TEXT NOT NULL DEFAULT 'default',
    employee_id   TEXT NOT NULL,
    skill_id      TEXT NOT NULL REFERENCES skill(id),
    session_id    TEXT,
    entrypoint    TEXT NOT NULL DEFAULT '',
    args          TEXT NOT NULL DEFAULT '[]',
    exit_code     INTEGER,
    duration_ms   INTEGER NOT NULL DEFAULT 0,
    stdout_tail   TEXT NOT NULL DEFAULT '',
    stderr_tail   TEXT NOT NULL DEFAULT '',
    output_files  TEXT NOT NULL DEFAULT '[]',
    status        TEXT NOT NULL DEFAULT 'completed',
    error         TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, employee_id) REFERENCES employee(tenant_id, id)
);

CREATE INDEX IF NOT EXISTS idx_skill_run_log_skill
    ON skill_run_log (tenant_id, employee_id, skill_id, created_at DESC);

INSERT INTO schema_migrations (version) VALUES ('041')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
