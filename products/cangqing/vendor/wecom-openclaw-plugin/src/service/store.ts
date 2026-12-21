import crypto from "node:crypto";
import type { DatabaseSync } from "node:sqlite";
import { isoAfter, isoNow } from "./db.js";
import type { SecretCipher } from "./secret-cipher.js";
import { createSecretCipher, isEncryptedSecret } from "./secret-cipher.js";

export type BindingRow = {
  id: string;
  external_user_id: string;
  subject_id: string;
  status: string;
  created_at: string;
};

export type ConversationRow = {
  id: string;
  conversation_key: string;
  corp_id: string;
  external_user_id: string;
  external_chat_id: string | null;
  /** 会话通道；历史数据可能为 NULL，下次收发时补齐 */
  channel: ConversationChannel | null;
  created_at: string;
  last_active_at: string;
};

/** 会话类型：单聊 / 群聊 / 微信客服；由会话键与外部群 ID 推导 */
export type ConversationKind = "user" | "chat" | "kf";

/** 会话通道：决定回复走应用消息、智能机器人还是微信客服 */
export type ConversationChannel = "app" | "wecom_bot" | "wecom_kf";

/** 资源所属身份平面：app=自建应用，robot=智能文档机器人，bot=智能机器人 */
export type ResourcePlane = "app" | "robot" | "bot" | "kf" | "directory";

export type ResourceType =
  | "doc"
  | "sheet"
  | "smartpage"
  | "smartsheet"
  | "calendar"
  | "schedule"
  | "meeting"
  | "chat"
  | "user"
  | "kf";

/** 资源引用：把用户给的链接/标题/名称归一化成稳定的内部句柄 */
export type ResourceRefRow = {
  resource_key: string;
  plane: ResourcePlane;
  resource_type: ResourceType;
  external_id: string;
  page_id: string | null;
  url: string | null;
  title: string | null;
  owner: string | null;
  source: string;
  created_at: string;
  last_seen_at: string;
};

/** 应用资源台账类型：仅记录本服务创建成功的资源，用于「当前应用下」的列表查询 */
export const APP_RESOURCE_TYPES = [
  "doc",
  "sheet",
  "smartpage",
  "smartsheet",
  "calendar",
  "schedule",
  "meeting",
  "meetingroom",
  "booking",
  "mail_group",
  "public_mail",
  "todo",
] as const;

export type AppResourceType = (typeof APP_RESOURCE_TYPES)[number];

/** 台账来源平面：app=自建应用，bot=智能机器人 */
export const APP_RESOURCE_PLANES = ["app", "bot"] as const;

export type AppResourcePlane = (typeof APP_RESOURCE_PLANES)[number];

export type AppResourceRow = {
  id: string;
  plane: AppResourcePlane;
  resource_type: AppResourceType;
  external_id: string;
  parent_id: string | null;
  title: string | null;
  url: string | null;
  caller: string;
  source_action: string;
  corp_id: string;
  created_at: string;
  updated_at: string;
};

export type ConversationAliasType = "chat" | "user" | "kf";

export type ConversationAliasRow = {
  id: string;
  alias_type: ConversationAliasType;
  external_id: string;
  display_name: string;
  corp_id: string;
  created_at: string;
  updated_at: string;
};

export type InboundJobRow = {
  id: string;
  dedupe_key: string;
  corp_id: string;
  external_user_id: string;
  external_chat_id: string | null;
  conversation_key: string;
  msg_type: string;
  payload: string;
  status: string;
  attempts: number;
  max_attempts: number;
  next_retry_at: string | null;
  locked_at: string | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
};

export type SubscriptionRow = {
  id: string;
  url: string;
  secret: string;
  event_types: string;
  active: number;
  created_at: string;
};

export type DeliveryRow = {
  id: string;
  subscription_id: string;
  event_id: string;
  event_type: string;
  url: string;
  secret: string;
  body: string;
  status: string;
  attempts: number;
  max_attempts: number;
  next_retry_at: string | null;
  locked_at: string | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
};

export type PendingActionRow = {
  id: string;
  request_id: string;
  caller: string;
  action: string;
  resource: string;
  payload: string;
  status: string;
  confirmed_by: string | null;
  confirmed_at: string | null;
  expires_at: string;
  result: string | null;
  error_code: string | null;
  created_at: string;
  updated_at: string;
};

export type PendingActionStatus =
  | "PENDING"
  | "EXECUTING"
  | "SUCCEEDED"
  | "FAILED"
  | "EXPIRED"
  | "CANCELED";

export type ResourceAclRow = {
  id: string;
  caller: string;
  capability: string;
  resource: string;
  created_at: string;
};

export type OutboundJobRow = {
  id: string;
  request_id: string;
  caller: string;
  conversation_key: string | null;
  to_user: string | null;
  chat_id: string | null;
  text: string;
  markdown: number;
  media_id: string | null;
  media_type: string | null;
  file_name: string | null;
  idempotency_scope: string | null;
  idempotency_key: string | null;
  status: string;
  attempts: number;
  max_attempts: number;
  next_retry_at: string | null;
  locked_at: string | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
};

export type MediaRow = {
  id: string;
  media_id: string;
  msg_id: string | null;
  media_type: string;
  file_name: string | null;
  content_type: string | null;
  size_bytes: number;
  file_path: string;
  created_at: string;
};

export type TemplateCardRow = {
  task_id: string;
  chat_id: string | null;
  card_json: string;
  created_at: string;
  updated_at: string;
};

export type AuditInput = {
  requestId: string;
  caller: string;
  action: string;
  resource?: string | null;
  decision: "ALLOW" | "DENY" | "PENDING";
  result: "SUCCESS" | "FAILURE" | "REJECTED";
  errorCode?: string | null;
  latencyMs?: number | null;
  detail?: Record<string, unknown> | null;
};

export type SettingRow = {
  key: string;
  value: string;
  secret: number;
  updated_by: string | null;
  updated_at: string;
};

export type SettingEntry = {
  key: string;
  value: string;
  secret: boolean;
  updatedBy: string | null;
  updatedAt: string;
};

export type IdempotencyState =
  | { state: "new" }
  | { state: "in_progress" }
  | { state: "done"; response: unknown }
  | { state: "failed"; response: unknown };

function newId(prefix: string): string {
  return `${prefix}_${crypto.randomUUID().replace(/-/g, "")}`;
}

/** LIKE 查询转义：避免用户关键字里的 % / _ 被当成通配符 */
function escapeLike(value: string): string {
  return value.replace(/[\\%_]/g, (char) => `\\${char}`);
}

function rowToSubscription(row: SubscriptionRow, cipher: SecretCipher): SubscriptionRow {
  return { ...row, secret: cipher.decrypt(row.secret) };
}

export class Store {
  private readonly cipher: SecretCipher;

  constructor(
    private readonly db: DatabaseSync,
    cipher?: SecretCipher,
  ) {
    this.cipher = cipher ?? createSecretCipher();
  }

  // ----------------------------------------------------------------- setting
  /** 首次接入配置：secret 字段在存储层加密，读取时统一解密 */
  listSettings(): SettingEntry[] {
    const rows = this.db
      .prepare("SELECT * FROM service_setting ORDER BY key ASC")
      .all() as unknown as SettingRow[];
    return rows.map((row) => ({
      key: row.key,
      value: row.secret ? this.cipher.decrypt(row.value) : row.value,
      secret: row.secret === 1,
      updatedBy: row.updated_by,
      updatedAt: row.updated_at,
    }));
  }

  getSetting(key: string): SettingEntry | undefined {
    const row = this.db.prepare("SELECT * FROM service_setting WHERE key = ?").get(key) as
      | SettingRow
      | undefined;
    if (!row) return undefined;
    return {
      key: row.key,
      value: row.secret ? this.cipher.decrypt(row.value) : row.value,
      secret: row.secret === 1,
      updatedBy: row.updated_by,
      updatedAt: row.updated_at,
    };
  }

  setSetting(params: {
    key: string;
    value: string;
    secret: boolean;
    updatedBy: string;
  }): void {
    const stored = params.secret ? this.cipher.encrypt(params.value) : params.value;
    const now = isoNow();
    this.db
      .prepare(
        `INSERT INTO service_setting (key, value, secret, updated_by, updated_at)
         VALUES (?, ?, ?, ?, ?)
         ON CONFLICT(key) DO UPDATE SET
           value = excluded.value,
           secret = excluded.secret,
           updated_by = excluded.updated_by,
           updated_at = excluded.updated_at`,
      )
      .run(params.key, stored, params.secret ? 1 : 0, params.updatedBy, now);
  }

  deleteSettings(keys?: string[]): number {
    if (!keys) {
      return Number(this.db.prepare("DELETE FROM service_setting").run().changes);
    }
    let removed = 0;
    const stmt = this.db.prepare("DELETE FROM service_setting WHERE key = ?");
    for (const key of keys) removed += Number(stmt.run(key).changes);
    return removed;
  }

  /** 一次性兑换码：只存 sha256，避免日志/数据库泄露后可直接使用 */
  createSetupCode(codeHash: string, ttlMs: number): { expiresAt: string } {
    const now = isoNow();
    const expiresAt = isoAfter(ttlMs);
    this.db
      .prepare("DELETE FROM setup_code WHERE used_at IS NOT NULL OR expires_at < ?")
      .run(now);
    this.db
      .prepare("INSERT INTO setup_code (id, code_hash, expires_at, created_at) VALUES (?, ?, ?, ?)")
      .run(newId("setupcode"), codeHash, expiresAt, now);
    return { expiresAt };
  }

  /** 兑换成功后立即作废，保证一次性 */
  consumeSetupCode(codeHash: string): boolean {
    const now = isoNow();
    const row = this.db
      .prepare(
        "SELECT id FROM setup_code WHERE code_hash = ? AND used_at IS NULL AND expires_at >= ? LIMIT 1",
      )
      .get(codeHash, now) as { id: string } | undefined;
    if (!row) return false;
    const result = this.db
      .prepare("UPDATE setup_code SET used_at = ? WHERE id = ? AND used_at IS NULL")
      .run(now, row.id);
    return Number(result.changes) > 0;
  }

  // ---------------------------------------------------------------- binding
  getBinding(externalUserId: string): BindingRow | undefined {
    return this.db
      .prepare("SELECT * FROM channel_binding WHERE external_user_id = ? AND status = 'ACTIVE'")
      .get(externalUserId) as BindingRow | undefined;
  }

  /** act_as 委托：按内部主体查有效绑定；同一主体多条时取最新 */
  getBindingBySubject(subjectId: string): BindingRow | undefined {
    return this.db
      .prepare(
        "SELECT * FROM channel_binding WHERE subject_id = ? AND status = 'ACTIVE' ORDER BY created_at DESC LIMIT 1",
      )
      .get(subjectId) as BindingRow | undefined;
  }

  createBinding(externalUserId: string, subjectId: string): BindingRow {
    const id = newId("bind");
    const now = isoNow();
    this.db
      .prepare(
        "INSERT INTO channel_binding (id, external_user_id, subject_id, status, created_at) VALUES (?, ?, ?, 'ACTIVE', ?)",
      )
      .run(id, externalUserId, subjectId, now);
    return { id, external_user_id: externalUserId, subject_id: subjectId, status: "ACTIVE", created_at: now };
  }

  /** 幂等建立绑定：外部用户已存在时返回原记录，created 表示本次是否新建 */
  ensureBinding(externalUserId: string, subjectId: string): { binding: BindingRow; created: boolean } {
    const id = newId("bind");
    const now = isoNow();
    const result = this.db
      .prepare(
        "INSERT OR IGNORE INTO channel_binding (id, external_user_id, subject_id, status, created_at) VALUES (?, ?, ?, 'ACTIVE', ?)",
      )
      .run(id, externalUserId, subjectId, now);
    const row = this.db
      .prepare("SELECT * FROM channel_binding WHERE external_user_id = ?")
      .get(externalUserId) as unknown as BindingRow;
    return { binding: row, created: Number(result.changes) > 0 };
  }

  listBindings(limit = 100): BindingRow[] {
    return this.db
      .prepare("SELECT * FROM channel_binding ORDER BY created_at DESC LIMIT ?")
      .all(limit) as unknown as BindingRow[];
  }

  deleteBinding(id: string): boolean {
    const result = this.db.prepare("DELETE FROM channel_binding WHERE id = ?").run(id);
    return Number(result.changes) > 0;
  }

  // -------------------------------------------------------------- resource
  /**
   * 资源引用幂等写入。resource_key 固定为 `plane:type:external_id`，
   * 同一资源重复解析时只刷新 title/url/page_id/last_seen_at。
   */
  upsertResourceRef(params: {
    plane: ResourcePlane;
    resourceType: ResourceType;
    externalId: string;
    pageId?: string | null;
    url?: string | null;
    title?: string | null;
    owner?: string | null;
    source: string;
  }): ResourceRefRow {
    const resourceKey = `${params.plane}:${params.resourceType}:${params.externalId}`;
    const now = isoNow();
    this.db
      .prepare(
        `INSERT INTO resource_ref (resource_key, plane, resource_type, external_id, page_id, url, title, owner, source, created_at, last_seen_at)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
         ON CONFLICT(resource_key) DO UPDATE SET
           page_id = COALESCE(excluded.page_id, resource_ref.page_id),
           url = COALESCE(excluded.url, resource_ref.url),
           title = COALESCE(excluded.title, resource_ref.title),
           owner = COALESCE(excluded.owner, resource_ref.owner),
           source = excluded.source,
           last_seen_at = excluded.last_seen_at`,
      )
      .run(
        resourceKey,
        params.plane,
        params.resourceType,
        params.externalId,
        params.pageId ?? null,
        params.url ?? null,
        params.title ?? null,
        params.owner ?? null,
        params.source,
        now,
        now,
      );
    return this.getResourceRef(resourceKey)!;
  }

  getResourceRef(resourceKey: string): ResourceRefRow | undefined {
    return this.db
      .prepare("SELECT * FROM resource_ref WHERE resource_key = ?")
      .get(resourceKey) as ResourceRefRow | undefined;
  }

  findResourceRefByExternalId(
    plane: ResourcePlane,
    resourceType: ResourceType,
    externalId: string,
  ): ResourceRefRow | undefined {
    return this.db
      .prepare(
        "SELECT * FROM resource_ref WHERE plane = ? AND resource_type = ? AND external_id = ?",
      )
      .get(plane, resourceType, externalId) as ResourceRefRow | undefined;
  }

  /**
   * 资源发现：按类型、平面、外部 ID 或关键字（标题/URL/外部 ID）过滤。
   * 调用方必须在返回后自行做 ACL 过滤，本地索引不承担授权判断。
   */
  findResourceRefs(params: {
    plane?: ResourcePlane;
    resourceType?: ResourceType;
    externalId?: string;
    keyword?: string;
    limit: number;
  }): ResourceRefRow[] {
    const where: string[] = [];
    const args: (string | number)[] = [];
    if (params.plane) {
      where.push("plane = ?");
      args.push(params.plane);
    }
    if (params.resourceType) {
      where.push("resource_type = ?");
      args.push(params.resourceType);
    }
    if (params.externalId) {
      where.push("external_id = ?");
      args.push(params.externalId);
    }
    if (params.keyword) {
      where.push("(title LIKE ? ESCAPE '\\' OR url LIKE ? ESCAPE '\\' OR external_id LIKE ? ESCAPE '\\')");
      const pattern = `%${escapeLike(params.keyword)}%`;
      args.push(pattern, pattern, pattern);
    }
    const clause = where.length > 0 ? `WHERE ${where.join(" AND ")}` : "";
    args.push(params.limit);
    return this.db
      .prepare(
        `SELECT * FROM resource_ref ${clause} ORDER BY last_seen_at DESC, resource_key ASC LIMIT ?`,
      )
      .all(...args) as unknown as ResourceRefRow[];
  }

  // ---------------------------------------------------------- app_resource
  /**
   * 应用资源台账幂等写入：只记录本服务创建成功的资源。
   * 同一 (resource_type, external_id) 重复写入时刷新标题/父级/来源，保留首次 created_at。
   */
  upsertAppResource(params: {
    plane?: AppResourcePlane;
    resourceType: AppResourceType;
    externalId: string;
    parentId?: string | null;
    title?: string | null;
    url?: string | null;
    caller: string;
    sourceAction: string;
    corpId?: string | null;
  }): AppResourceRow {
    const externalId = params.externalId.trim();
    if (!externalId) {
      throw new Error("external_id 不能为空");
    }
    const now = isoNow();
    this.db
      .prepare(
        `INSERT INTO app_resource (id, plane, resource_type, external_id, parent_id, title, url, caller, source_action, corp_id, created_at, updated_at)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
         ON CONFLICT(resource_type, external_id) DO UPDATE SET
           parent_id = COALESCE(excluded.parent_id, app_resource.parent_id),
           title = COALESCE(excluded.title, app_resource.title),
           url = COALESCE(excluded.url, app_resource.url),
           caller = excluded.caller,
           source_action = excluded.source_action,
           corp_id = excluded.corp_id,
           updated_at = excluded.updated_at`,
      )
      .run(
        newId("res"),
        params.plane ?? "app",
        params.resourceType,
        externalId,
        params.parentId ?? null,
        params.title ?? null,
        params.url ?? null,
        params.caller,
        params.sourceAction,
        params.corpId ?? "",
        now,
        now,
      );
    return this.appResourceByKey(params.resourceType, externalId)!;
  }

  appResourceByKey(resourceType: AppResourceType, externalId: string): AppResourceRow | undefined {
    return this.db
      .prepare("SELECT * FROM app_resource WHERE resource_type = ? AND external_id = ?")
      .get(resourceType, externalId) as AppResourceRow | undefined;
  }

  /** 台账查询：默认按创建时间倒序；caller 用于隔离「当前调用方创建的资源」 */
  findAppResources(params: {
    plane?: AppResourcePlane;
    resourceType?: AppResourceType;
    externalId?: string;
    parentId?: string;
    caller?: string;
    keyword?: string;
    limit: number;
    offset?: number;
  }): { items: AppResourceRow[]; total: number } {
    const where: string[] = [];
    const args: (string | number)[] = [];
    if (params.plane) {
      where.push("plane = ?");
      args.push(params.plane);
    }
    if (params.resourceType) {
      where.push("resource_type = ?");
      args.push(params.resourceType);
    }
    if (params.externalId) {
      where.push("external_id = ?");
      args.push(params.externalId);
    }
    if (params.parentId) {
      where.push("parent_id = ?");
      args.push(params.parentId);
    }
    if (params.caller) {
      where.push("caller = ?");
      args.push(params.caller);
    }
    if (params.keyword) {
      where.push("(title LIKE ? ESCAPE '\\' OR url LIKE ? ESCAPE '\\' OR external_id LIKE ? ESCAPE '\\')");
      const pattern = `%${escapeLike(params.keyword)}%`;
      args.push(pattern, pattern, pattern);
    }
    const clause = where.length > 0 ? `WHERE ${where.join(" AND ")}` : "";
    const totalRow = this.db
      .prepare(`SELECT COUNT(*) AS count FROM app_resource ${clause}`)
      .get(...args) as unknown as { count: number };
    const items = this.db
      .prepare(
        `SELECT * FROM app_resource ${clause} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?`,
      )
      .all(...args, params.limit, params.offset ?? 0) as unknown as AppResourceRow[];
    return { items, total: Number(totalRow.count) };
  }

  // --------------------------------------------------------------- alias
  upsertConversationAlias(params: {
    aliasType: ConversationAliasType;
    externalId: string;
    displayName: string;
    corpId?: string;
  }): ConversationAliasRow {
    const corpId = params.corpId ?? "";
    const displayName = params.displayName.trim();
    if (!displayName) {
      throw new Error("display_name 不能为空");
    }
    const now = isoNow();
    this.db
      .prepare(
        `INSERT INTO conversation_alias (id, alias_type, external_id, display_name, corp_id, created_at, updated_at)
         VALUES (?, ?, ?, ?, ?, ?, ?)
         ON CONFLICT(alias_type, display_name, corp_id) DO UPDATE SET
           external_id = excluded.external_id,
           updated_at = excluded.updated_at`,
      )
      .run(newId("alias"), params.aliasType, params.externalId, displayName, corpId, now, now);
    return this.getConversationAlias({
      aliasType: params.aliasType,
      displayName,
      corpId,
    })!;
  }

  getConversationAlias(params: {
    aliasType: ConversationAliasType;
    displayName: string;
    corpId?: string;
  }): ConversationAliasRow | undefined {
    return this.db
      .prepare(
        "SELECT * FROM conversation_alias WHERE alias_type = ? AND display_name = ? AND corp_id = ?",
      )
      .get(params.aliasType, params.displayName.trim(), params.corpId ?? "") as
      | ConversationAliasRow
      | undefined;
  }

  getConversationAliasByExternalId(params: {
    aliasType: ConversationAliasType;
    externalId: string;
    corpId?: string;
  }): ConversationAliasRow | undefined {
    return this.db
      .prepare(
        "SELECT * FROM conversation_alias WHERE alias_type = ? AND external_id = ? AND corp_id = ?",
      )
      .get(params.aliasType, params.externalId, params.corpId ?? "") as
      | ConversationAliasRow
      | undefined;
  }

  listConversationAliases(params: {
    aliasType?: ConversationAliasType;
    limit: number;
  }): ConversationAliasRow[] {
    if (params.aliasType) {
      return this.db
        .prepare(
          "SELECT * FROM conversation_alias WHERE alias_type = ? ORDER BY updated_at DESC LIMIT ?",
        )
        .all(params.aliasType, params.limit) as unknown as ConversationAliasRow[];
    }
    return this.db
      .prepare("SELECT * FROM conversation_alias ORDER BY updated_at DESC LIMIT ?")
      .all(params.limit) as unknown as ConversationAliasRow[];
  }

  deleteConversationAlias(id: string): boolean {
    const result = this.db.prepare("DELETE FROM conversation_alias WHERE id = ?").run(id);
    return Number(result.changes) > 0;
  }

  // ----------------------------------------------------------- conversation
  getConversation(conversationKey: string): ConversationRow | undefined {
    return this.db
      .prepare("SELECT * FROM channel_conversation WHERE conversation_key = ?")
      .get(conversationKey) as ConversationRow | undefined;
  }

  ensureConversation(params: {
    conversationKey: string;
    corpId: string;
    externalUserId: string;
    externalChatId?: string | null;
    channel?: ConversationChannel;
  }): ConversationRow {
    const existing = this.getConversation(params.conversationKey);
    const now = isoNow();
    if (existing) {
      this.db
        .prepare(
          "UPDATE channel_conversation SET last_active_at = ?, channel = COALESCE(?, channel) WHERE id = ?",
        )
        .run(now, params.channel ?? null, existing.id);
      return {
        ...existing,
        channel: params.channel ?? existing.channel,
        last_active_at: now,
      };
    }
    const id = newId("conv");
    this.db
      .prepare(
        "INSERT INTO channel_conversation (id, conversation_key, corp_id, external_user_id, external_chat_id, channel, created_at, last_active_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
      )
      .run(
        id,
        params.conversationKey,
        params.corpId,
        params.externalUserId,
        params.externalChatId ?? null,
        params.channel ?? null,
        now,
        now,
      );
    return {
      id,
      conversation_key: params.conversationKey,
      corp_id: params.corpId,
      external_user_id: params.externalUserId,
      external_chat_id: params.externalChatId ?? null,
      channel: params.channel ?? null,
      created_at: now,
      last_active_at: now,
    };
  }

  /**
   * 会话目录：按最近活跃倒序分页，用于发现 chatid / open_kf_id 等发送标识。
   * kind 由会话键推导：含 :kf: 为客服、有 external_chat_id 为群聊、其余为单聊。
   */
  listConversations(params: {
    kind?: ConversationKind;
    channel?: ConversationChannel;
    keyword?: string;
    limit: number;
    offset: number;
  }): { items: ConversationRow[]; total: number } {
    const where: string[] = [];
    const args: (string | number)[] = [];
    if (params.kind === "kf") {
      where.push("conversation_key LIKE ? ESCAPE '\\'");
      args.push("%:kf:%");
    } else if (params.kind === "chat") {
      where.push("external_chat_id IS NOT NULL AND conversation_key NOT LIKE ? ESCAPE '\\'");
      args.push("%:kf:%");
    } else if (params.kind === "user") {
      where.push("external_chat_id IS NULL AND conversation_key NOT LIKE ? ESCAPE '\\'");
      args.push("%:kf:%");
    }
    if (params.channel) {
      where.push("channel = ?");
      args.push(params.channel);
    }
    const keyword = params.keyword?.trim();
    if (keyword) {
      const like = `%${escapeLike(keyword)}%`;
      where.push(
        "(conversation_key LIKE ? ESCAPE '\\' OR external_user_id LIKE ? ESCAPE '\\' OR external_chat_id LIKE ? ESCAPE '\\'" +
          " OR EXISTS (SELECT 1 FROM conversation_alias a" +
          " WHERE a.corp_id = channel_conversation.corp_id AND a.display_name LIKE ? ESCAPE '\\'" +
          " AND (a.external_id = channel_conversation.external_chat_id" +
          " OR a.external_id = channel_conversation.external_user_id)))",
      );
      args.push(like, like, like, like);
    }
    const clause = where.length > 0 ? `WHERE ${where.join(" AND ")}` : "";
    const totalRow = this.db
      .prepare(`SELECT COUNT(*) AS n FROM channel_conversation ${clause}`)
      .get(...args) as { n: number } | undefined;
    const items = this.db
      .prepare(
        `SELECT * FROM channel_conversation ${clause} ORDER BY last_active_at DESC, id DESC LIMIT ? OFFSET ?`,
      )
      .all(...args, params.limit, params.offset) as unknown as ConversationRow[];
    return { items, total: Number(totalRow?.n ?? 0) };
  }

  /**
   * 未绑定回执频控：同一用户在上次回执后的 intervalSeconds 内返回 false。
   * 先占位再发送，避免并发回调重复发；发送失败也按间隔静默，避免对故障通道反复重试。
   */
  claimUnboundNotice(externalUserId: string, intervalSeconds: number, now = Date.now()): boolean {
    const row = this.db
      .prepare("SELECT last_sent_at FROM unbound_notice WHERE external_user_id = ?")
      .get(externalUserId) as { last_sent_at: string } | undefined;
    if (row && intervalSeconds > 0) {
      const last = Date.parse(row.last_sent_at);
      if (Number.isFinite(last) && now - last < intervalSeconds * 1000) return false;
    }
    this.db
      .prepare(
        `INSERT INTO unbound_notice (external_user_id, last_sent_at, attempts) VALUES (?, ?, 1)
         ON CONFLICT(external_user_id) DO UPDATE SET last_sent_at = excluded.last_sent_at,
         attempts = unbound_notice.attempts + 1`,
      )
      .run(externalUserId, new Date(now).toISOString());
    return true;
  }

  // ---------------------------------------------------------------- inbound
  /** 插入入站任务；返回 false 表示 dedupe_key 已存在（重复投递） */
  insertInboundJob(row: {
    id?: string;
    dedupeKey: string;
    corpId: string;
    externalUserId: string;
    externalChatId?: string | null;
    conversationKey: string;
    msgType: string;
    payload: string;
    maxAttempts: number;
  }): { inserted: boolean; id: string } {
    const id = row.id ?? newId("in");
    const now = isoNow();
    const result = this.db
      .prepare(
        `INSERT OR IGNORE INTO inbound_job
         (id, dedupe_key, corp_id, external_user_id, external_chat_id, conversation_key, msg_type, payload, status, attempts, max_attempts, created_at, updated_at)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', 0, ?, ?, ?)`,
      )
      .run(
        id,
        row.dedupeKey,
        row.corpId,
        row.externalUserId,
        row.externalChatId ?? null,
        row.conversationKey,
        row.msgType,
        row.payload,
        row.maxAttempts,
        now,
        now,
      );
    return { inserted: Number(result.changes) > 0, id };
  }

  /**
   * 控制台事件流：按时间倒序读取最近事件（含完整 payload，仅限 admin.manage）。
   * 入站与出站事件共用 inbound_job 表，出站事件的 msg_type 固定为 wecom.message.sent，
   * 因此 direction 只需按该值区分，避免额外加列。
   */
  listRecentInboundJobs(
    limit: number,
    since?: string,
    filters?: { direction?: "inbound" | "outbound"; subjectId?: string; conversationKey?: string },
  ): InboundJobRow[] {
    const size = Math.min(Math.max(Math.trunc(limit) || 50, 1), 200);
    const clauses: string[] = [];
    const params: (string | number)[] = [];
    if (since) {
      clauses.push("created_at >= ?");
      params.push(since);
    }
    if (filters?.direction === "outbound") {
      clauses.push("msg_type = 'wecom.message.sent'");
    } else if (filters?.direction === "inbound") {
      clauses.push("msg_type <> 'wecom.message.sent'");
    }
    if (filters?.conversationKey) {
      clauses.push("conversation_key = ?");
      params.push(filters.conversationKey);
    }
    if (filters?.subjectId) {
      // 出站事件的 subject 写在 payload 里（actor_subject_id / target_subject_id），入站写在 subject_id
      clauses.push("payload LIKE ?");
      params.push(`%${filters.subjectId}%`);
    }
    const where = clauses.length > 0 ? `WHERE ${clauses.join(" AND ")}` : "";
    params.push(size);
    return this.db
      .prepare(`SELECT * FROM inbound_job ${where} ORDER BY created_at DESC LIMIT ?`)
      .all(...params) as unknown as InboundJobRow[];
  }

  getInboundJob(id: string): InboundJobRow | undefined {
    return this.db.prepare("SELECT * FROM inbound_job WHERE id = ?").get(id) as InboundJobRow | undefined;
  }

  /** worker 解析媒体后回写入站 payload，保证重试/补发使用同一份数据 */
  updateInboundPayload(id: string, payload: string): void {
    this.db
      .prepare("UPDATE inbound_job SET payload = ?, updated_at = ? WHERE id = ?")
      .run(payload, isoNow(), id);
  }

  claimInboundJobs(limit: number, leaseMs: number): InboundJobRow[] {
    const now = isoNow();
    this.db
      .prepare(
        "UPDATE inbound_job SET status = 'PENDING', locked_at = NULL, updated_at = ? WHERE status = 'PROCESSING' AND locked_at < ?",
      )
      .run(now, isoAfter(-leaseMs));
    const rows = this.db
      .prepare(
        "SELECT * FROM inbound_job WHERE status = 'PENDING' AND (next_retry_at IS NULL OR next_retry_at <= ?) ORDER BY created_at ASC LIMIT ?",
      )
      .all(now, limit) as unknown as InboundJobRow[];
    const claimed: InboundJobRow[] = [];
    for (const row of rows) {
      const result = this.db
        .prepare(
          "UPDATE inbound_job SET status = 'PROCESSING', locked_at = ?, attempts = attempts + 1, updated_at = ? WHERE id = ? AND status = 'PENDING'",
        )
        .run(now, now, row.id);
      if (Number(result.changes) === 1) {
        claimed.push({ ...row, status: "PROCESSING", attempts: row.attempts + 1, locked_at: now });
      }
    }
    return claimed;
  }

  finishInboundJob(id: string, note?: string): void {
    this.db
      .prepare("UPDATE inbound_job SET status = 'DONE', last_error = ?, locked_at = NULL, updated_at = ? WHERE id = ?")
      .run(note ?? null, isoNow(), id);
  }

  rejectInboundJob(id: string, errorCode: string): void {
    this.db
      .prepare(
        "UPDATE inbound_job SET status = 'REJECTED', last_error = ?, locked_at = NULL, updated_at = ? WHERE id = ?",
      )
      .run(errorCode, isoNow(), id);
  }

  /** 消息到达时没有匹配订阅：保留为 UNROUTED，订阅创建后可补发 */
  markInboundUnrouted(id: string): void {
    this.db
      .prepare(
        "UPDATE inbound_job SET status = 'UNROUTED', last_error = 'no_subscription', locked_at = NULL, updated_at = ? WHERE id = ?",
      )
      .run(isoNow(), id);
  }

  /** 把等待订阅的入站任务重新放回队列，返回补发条数 */
  requeueUnroutedInboundJobs(): number {
    const result = this.db
      .prepare(
        "UPDATE inbound_job SET status = 'PENDING', locked_at = NULL, next_retry_at = NULL, updated_at = ? WHERE status = 'UNROUTED'",
      )
      .run(isoNow());
    return Number(result.changes);
  }

  failInboundJob(id: string, error: string): void {
    const row = this.getInboundJob(id);
    if (!row) return;
    const dead = row.attempts >= row.max_attempts;
    this.db
      .prepare(
        "UPDATE inbound_job SET status = ?, next_retry_at = ?, last_error = ?, locked_at = NULL, updated_at = ? WHERE id = ?",
      )
      .run(
        dead ? "DEAD" : "PENDING",
        dead ? null : isoAfter(Math.min(2 ** row.attempts, 60) * 1000),
        error.slice(0, 500),
        isoNow(),
        id,
      );
  }

  // ------------------------------------------------------------ subscription
  listSubscriptions(activeOnly = false): SubscriptionRow[] {
    const sql = activeOnly
      ? "SELECT * FROM subscription WHERE active = 1 ORDER BY created_at ASC"
      : "SELECT * FROM subscription ORDER BY created_at ASC";
    return (this.db.prepare(sql).all() as unknown as SubscriptionRow[]).map((row) =>
      rowToSubscription(row, this.cipher),
    );
  }

  getSubscription(id: string): SubscriptionRow | undefined {
    const row = this.db.prepare("SELECT * FROM subscription WHERE id = ?").get(id) as
      | SubscriptionRow
      | undefined;
    return row ? rowToSubscription(row, this.cipher) : undefined;
  }

  createSubscription(url: string, secret: string, eventTypes: string[]): SubscriptionRow {
    const id = newId("sub");
    const now = isoNow();
    const encoded = JSON.stringify(eventTypes);
    this.db
      .prepare("INSERT INTO subscription (id, url, secret, event_types, active, created_at) VALUES (?, ?, ?, ?, 1, ?)")
      .run(id, url, this.cipher.encrypt(secret), encoded, now);
    return { id, url, secret, event_types: encoded, active: 1, created_at: now };
  }

  deleteSubscription(id: string): boolean {
    const result = this.db.prepare("DELETE FROM subscription WHERE id = ?").run(id);
    return Number(result.changes) > 0;
  }

  // --------------------------------------------------------------- delivery
  createDelivery(params: {
    subscriptionId: string;
    eventId: string;
    eventType: string;
    url: string;
    secret: string;
    body: string;
    maxAttempts: number;
  }): DeliveryRow {
    const id = newId("del");
    const now = isoNow();
    this.db
      .prepare(
        `INSERT INTO delivery
         (id, subscription_id, event_id, event_type, url, secret, body, status, attempts, max_attempts, created_at, updated_at)
         VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', 0, ?, ?, ?)`,
      )
      .run(
        id,
        params.subscriptionId,
        params.eventId,
        params.eventType,
        params.url,
        this.cipher.encrypt(params.secret),
        params.body,
        params.maxAttempts,
        now,
        now,
      );
    return {
      id,
      subscription_id: params.subscriptionId,
      event_id: params.eventId,
      event_type: params.eventType,
      url: params.url,
      secret: params.secret,
      body: params.body,
      status: "PENDING",
      attempts: 0,
      max_attempts: params.maxAttempts,
      next_retry_at: null,
      locked_at: null,
      last_error: null,
      created_at: now,
      updated_at: now,
    };
  }

  claimDeliveries(limit: number, leaseMs: number): DeliveryRow[] {
    const now = isoNow();
    this.db
      .prepare(
        "UPDATE delivery SET status = 'PENDING', locked_at = NULL, updated_at = ? WHERE status = 'PROCESSING' AND locked_at < ?",
      )
      .run(now, isoAfter(-leaseMs));
    const rows = this.db
      .prepare(
        "SELECT * FROM delivery WHERE status = 'PENDING' AND (next_retry_at IS NULL OR next_retry_at <= ?) ORDER BY created_at ASC LIMIT ?",
      )
      .all(now, limit) as unknown as DeliveryRow[];
    const claimed: DeliveryRow[] = [];
    for (const row of rows) {
      const result = this.db
        .prepare(
          "UPDATE delivery SET status = 'PROCESSING', locked_at = ?, attempts = attempts + 1, updated_at = ? WHERE id = ? AND status = 'PENDING'",
        )
        .run(now, now, row.id);
      if (Number(result.changes) === 1) {
        claimed.push({
          ...row,
          secret: this.cipher.decrypt(row.secret),
          status: "PROCESSING",
          attempts: row.attempts + 1,
          locked_at: now,
        });
      }
    }
    return claimed;
  }

  finishDelivery(id: string): void {
    this.db
      .prepare("UPDATE delivery SET status = 'DONE', locked_at = NULL, updated_at = ? WHERE id = ?")
      .run(isoNow(), id);
  }

  failDelivery(id: string, error: string): void {
    const row = this.db.prepare("SELECT * FROM delivery WHERE id = ?").get(id) as DeliveryRow | undefined;
    if (!row) return;
    const dead = row.attempts >= row.max_attempts;
    this.db
      .prepare(
        "UPDATE delivery SET status = ?, next_retry_at = ?, last_error = ?, locked_at = NULL, updated_at = ? WHERE id = ?",
      )
      .run(
        dead ? "DEAD" : "PENDING",
        dead ? null : isoAfter(Math.min(2 ** row.attempts, 60) * 1000),
        error.slice(0, 500),
        isoNow(),
        id,
      );
  }

  listDeliveries(params: { status?: string; limit: number }): DeliveryRow[] {
    if (params.status) {
      return this.db
        .prepare("SELECT * FROM delivery WHERE status = ? ORDER BY created_at DESC LIMIT ?")
        .all(params.status, params.limit) as unknown as DeliveryRow[];
    }
    return this.db
      .prepare("SELECT * FROM delivery ORDER BY created_at DESC LIMIT ?")
      .all(params.limit) as unknown as DeliveryRow[];
  }

  /** 死信手工重放：只有 DEAD 可被重置，重置后由 worker 重新投递 */
  replayDelivery(id: string): boolean {
    const result = this.db
      .prepare(
        `UPDATE delivery
         SET status = 'PENDING', attempts = 0, next_retry_at = NULL, locked_at = NULL, last_error = NULL, updated_at = ?
         WHERE id = ? AND status = 'DEAD'`,
      )
      .run(isoNow(), id);
    return Number(result.changes) === 1;
  }

  // ---------------------------------------------------------------- media
  createMedia(row: {
    id: string;
    mediaId: string;
    msgId?: string | null;
    mediaType: string;
    fileName?: string | null;
    contentType?: string | null;
    sizeBytes: number;
    filePath: string;
  }): MediaRow {
    const createdAt = isoNow();
    this.db
      .prepare(
        `INSERT INTO media
         (id, media_id, msg_id, media_type, file_name, content_type, size_bytes, file_path, created_at)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      )
      .run(
        row.id,
        row.mediaId,
        row.msgId ?? null,
        row.mediaType,
        row.fileName ?? null,
        row.contentType ?? null,
        row.sizeBytes,
        row.filePath,
        createdAt,
      );
    return {
      id: row.id,
      media_id: row.mediaId,
      msg_id: row.msgId ?? null,
      media_type: row.mediaType,
      file_name: row.fileName ?? null,
      content_type: row.contentType ?? null,
      size_bytes: row.sizeBytes,
      file_path: row.filePath,
      created_at: createdAt,
    };
  }

  getMedia(id: string): MediaRow | undefined {
    return this.db.prepare("SELECT * FROM media WHERE id = ?").get(id) as MediaRow | undefined;
  }

  // ---------------------------------------------------------- template card
  /** 模板卡片缓存（按 task_id upsert），供卡片交互回调后更新卡片状态 */
  saveTemplateCard(input: {
    taskId: string;
    chatId?: string | null;
    card: Record<string, unknown>;
  }): TemplateCardRow {
    const now = isoNow();
    this.db
      .prepare(
        `INSERT INTO template_card (task_id, chat_id, card_json, created_at, updated_at)
         VALUES (?, ?, ?, ?, ?)
         ON CONFLICT(task_id) DO UPDATE SET chat_id = excluded.chat_id, card_json = excluded.card_json, updated_at = excluded.updated_at`,
      )
      .run(input.taskId, input.chatId ?? null, JSON.stringify(input.card), now, now);
    return {
      task_id: input.taskId,
      chat_id: input.chatId ?? null,
      card_json: JSON.stringify(input.card),
      created_at: now,
      updated_at: now,
    };
  }

  getTemplateCard(taskId: string): TemplateCardRow | undefined {
    return this.db.prepare("SELECT * FROM template_card WHERE task_id = ?").get(taskId) as
      | TemplateCardRow
      | undefined;
  }

  // ----------------------------------------------------------- outbound job
  createOutboundJob(params: {
    requestId: string;
    caller: string;
    conversationKey?: string | null;
    toUser?: string | null;
    chatId?: string | null;
    text: string;
    markdown: boolean;
    mediaId?: string | null;
    mediaType?: string | null;
    fileName?: string | null;
    idempotencyScope?: string | null;
    idempotencyKey?: string | null;
    maxAttempts?: number;
  }): OutboundJobRow {
    const id = newId("out");
    const now = isoNow();
    const maxAttempts = params.maxAttempts ?? 5;
    this.db
      .prepare(
        `INSERT INTO outbound_job
         (id, request_id, caller, conversation_key, to_user, chat_id, text, markdown, media_id, media_type, file_name,
          idempotency_scope, idempotency_key, status, attempts, max_attempts, created_at, updated_at)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', 0, ?, ?, ?)`,
      )
      .run(
        id,
        params.requestId,
        params.caller,
        params.conversationKey ?? null,
        params.toUser ?? null,
        params.chatId ?? null,
        params.text,
        params.markdown ? 1 : 0,
        params.mediaId ?? null,
        params.mediaType ?? null,
        params.fileName ?? null,
        params.idempotencyScope ?? null,
        params.idempotencyKey ?? null,
        maxAttempts,
        now,
        now,
      );
    return {
      id,
      request_id: params.requestId,
      caller: params.caller,
      conversation_key: params.conversationKey ?? null,
      to_user: params.toUser ?? null,
      chat_id: params.chatId ?? null,
      text: params.text,
      markdown: params.markdown ? 1 : 0,
      media_id: params.mediaId ?? null,
      media_type: params.mediaType ?? null,
      file_name: params.fileName ?? null,
      idempotency_scope: params.idempotencyScope ?? null,
      idempotency_key: params.idempotencyKey ?? null,
      status: "PENDING",
      attempts: 0,
      max_attempts: maxAttempts,
      next_retry_at: null,
      locked_at: null,
      last_error: null,
      created_at: now,
      updated_at: now,
    };
  }

  claimOutboundJobs(limit: number, leaseMs: number): OutboundJobRow[] {
    const now = isoNow();
    this.db
      .prepare(
        "UPDATE outbound_job SET status = 'PENDING', locked_at = NULL, updated_at = ? WHERE status = 'PROCESSING' AND locked_at < ?",
      )
      .run(now, isoAfter(-leaseMs));
    const rows = this.db
      .prepare(
        "SELECT * FROM outbound_job WHERE status = 'PENDING' AND (next_retry_at IS NULL OR next_retry_at <= ?) ORDER BY created_at ASC LIMIT ?",
      )
      .all(now, limit) as unknown as OutboundJobRow[];
    const claimed: OutboundJobRow[] = [];
    for (const row of rows) {
      const result = this.db
        .prepare(
          "UPDATE outbound_job SET status = 'PROCESSING', locked_at = ?, attempts = attempts + 1, updated_at = ? WHERE id = ? AND status = 'PENDING'",
        )
        .run(now, now, row.id);
      if (Number(result.changes) === 1) {
        claimed.push({ ...row, status: "PROCESSING", attempts: row.attempts + 1, locked_at: now });
      }
    }
    return claimed;
  }

  finishOutboundJob(id: string): void {
    this.db
      .prepare("UPDATE outbound_job SET status = 'DONE', last_error = NULL, locked_at = NULL, updated_at = ? WHERE id = ?")
      .run(isoNow(), id);
  }

  failOutboundJob(id: string, error: string): void {
    const row = this.db.prepare("SELECT * FROM outbound_job WHERE id = ?").get(id) as OutboundJobRow | undefined;
    if (!row) return;
    const dead = row.attempts >= row.max_attempts;
    this.db
      .prepare(
        "UPDATE outbound_job SET status = ?, next_retry_at = ?, last_error = ?, locked_at = NULL, updated_at = ? WHERE id = ?",
      )
      .run(
        dead ? "DEAD" : "PENDING",
        dead ? null : isoAfter(Math.min(2 ** row.attempts, 60) * 1000),
        error.slice(0, 500),
        isoNow(),
        id,
      );
  }

  listOutboundJobs(params: {
    status?: string;
    limit: number;
    toUser?: string;
    conversationKey?: string;
    requestId?: string;
    from?: string;
    to?: string;
  }): OutboundJobRow[] {
    const clauses: string[] = [];
    const values: (string | number)[] = [];
    if (params.status) {
      clauses.push("status = ?");
      values.push(params.status);
    }
    if (params.toUser) {
      clauses.push("to_user = ?");
      values.push(params.toUser);
    }
    if (params.conversationKey) {
      clauses.push("conversation_key = ?");
      values.push(params.conversationKey);
    }
    if (params.requestId) {
      clauses.push("request_id = ?");
      values.push(params.requestId);
    }
    if (params.from) {
      clauses.push("created_at >= ?");
      values.push(params.from);
    }
    if (params.to) {
      clauses.push("created_at <= ?");
      values.push(params.to);
    }
    const where = clauses.length > 0 ? `WHERE ${clauses.join(" AND ")}` : "";
    values.push(params.limit);
    return this.db
      .prepare(`SELECT * FROM outbound_job ${where} ORDER BY created_at DESC LIMIT ?`)
      .all(...values) as unknown as OutboundJobRow[];
  }

  /** 死信手工重放：只有 DEAD 可被重置 */
  replayOutboundJob(id: string): boolean {
    const result = this.db
      .prepare(
        `UPDATE outbound_job
         SET status = 'PENDING', attempts = 0, next_retry_at = NULL, locked_at = NULL, last_error = NULL, updated_at = ?
         WHERE id = ? AND status = 'DEAD'`,
      )
      .run(isoNow(), id);
    return Number(result.changes) === 1;
  }

  // ------------------------------------------------------------------ audit
  recordAudit(input: AuditInput): void {
    this.db
      .prepare(
        `INSERT INTO audit_log
         (id, request_id, caller, action, resource, decision, result, error_code, latency_ms, detail, created_at)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      )
      .run(
        newId("audit"),
        input.requestId,
        input.caller,
        input.action,
        input.resource ?? null,
        input.decision,
        input.result,
        input.errorCode ?? null,
        input.latencyMs ?? null,
        input.detail ? JSON.stringify(input.detail).slice(0, 4000) : null,
        isoNow(),
      );
  }

  listAudit(params: {
    requestId?: string;
    caller?: string;
    action?: string;
    decision?: string;
    from?: string;
    to?: string;
    limit: number;
  }): Record<string, unknown>[] {
    const clauses: string[] = [];
    const values: (string | number)[] = [];
    if (params.requestId) {
      clauses.push("request_id = ?");
      values.push(params.requestId);
    }
    if (params.caller) {
      clauses.push("caller = ?");
      values.push(params.caller);
    }
    if (params.action) {
      clauses.push("action = ?");
      values.push(params.action);
    }
    if (params.decision) {
      clauses.push("decision = ?");
      values.push(params.decision);
    }
    if (params.from) {
      clauses.push("created_at >= ?");
      values.push(params.from);
    }
    if (params.to) {
      clauses.push("created_at <= ?");
      values.push(params.to);
    }
    const where = clauses.length > 0 ? `WHERE ${clauses.join(" AND ")}` : "";
    values.push(params.limit);
    return this.db
      .prepare(`SELECT * FROM audit_log ${where} ORDER BY created_at DESC LIMIT ?`)
      .all(...values) as unknown as Record<string, unknown>[];
  }

  // ------------------------------------------------------------ idempotency
  beginIdempotency(scope: string, key: string): IdempotencyState {
    const now = isoNow();
    const result = this.db
      .prepare(
        "INSERT OR IGNORE INTO idempotency (scope, idem_key, status, response, created_at, updated_at) VALUES (?, ?, 'IN_PROGRESS', NULL, ?, ?)",
      )
      .run(scope, key, now, now);
    if (Number(result.changes) > 0) return { state: "new" };
    const row = this.db
      .prepare("SELECT status, response FROM idempotency WHERE scope = ? AND idem_key = ?")
      .get(scope, key) as { status: string; response: string | null } | undefined;
    if (!row) return { state: "new" };
    if (row.status === "DONE" && row.response) {
      return { state: "done", response: JSON.parse(row.response) as unknown };
    }
    if (row.status === "FAILED" && row.response) {
      return { state: "failed", response: JSON.parse(row.response) as unknown };
    }
    return { state: "in_progress" };
  }

  completeIdempotency(scope: string, key: string, response: unknown): void {
    this.db
      .prepare("UPDATE idempotency SET status = 'DONE', response = ?, updated_at = ? WHERE scope = ? AND idem_key = ?")
      .run(JSON.stringify(response), isoNow(), scope, key);
  }

  /** 记录「已尝试但失败」的结果，同一幂等键重试时直接返回该失败，避免重复写入 */
  failIdempotency(scope: string, key: string, response: unknown): void {
    this.db
      .prepare("UPDATE idempotency SET status = 'FAILED', response = ?, updated_at = ? WHERE scope = ? AND idem_key = ?")
      .run(JSON.stringify(response), isoNow(), scope, key);
  }

  /** 仅在确认「请求未被执行」时释放幂等键，允许调用方原样重试 */
  releaseIdempotency(scope: string, key: string): void {
    this.db.prepare("DELETE FROM idempotency WHERE scope = ? AND idem_key = ?").run(scope, key);
  }

  // ---------------------------------------------------------------- kf cursor
  getKfCursor(openKfId: string): string | undefined {
    const row = this.db
      .prepare("SELECT cursor FROM kf_sync_cursor WHERE open_kf_id = ?")
      .get(openKfId) as { cursor?: string } | undefined;
    return row?.cursor;
  }

  setKfCursor(openKfId: string, cursor: string): void {
    this.db
      .prepare(
        `INSERT INTO kf_sync_cursor (open_kf_id, cursor, updated_at)
         VALUES (?, ?, ?)
         ON CONFLICT(open_kf_id) DO UPDATE SET cursor = excluded.cursor, updated_at = excluded.updated_at`,
      )
      .run(openKfId, cursor, isoNow());
  }

  // ----------------------------------------------------------- pending action
  createPendingAction(params: {
    requestId: string;
    caller: string;
    action: string;
    resource: string;
    payload: unknown;
    expiresAt: string;
  }): PendingActionRow {
    const id = newId("act");
    const now = isoNow();
    this.db
      .prepare(
        `INSERT INTO pending_action
         (id, request_id, caller, action, resource, payload, status, expires_at, created_at, updated_at)
         VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?)`,
      )
      .run(
        id,
        params.requestId,
        params.caller,
        params.action,
        params.resource,
        JSON.stringify(params.payload),
        params.expiresAt,
        now,
        now,
      );
    return {
      id,
      request_id: params.requestId,
      caller: params.caller,
      action: params.action,
      resource: params.resource,
      payload: JSON.stringify(params.payload),
      status: "PENDING",
      confirmed_by: null,
      confirmed_at: null,
      expires_at: params.expiresAt,
      result: null,
      error_code: null,
      created_at: now,
      updated_at: now,
    };
  }

  getPendingAction(id: string): PendingActionRow | undefined {
    return this.db.prepare("SELECT * FROM pending_action WHERE id = ?").get(id) as PendingActionRow | undefined;
  }

  listPendingActions(params: { status?: string; caller?: string; limit: number }): PendingActionRow[] {
    const where: string[] = [];
    const args: (string | number)[] = [];
    if (params.status) {
      where.push("status = ?");
      args.push(params.status);
    }
    if (params.caller) {
      where.push("caller = ?");
      args.push(params.caller);
    }
    const clause = where.length > 0 ? `WHERE ${where.join(" AND ")}` : "";
    args.push(params.limit);
    return this.db
      .prepare(`SELECT * FROM pending_action ${clause} ORDER BY created_at DESC LIMIT ?`)
      .all(...args) as unknown as PendingActionRow[];
  }

  /** 惰性过期：读取与确认前调用，参考时间可注入以便测试超时 */
  expirePendingActions(referenceTime = isoNow()): number {
    const result = this.db
      .prepare(
        "UPDATE pending_action SET status = 'EXPIRED', updated_at = ? WHERE status = 'PENDING' AND expires_at <= ?",
      )
      .run(referenceTime, referenceTime);
    return Number(result.changes);
  }

  /** 条件抢占：只有 PENDING 且未过期的记录能被确认，避免并发重复执行 */
  claimPendingAction(id: string, confirmedBy: string, referenceTime = isoNow()): boolean {
    const result = this.db
      .prepare(
        `UPDATE pending_action
         SET status = 'EXECUTING', confirmed_by = ?, confirmed_at = ?, updated_at = ?
         WHERE id = ? AND status = 'PENDING' AND expires_at > ?`,
      )
      .run(confirmedBy, referenceTime, referenceTime, id, referenceTime);
    return Number(result.changes) === 1;
  }

  /** 条件取消：只有 PENDING 且未过期的记录能被取消，重复取消不会覆盖终态 */
  cancelPendingAction(id: string, canceledBy: string, referenceTime = isoNow()): boolean {
    const result = this.db
      .prepare(
        `UPDATE pending_action
         SET status = 'CANCELED', confirmed_by = ?, confirmed_at = ?, updated_at = ?
         WHERE id = ? AND status = 'PENDING' AND expires_at > ?`,
      )
      .run(canceledBy, referenceTime, referenceTime, id, referenceTime);
    return Number(result.changes) === 1;
  }

  completePendingAction(
    id: string,
    params: { status: "SUCCEEDED" | "FAILED"; result: unknown; errorCode?: string | null },
  ): void {
    this.db
      .prepare(
        "UPDATE pending_action SET status = ?, result = ?, error_code = ?, updated_at = ? WHERE id = ?",
      )
      .run(
        params.status,
        JSON.stringify(params.result),
        params.errorCode ?? null,
        isoNow(),
        id,
      );
  }

  // ----------------------------------------------------------- resource acl
  createResourceAcl(caller: string, capability: string, resource: string): ResourceAclRow {
    const existing = this.db
      .prepare("SELECT * FROM resource_acl WHERE caller = ? AND capability = ? AND resource = ?")
      .get(caller, capability, resource) as ResourceAclRow | undefined;
    if (existing) return existing;
    const id = newId("acl");
    const now = isoNow();
    this.db
      .prepare("INSERT INTO resource_acl (id, caller, capability, resource, created_at) VALUES (?, ?, ?, ?, ?)")
      .run(id, caller, capability, resource, now);
    return { id, caller, capability, resource, created_at: now };
  }

  listResourceAcls(caller?: string): ResourceAclRow[] {
    if (caller) {
      return this.db
        .prepare("SELECT * FROM resource_acl WHERE caller = ? ORDER BY created_at DESC")
        .all(caller) as unknown as ResourceAclRow[];
    }
    return this.db
      .prepare("SELECT * FROM resource_acl ORDER BY created_at DESC")
      .all() as unknown as ResourceAclRow[];
  }

  deleteResourceAcl(id: string): boolean {
    const result = this.db.prepare("DELETE FROM resource_acl WHERE id = ?").run(id);
    return Number(result.changes) > 0;
  }

  /** 该调用方是否已为某个能力配置过资源白名单 */
  hasResourceAcls(caller: string, capability: string): boolean {
    const row = this.db
      .prepare("SELECT COUNT(*) AS n FROM resource_acl WHERE caller = ? AND capability = ?")
      .get(caller, capability) as { n: number } | undefined;
    return (row?.n ?? 0) > 0;
  }

  isResourceAllowed(caller: string, capability: string, resource: string): boolean {
    const row = this.db
      .prepare("SELECT 1 AS ok FROM resource_acl WHERE caller = ? AND capability = ? AND resource = ?")
      .get(caller, capability, resource) as { ok: number } | undefined;
    return Boolean(row);
  }

  // ------------------------------------------------------------- secret 迁移
  /**
   * 把历史明文 secret 加密，幂等，可在每次启动时调用。
   * 未配置密钥时不做任何事。
   */
  migrateSecrets(): { subscriptions: number; deliveries: number } {
    if (!this.cipher.enabled) return { subscriptions: 0, deliveries: 0 };

    let subscriptions = 0;
    const subRows = this.db.prepare("SELECT id, secret FROM subscription").all() as unknown as {
      id: string;
      secret: string;
    }[];
    for (const row of subRows) {
      if (isEncryptedSecret(row.secret)) continue;
      this.db
        .prepare("UPDATE subscription SET secret = ? WHERE id = ?")
        .run(this.cipher.encrypt(row.secret), row.id);
      subscriptions += 1;
    }

    let deliveries = 0;
    const deliveryRows = this.db.prepare("SELECT id, secret FROM delivery").all() as unknown as {
      id: string;
      secret: string;
    }[];
    for (const row of deliveryRows) {
      if (isEncryptedSecret(row.secret)) continue;
      this.db
        .prepare("UPDATE delivery SET secret = ? WHERE id = ?")
        .run(this.cipher.encrypt(row.secret), row.id);
      deliveries += 1;
    }

    return { subscriptions, deliveries };
  }

  // ---------------------------------------------------------------- cleanup
  /**
   * 清理终态数据。
   * - 入站/投递/占位操作按入站 TTL 与固定窗口清理
   * - 审计按留存天数清理（默认 180 天，可用 nowMs 注入参考时间便于测试）
   */
  cleanup(
    inboundTtlHours: number,
    options: { auditRetentionDays?: number; nowMs?: number } = {},
  ): { auditDeleted: number } {
    const nowMs = options.nowMs ?? Date.now();
    const cutoff = (ms: number): string => new Date(nowMs - ms).toISOString();

    const inboundCutoff = cutoff(inboundTtlHours * 3600 * 1000);
    this.db
      .prepare(
        "DELETE FROM inbound_job WHERE status IN ('DONE', 'REJECTED', 'DEAD', 'UNROUTED') AND created_at < ?",
      )
      .run(inboundCutoff);
    this.db
      .prepare("DELETE FROM delivery WHERE status IN ('DONE', 'DEAD') AND created_at < ?")
      .run(inboundCutoff);
    this.db
      .prepare("DELETE FROM outbound_job WHERE status IN ('DONE', 'DEAD') AND created_at < ?")
      .run(inboundCutoff);
    this.db
      .prepare("DELETE FROM idempotency WHERE created_at < ?")
      .run(cutoff(7 * 24 * 3600 * 1000));
    this.db
      .prepare(
        "DELETE FROM pending_action WHERE status IN ('SUCCEEDED', 'FAILED', 'EXPIRED', 'CANCELED') AND created_at < ?",
      )
      .run(cutoff(7 * 24 * 3600 * 1000));
    // 模板卡片缓存：24 小时后卡片交互回调已无法更新（企微限制），直接清理
    this.db
      .prepare("DELETE FROM template_card WHERE updated_at < ?")
      .run(cutoff(24 * 3600 * 1000));

    const auditDays = options.auditRetentionDays ?? 180;
    const auditResult = this.db
      .prepare("DELETE FROM audit_log WHERE created_at < ?")
      .run(cutoff(auditDays * 24 * 3600 * 1000));
    return { auditDeleted: Number(auditResult.changes) };
  }

  /** 关闭底层 SQLite；测试与服务优雅停机可用 */
  close(): void {
    this.db.close();
  }

  stats(): Record<string, unknown> {
    const inbound = this.db
      .prepare("SELECT status, COUNT(*) AS n FROM inbound_job GROUP BY status")
      .all() as unknown as { status: string; n: number }[];
    const delivery = this.db
      .prepare("SELECT status, COUNT(*) AS n FROM delivery GROUP BY status")
      .all() as unknown as { status: string; n: number }[];
    const outbound = this.db
      .prepare("SELECT status, COUNT(*) AS n FROM outbound_job GROUP BY status")
      .all() as unknown as { status: string; n: number }[];
    const subscriptions = this.db.prepare("SELECT COUNT(*) AS n FROM subscription WHERE active = 1").get() as
      | { n: number }
      | undefined;
    return {
      inbound: Object.fromEntries(inbound.map((r) => [r.status, r.n])),
      delivery: Object.fromEntries(delivery.map((r) => [r.status, r.n])),
      outbound: Object.fromEntries(outbound.map((r) => [r.status, r.n])),
      subscriptions: subscriptions?.n ?? 0,
    };
  }
}
