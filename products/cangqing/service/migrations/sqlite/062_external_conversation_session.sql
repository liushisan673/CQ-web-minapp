-- 062_external_conversation_session.sql — 外部渠道会话按对话聚合（SQLite）
-- 重建 session 表移除旧的用户维度唯一约束（SQLite 无法直接 DROP CONSTRAINT）；
-- web 会话仍按用户维度唯一，外部渠道由应用层按 (tenant, channel, account_id, chat_id) 复用。
PRAGMA foreign_keys=OFF;
PRAGMA legacy_alter_table=ON;
BEGIN;

CREATE TABLE session_062 (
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
    account_id    TEXT,
    chat_type     TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (tenant_id, employee_id) REFERENCES employee(tenant_id, id)
);
INSERT INTO session_062
    (id, employee_id, channel, chat_id, user_id, created_at, updated_at,
     project_id, title, pinned_at, tenant_id, account_id, chat_type)
SELECT id, employee_id, channel, chat_id, user_id, created_at, updated_at,
       project_id, title, pinned_at, tenant_id, account_id, COALESCE(chat_type, '')
FROM session;
DROP TABLE session;
ALTER TABLE session_062 RENAME TO session;

CREATE INDEX IF NOT EXISTS idx_session_employee ON session (employee_id);
CREATE INDEX IF NOT EXISTS idx_session_project ON session (project_id);
CREATE INDEX IF NOT EXISTS idx_session_pinned ON session (project_id, pinned_at);
CREATE INDEX IF NOT EXISTS idx_session_tenant ON session (tenant_id, project_id);
CREATE INDEX IF NOT EXISTS idx_session_account ON session (tenant_id, account_id);
CREATE UNIQUE INDEX IF NOT EXISTS session_web_chat_user_uq
    ON session (tenant_id, channel, chat_id, user_id, employee_id)
    WHERE channel = 'web';
CREATE INDEX IF NOT EXISTS idx_session_conversation
    ON session (tenant_id, channel, COALESCE(account_id, ''), chat_id);

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('062');
COMMIT;
PRAGMA legacy_alter_table=OFF;
PRAGMA foreign_keys=ON;
