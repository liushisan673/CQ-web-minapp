import { mkdirSync } from "node:fs";
import { dirname } from "node:path";
import { DatabaseSync } from "node:sqlite";

const SCHEMA = `
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS channel_binding (
  id TEXT PRIMARY KEY,
  external_user_id TEXT NOT NULL UNIQUE,
  subject_id TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS channel_conversation (
  id TEXT PRIMARY KEY,
  conversation_key TEXT NOT NULL UNIQUE,
  corp_id TEXT NOT NULL,
  external_user_id TEXT NOT NULL,
  external_chat_id TEXT,
  channel TEXT,
  created_at TEXT NOT NULL,
  last_active_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS inbound_job (
  id TEXT PRIMARY KEY,
  dedupe_key TEXT NOT NULL UNIQUE,
  corp_id TEXT NOT NULL,
  external_user_id TEXT NOT NULL,
  external_chat_id TEXT,
  conversation_key TEXT NOT NULL,
  msg_type TEXT NOT NULL,
  payload TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'PENDING',
  attempts INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL DEFAULT 5,
  next_retry_at TEXT,
  locked_at TEXT,
  last_error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_inbound_status ON inbound_job(status, next_retry_at);

CREATE TABLE IF NOT EXISTS delivery (
  id TEXT PRIMARY KEY,
  subscription_id TEXT NOT NULL,
  event_id TEXT NOT NULL,
  event_type TEXT NOT NULL,
  url TEXT NOT NULL,
  secret TEXT NOT NULL,
  body TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'PENDING',
  attempts INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL DEFAULT 5,
  next_retry_at TEXT,
  locked_at TEXT,
  last_error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_delivery_status ON delivery(status, next_retry_at);
CREATE INDEX IF NOT EXISTS idx_delivery_event ON delivery(event_id);

CREATE TABLE IF NOT EXISTS subscription (
  id TEXT PRIMARY KEY,
  url TEXT NOT NULL,
  secret TEXT NOT NULL,
  event_types TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
  id TEXT PRIMARY KEY,
  request_id TEXT NOT NULL,
  caller TEXT NOT NULL,
  action TEXT NOT NULL,
  resource TEXT,
  decision TEXT NOT NULL,
  result TEXT NOT NULL,
  error_code TEXT,
  latency_ms INTEGER,
  detail TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_request ON audit_log(request_id);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_log(created_at);

CREATE TABLE IF NOT EXISTS idempotency (
  scope TEXT NOT NULL,
  idem_key TEXT NOT NULL,
  status TEXT NOT NULL,
  response TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (scope, idem_key)
);

CREATE TABLE IF NOT EXISTS pending_action (
  id TEXT PRIMARY KEY,
  request_id TEXT NOT NULL,
  caller TEXT NOT NULL,
  action TEXT NOT NULL,
  resource TEXT NOT NULL,
  payload TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'PENDING',
  confirmed_by TEXT,
  confirmed_at TEXT,
  expires_at TEXT NOT NULL,
  result TEXT,
  error_code TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pending_action_status ON pending_action(status, expires_at);

CREATE TABLE IF NOT EXISTS resource_acl (
  id TEXT PRIMARY KEY,
  caller TEXT NOT NULL,
  capability TEXT NOT NULL,
  resource TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE (caller, capability, resource)
);
CREATE INDEX IF NOT EXISTS idx_resource_acl_lookup ON resource_acl(caller, capability);

CREATE TABLE IF NOT EXISTS outbound_job (
  id TEXT PRIMARY KEY,
  request_id TEXT NOT NULL,
  caller TEXT NOT NULL,
  conversation_key TEXT,
  to_user TEXT,
  chat_id TEXT,
  text TEXT NOT NULL,
  markdown INTEGER NOT NULL DEFAULT 0,
  media_id TEXT,
  media_type TEXT,
  file_name TEXT,
  idempotency_scope TEXT,
  idempotency_key TEXT,
  status TEXT NOT NULL DEFAULT 'PENDING',
  attempts INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL DEFAULT 5,
  next_retry_at TEXT,
  locked_at TEXT,
  last_error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_outbound_status ON outbound_job(status, next_retry_at);

CREATE TABLE IF NOT EXISTS media (
  id TEXT PRIMARY KEY,
  media_id TEXT NOT NULL,
  msg_id TEXT,
  media_type TEXT NOT NULL,
  file_name TEXT,
  content_type TEXT,
  size_bytes INTEGER NOT NULL,
  file_path TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_media_created ON media(created_at);

CREATE TABLE IF NOT EXISTS kf_sync_cursor (
  open_kf_id TEXT PRIMARY KEY,
  cursor TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS unbound_notice (
  external_user_id TEXT PRIMARY KEY,
  last_sent_at TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS template_card (
  task_id TEXT PRIMARY KEY,
  chat_id TEXT,
  card_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS resource_ref (
  resource_key TEXT PRIMARY KEY,
  plane TEXT NOT NULL,
  resource_type TEXT NOT NULL,
  external_id TEXT NOT NULL,
  page_id TEXT,
  url TEXT,
  title TEXT,
  owner TEXT,
  source TEXT NOT NULL,
  created_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  UNIQUE (plane, resource_type, external_id)
);
CREATE INDEX IF NOT EXISTS idx_resource_ref_type ON resource_ref(resource_type);
CREATE INDEX IF NOT EXISTS idx_resource_ref_title ON resource_ref(title);

CREATE TABLE IF NOT EXISTS app_resource (
  id TEXT PRIMARY KEY,
  plane TEXT NOT NULL DEFAULT 'app',
  resource_type TEXT NOT NULL,
  external_id TEXT NOT NULL,
  parent_id TEXT,
  title TEXT,
  url TEXT,
  caller TEXT NOT NULL,
  source_action TEXT NOT NULL,
  corp_id TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (resource_type, external_id)
);
CREATE INDEX IF NOT EXISTS idx_app_resource_type ON app_resource(resource_type, created_at);
CREATE INDEX IF NOT EXISTS idx_app_resource_parent ON app_resource(parent_id);
CREATE INDEX IF NOT EXISTS idx_app_resource_caller ON app_resource(caller);

CREATE TABLE IF NOT EXISTS conversation_alias (
  id TEXT PRIMARY KEY,
  alias_type TEXT NOT NULL,
  external_id TEXT NOT NULL,
  display_name TEXT NOT NULL,
  corp_id TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (alias_type, display_name, corp_id)
);
CREATE INDEX IF NOT EXISTS idx_conversation_alias_external ON conversation_alias(alias_type, external_id);

-- 首次接入配置：企业/通道密钥由 setup 写入，env 只作兜底
CREATE TABLE IF NOT EXISTS service_setting (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  secret INTEGER NOT NULL DEFAULT 0,
  updated_by TEXT,
  updated_at TEXT NOT NULL
);

-- 首次配置的一次性兑换码：只存哈希，使用后置 used_at
CREATE TABLE IF NOT EXISTS setup_code (
  id TEXT PRIMARY KEY,
  code_hash TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  used_at TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_setup_code_hash ON setup_code(code_hash);
`;

/** 兼容已有 SQLite 文件：新增列时做一次幂等迁移 */
function ensureColumn(db: DatabaseSync, table: string, column: string, definition: string): void {
  const columns = db.prepare(`PRAGMA table_info(${table})`).all() as unknown as { name: string }[];
  if (columns.some((item) => item.name === column)) return;
  db.exec(`ALTER TABLE ${table} ADD COLUMN ${column} ${definition}`);
}

function migrate(db: DatabaseSync): void {
  ensureColumn(db, "outbound_job", "media_id", "TEXT");
  ensureColumn(db, "outbound_job", "media_type", "TEXT");
  ensureColumn(db, "outbound_job", "file_name", "TEXT");
  // 台账来源平面：历史数据全部来自自建应用侧，默认 app
  ensureColumn(db, "app_resource", "plane", "TEXT NOT NULL DEFAULT 'app'");
  // 老库补列后才能建 plane 索引，顺序不能提前到 SCHEMA
  db.exec("CREATE INDEX IF NOT EXISTS idx_app_resource_plane ON app_resource(plane, resource_type)");
  // 会话通道：历史数据只能按会话键可靠识别客服，其余保持 NULL，待下次收发时补齐
  ensureColumn(db, "channel_conversation", "channel", "TEXT");
  db.exec(
    "UPDATE channel_conversation SET channel = 'wecom_kf' WHERE channel IS NULL AND conversation_key LIKE '%:kf:%'",
  );
}

export function openDatabase(path: string): DatabaseSync {
  if (path !== ":memory:") {
    mkdirSync(dirname(path), { recursive: true });
  }
  const db = new DatabaseSync(path);
  db.exec(SCHEMA);
  migrate(db);
  return db;
}

export function isoNow(date = new Date()): string {
  return date.toISOString();
}

export function isoAfter(ms: number, from = Date.now()): string {
  return new Date(from + ms).toISOString();
}
