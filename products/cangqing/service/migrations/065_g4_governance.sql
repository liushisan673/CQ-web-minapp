-- =====================================================================
-- 065_g4_governance.sql — G4 外部技能源 / 人工审核队列 / 评测 / 可观测（PostgreSQL）
-- 外键保持宽松（不绑定 employee/session），避免审核记录随会话删除而丢失。
-- =====================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS external_skill (
    id                      TEXT PRIMARY KEY,
    tenant_id               TEXT NOT NULL DEFAULT 'default',
    provider                TEXT NOT NULL,
    external_id             TEXT NOT NULL,
    name                    TEXT NOT NULL DEFAULT '',
    description             TEXT NOT NULL DEFAULT '',
    version                 TEXT NOT NULL DEFAULT '',
    source_url              TEXT NOT NULL DEFAULT '',
    license                 TEXT NOT NULL DEFAULT '',
    checksum                TEXT NOT NULL DEFAULT '',
    signature               TEXT NOT NULL DEFAULT '',
    signature_alg           TEXT NOT NULL DEFAULT 'unsigned',
    package_bytes           INTEGER NOT NULL DEFAULT 0,
    package_path            TEXT NOT NULL DEFAULT '',
    status                  TEXT NOT NULL DEFAULT 'discovered',
    scan_result             TEXT NOT NULL DEFAULT '{}',
    installed_skill_id      TEXT NOT NULL DEFAULT '',
    installed_employee_id   TEXT NOT NULL DEFAULT '',
    review_id               TEXT NOT NULL DEFAULT '',
    created_by              TEXT NOT NULL DEFAULT '',
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS external_skill_uq
    ON external_skill (tenant_id, provider, external_id, version);
CREATE INDEX IF NOT EXISTS idx_external_skill_status
    ON external_skill (tenant_id, status, updated_at DESC);

CREATE TABLE IF NOT EXISTS human_review (
    id                   TEXT PRIMARY KEY,
    tenant_id            TEXT NOT NULL DEFAULT 'default',
    kind                 TEXT NOT NULL DEFAULT 'human_review',
    title                TEXT NOT NULL DEFAULT '',
    question             TEXT NOT NULL DEFAULT '',
    options              TEXT NOT NULL DEFAULT '[]',
    allow_other          INTEGER NOT NULL DEFAULT 1,
    multiple             INTEGER NOT NULL DEFAULT 0,
    status               TEXT NOT NULL DEFAULT 'pending',
    selected             TEXT NOT NULL DEFAULT '[]',
    custom_text          TEXT NOT NULL DEFAULT '',
    reviewer_id          TEXT NOT NULL DEFAULT '',
    comment              TEXT NOT NULL DEFAULT '',
    session_id           TEXT NOT NULL DEFAULT '',
    employee_id          TEXT NOT NULL DEFAULT '',
    run_id               TEXT NOT NULL DEFAULT '',
    source_type          TEXT NOT NULL DEFAULT '',
    source_id            TEXT NOT NULL DEFAULT '',
    source_meta          TEXT NOT NULL DEFAULT '{}',
    created_by           TEXT NOT NULL DEFAULT '',
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at           TIMESTAMPTZ,
    expires_at           TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_human_review_status
    ON human_review (tenant_id, status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_human_review_session
    ON human_review (tenant_id, session_id);

CREATE TABLE IF NOT EXISTS human_review_item (
    id           TEXT PRIMARY KEY,
    tenant_id    TEXT NOT NULL DEFAULT 'default',
    request_id   TEXT NOT NULL REFERENCES human_review(id),
    position     INTEGER NOT NULL DEFAULT 0,
    question     TEXT NOT NULL DEFAULT '',
    options      TEXT NOT NULL DEFAULT '[]',
    allow_other  INTEGER NOT NULL DEFAULT 1,
    multiple     INTEGER NOT NULL DEFAULT 0,
    answer       TEXT NOT NULL DEFAULT '{}',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_human_review_item_request
    ON human_review_item (tenant_id, request_id, position);

CREATE TABLE IF NOT EXISTS run_trace (
    id              TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL DEFAULT 'default',
    run_id          TEXT NOT NULL DEFAULT '',
    session_id      TEXT NOT NULL DEFAULT '',
    employee_id     TEXT NOT NULL DEFAULT '',
    project_id      TEXT NOT NULL DEFAULT '',
    channel         TEXT NOT NULL DEFAULT '',
    model           TEXT NOT NULL DEFAULT '',
    prompt_version  TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'running',
    started_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at        TIMESTAMPTZ,
    tokens_in       INTEGER NOT NULL DEFAULT 0,
    tokens_out      INTEGER NOT NULL DEFAULT 0,
    total_tokens    INTEGER NOT NULL DEFAULT 0,
    cost            DOUBLE PRECISION NOT NULL DEFAULT 0,
    error           TEXT NOT NULL DEFAULT '',
    meta            TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_run_trace_started
    ON run_trace (tenant_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_run_trace_session
    ON run_trace (tenant_id, session_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_run_trace_run
    ON run_trace (tenant_id, run_id);

CREATE TABLE IF NOT EXISTS run_span (
    id              TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL DEFAULT 'default',
    trace_id        TEXT NOT NULL,
    run_id          TEXT NOT NULL DEFAULT '',
    parent_id       TEXT NOT NULL DEFAULT '',
    kind            TEXT NOT NULL DEFAULT 'tool',
    name            TEXT NOT NULL DEFAULT '',
    input_digest    TEXT NOT NULL DEFAULT '',
    output_digest   TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'ok',
    duration_ms     INTEGER NOT NULL DEFAULT 0,
    tokens_in       INTEGER NOT NULL DEFAULT 0,
    tokens_out      INTEGER NOT NULL DEFAULT 0,
    cost            DOUBLE PRECISION NOT NULL DEFAULT 0,
    error           TEXT NOT NULL DEFAULT '',
    meta            TEXT NOT NULL DEFAULT '{}',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_run_span_trace
    ON run_span (tenant_id, trace_id, created_at);

CREATE TABLE IF NOT EXISTS eval_dataset (
    id                  TEXT PRIMARY KEY,
    tenant_id           TEXT NOT NULL DEFAULT 'default',
    name                TEXT NOT NULL,
    description         TEXT NOT NULL DEFAULT '',
    target_type         TEXT NOT NULL DEFAULT 'employee',
    target_id           TEXT NOT NULL DEFAULT '',
    gate_min_pass_rate  DOUBLE PRECISION NOT NULL DEFAULT 0,
    created_by          TEXT NOT NULL DEFAULT '',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_eval_dataset_tenant
    ON eval_dataset (tenant_id, created_at DESC);

CREATE TABLE IF NOT EXISTS eval_case (
    id           TEXT PRIMARY KEY,
    tenant_id    TEXT NOT NULL DEFAULT 'default',
    dataset_id   TEXT NOT NULL REFERENCES eval_dataset(id),
    name         TEXT NOT NULL DEFAULT '',
    input        TEXT NOT NULL DEFAULT '',
    expected     TEXT NOT NULL DEFAULT '',
    rubric       TEXT NOT NULL DEFAULT '{}',
    tags         TEXT NOT NULL DEFAULT '[]',
    source       TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_eval_case_dataset
    ON eval_case (tenant_id, dataset_id, created_at);

CREATE TABLE IF NOT EXISTS eval_run (
    id               TEXT PRIMARY KEY,
    tenant_id        TEXT NOT NULL DEFAULT 'default',
    dataset_id       TEXT NOT NULL REFERENCES eval_dataset(id),
    model            TEXT NOT NULL DEFAULT '',
    prompt_version   TEXT NOT NULL DEFAULT '',
    kb_version       TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'running',
    total            INTEGER NOT NULL DEFAULT 0,
    passed           INTEGER NOT NULL DEFAULT 0,
    pass_rate        DOUBLE PRECISION NOT NULL DEFAULT 0,
    avg_score        DOUBLE PRECISION NOT NULL DEFAULT 0,
    avg_latency_ms   INTEGER NOT NULL DEFAULT 0,
    total_cost       DOUBLE PRECISION NOT NULL DEFAULT 0,
    baseline_run_id  TEXT NOT NULL DEFAULT '',
    gate_passed      INTEGER NOT NULL DEFAULT 1,
    gate_reason      TEXT NOT NULL DEFAULT '',
    summary          TEXT NOT NULL DEFAULT '{}',
    created_by       TEXT NOT NULL DEFAULT '',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at      TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_eval_run_dataset
    ON eval_run (tenant_id, dataset_id, created_at DESC);

CREATE TABLE IF NOT EXISTS eval_result (
    id           TEXT PRIMARY KEY,
    tenant_id    TEXT NOT NULL DEFAULT 'default',
    eval_run_id  TEXT NOT NULL REFERENCES eval_run(id),
    case_id      TEXT NOT NULL,
    case_name    TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'passed',
    score        DOUBLE PRECISION NOT NULL DEFAULT 0,
    passed       INTEGER NOT NULL DEFAULT 1,
    latency_ms   INTEGER NOT NULL DEFAULT 0,
    cost         DOUBLE PRECISION NOT NULL DEFAULT 0,
    output       TEXT NOT NULL DEFAULT '',
    judge_detail TEXT NOT NULL DEFAULT '{}',
    metrics      TEXT NOT NULL DEFAULT '{}',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_eval_result_run
    ON eval_result (tenant_id, eval_run_id, created_at);

INSERT INTO schema_migrations (version) VALUES ('065')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
