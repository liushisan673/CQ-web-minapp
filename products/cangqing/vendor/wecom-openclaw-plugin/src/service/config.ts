import crypto from "node:crypto";
import { expandScopes } from "./scopes.js";
import { parseEncryptionKey } from "./secret-cipher.js";

/** 调用方凭据：secret 用于验签调用方签发的 HS256 令牌 */
export type CallerConfig = {
  id: string;
  secret: string;
  scopes: string[];
  /** 可选：X-API-Key 认证凭据 */
  apiKey?: string;
  /** 可选：mTLS 终止后由可信代理写入的客户端主体标识 */
  mtlsSubject?: string;
  /** 首次接入自动生成的配置管理员；完成配置后可吊销 */
  setupOwner?: boolean;
};

export type ServiceConfig = {
  enabled: boolean;
  host: string;
  port: number;
  dbPath: string;
  callbackPath: string;
  tenantId: string;

  corpId: string;
  agentId: number;
  appSecret: string;
  callbackToken: string;
  encodingAESKey: string;

  dedupeTtlHours: number;
  callbackMaxSkewSeconds: number;
  maxInboundPerMinute: number;

  subscriptionMaxAttempts: number;
  subscriptionTimeoutMs: number;
  allowInsecureSubscriptions: boolean;

  callers: CallerConfig[];
  mcpStdioCaller: string;

  /** 可选：按能力覆盖 REST 限流（每分钟请求数），未配置时用内置默认值 */
  restRateLimits?: Record<string, number>;
  /** 可选：审计留存天数，默认 180 */
  auditRetentionDays?: number;
  /** 可选：订阅 secret 的加密密钥（32 字节 base64 或 64 位 hex），未配置时明文存储 */
  secretEncryptionKey?: string;
  /** 可选：智能文档机器人（robot-doc）apikey；配置后启用真实文档正文读取 */
  docRobotApiKey?: string;
  /** 可选：robot-doc 服务地址，默认官方地址 */
  docRobotBaseUrl?: string;
  /** 可选：智能机器人邮件（robot-mail）apikey；未配置时回落到 docRobotApiKey */
  botMailApiKey?: string;
  /** 可选：robot-mail 服务地址，默认官方地址 */
  botMailBaseUrl?: string;
  /** 可选：智能机器人日程（robot-schedule）apikey；未配置时回落到 docRobotApiKey */
  botScheduleApiKey?: string;
  /** 可选：robot-schedule 服务地址，默认官方地址 */
  botScheduleBaseUrl?: string;
  /** 可选：智能机器人待办（robot-todo）apikey；未配置时回落到 docRobotApiKey */
  botTodoApiKey?: string;
  /** 可选：robot-todo 服务地址，默认官方地址 */
  botTodoBaseUrl?: string;
  /** 可选：智能机器人会议（robot-meeting）apikey；未配置时回落到 docRobotApiKey */
  botMeetingApiKey?: string;
  /** 可选：robot-meeting 服务地址，默认官方地址 */
  botMeetingBaseUrl?: string;
  /** 可选：智能机器人通讯录（robot-contact）apikey；未配置时回落到 docRobotApiKey */
  botContactApiKey?: string;
  /** 可选：robot-contact 服务地址，默认官方地址 */
  botContactBaseUrl?: string;
  /** 可选：通讯录同步 secret；配置后通讯录写接口可用，未配置时回落 appSecret（仅可读可见范围） */
  contactsSecret?: string;
  /** 可选：通讯录本地索引缓存 TTL（秒），默认 300 */
  directoryCacheTtlSeconds?: number;
  /** 可选：人工确认卡片接收人（企微 userid）；为空时不发送卡片，仅保留管理端确认 */
  confirmApprovers?: string[];
  /** 可选：默认日历 cal_id；日程创建/查询未显式传 cal_id 时自动注入 */
  defaultCalId?: string;
  /** 可选：默认会议管理员 userid；创建会议/查询成员会议未传 userid 时自动注入 */
  defaultMeetingAdminUserid?: string;
  /**
   * 可选：资源台账是否跨调用方共享，默认 true。
   * 开启后 list/resolve 默认可看到本服务所有调用方创建的资源；
   * 关闭后按 caller 隔离（caller=all 需要 admin.manage）。
   * 自建应用与智能机器人拆成两个智能体、使用不同调用方时，必须保持共享。
   */
  resourceLedgerShared?: boolean;
  /** 可选：微信客服 secret；配置后启用客服能力 */
  kfSecret?: string;
  /** 可选：微信客服独立回调路径 */
  kfCallbackPath?: string;
  /** 可选：微信客服回调 Token 与 EncodingAESKey（必须成对配置） */
  kfCallbackToken?: string;
  kfEncodingAESKey?: string;
  /** 可选：智能机器人接入模式：callback = HTTP 回调（默认）/ ws = 长连接（WebSocket 入站） */
  botMode?: "callback" | "ws";
  /** 可选：智能机器人（aibot）发送凭据；配置后启用 Bot WS 发送能力 */
  botId?: string;
  botSecret?: string;
  /** 可选：智能机器人 WS 地址，默认官方地址 */
  botWsUrl?: string;
  /** 可选：智能机器人回调路径 */
  botCallbackPath?: string;
  /** 可选：智能机器人回调 Token 与 EncodingAESKey（必须成对配置） */
  botCallbackToken?: string;
  botEncodingAESKey?: string;
  /** 可选：允许的 aibotid 列表；配置后回调中不匹配的机器人被拒绝 */
  botIds?: string[];
  /** 可选：MCP 会话 TTL（秒），默认 1800 */
  mcpSessionTtlSeconds?: number;
  /** 可选：按 MCP 工具名覆盖限流（每分钟），0 表示不限制 */
  mcpRateLimits?: Record<string, number>;
  /** 是否信任反向代理注入的 mTLS 主体头，默认 false */
  trustMtlsHeader?: boolean;
  /** mTLS 主体头名称，默认 x-wecom-mtls-subject */
  mtlsHeader?: string;

  /** 入站媒体落盘目录，默认 ./data/media */
  mediaDir?: string;
  /** 单个媒体文件最大字节数，默认 20MB */
  mediaMaxBytes?: number;
  /** 单聊访问策略：open / allowlist / disabled，默认 open */
  dmPolicy?: InboundPolicyMode;
  /** 单聊白名单（企微 userid） */
  allowFrom?: string[];
  /** 群聊访问策略：open / allowlist / disabled，默认 open */
  groupPolicy?: InboundPolicyMode;
  /** 群聊白名单（chatid） */
  groupAllowFrom?: string[];
  /** 群内发送者白名单：{ chatid: [userid...] }；未配置的群沿用 groupPolicy */
  groupSenderAllowFrom?: Record<string, string[]>;
  /** 身份绑定模式：strict = 必须先绑定（默认）/ auto = 首次消息按模板自动建立绑定 */
  bindingMode?: BindingMode;
  /** 自动绑定的 subject_id 模板，必须包含 {userid}；支持 {userid} / {corpId} / {tenantId} */
  bindingSubjectTemplate?: string;
  /** 未绑定回执：off 关闭 / dm 仅单聊（默认）/ all 单聊与群聊 */
  unboundNotice?: UnboundNoticeScope;
  /** 同一用户未绑定回执最小间隔（秒），默认 86400 */
  unboundNoticeIntervalSeconds?: number;
  /** 单聊未绑定回执文案；留空使用内置文案 */
  unboundNoticeText?: string;
  /** L2 待确认操作有效期（秒），默认 900 */
  pendingActionTtlSeconds?: number;
  /** 智能表格读取时需要屏蔽的字段名（精确匹配） */
  smartsheetFieldBlacklist?: string[];
  /** 文档正文敏感词黑名单（精确匹配，命中替换为 [REDACTED]） */
  docRedactTerms?: string[];
  /** 智能表格非文本字段便捷转换，默认开启；false 时非文本字段只接受官方原始数组 */
  smartsheetCoerce?: boolean;
  /** 启动期自检模式：off 不探测 / warn 失败仅告警（默认）/ strict 失败拒绝启动 */
  startupProbe?: "off" | "warn" | "strict";
  /** 订阅创建时对目标 URL 做可达性预检（HEAD/GET），失败仅告警，默认关闭 */
  subscriptionProbe?: boolean;
  /** 允许的跨域来源（本地 HTML 控制台直连用），默认 `*`；配置 off/none 关闭 CORS */
  corsOrigin?: string;
  /** 可选：对外公网地址（如 https://example.com/wecom-svc），用于向导展示回调 URL */
  publicBaseUrl?: string;
};

export type InboundPolicyMode = "open" | "allowlist" | "disabled";

export type BindingMode = "strict" | "auto";

export type UnboundNoticeScope = "off" | "dm" | "all";

const CALLER_ID_PATTERN = /^[a-zA-Z0-9._-]{1,64}$/;

function readString(env: NodeJS.ProcessEnv, name: string, fallback = ""): string {
  const value = env[name];
  return typeof value === "string" ? value.trim() : fallback;
}

function readInt(env: NodeJS.ProcessEnv, name: string, fallback: number): number {
  const raw = readString(env, name);
  if (!raw) return fallback;
  const parsed = Number(raw);
  if (!Number.isFinite(parsed) || parsed <= 0) {
    throw new Error(`${name} 必须是正整数，当前值：${raw}`);
  }
  return Math.floor(parsed);
}

function readBool(env: NodeJS.ProcessEnv, name: string, fallback: boolean): boolean {
  const raw = readString(env, name).toLowerCase();
  if (!raw) return fallback;
  if (["1", "true", "yes", "on"].includes(raw)) return true;
  if (["0", "false", "no", "off"].includes(raw)) return false;
  throw new Error(`${name} 必须是布尔值（true/false），当前值：${raw}`);
}

export function parseCsv(raw: string): string[] {
  if (!raw) return [];
  const seen = new Set<string>();
  const values: string[] = [];
  for (const item of raw.split(",")) {
    const value = item.trim();
    if (!value || seen.has(value)) continue;
    seen.add(value);
    values.push(value);
  }
  return values;
}

export function parseBindingMode(raw: string): BindingMode {
  const value = raw.trim().toLowerCase();
  if (!value) return "strict";
  if (value === "strict" || value === "auto") return value;
  throw new Error(`WECOM_BINDING_MODE 必须是 strict / auto，当前值：${raw}`);
}

export function parsePolicy(raw: string, name: string, fallback: InboundPolicyMode): InboundPolicyMode {
  const value = raw.trim().toLowerCase();
  if (!value) return fallback;
  if (value === "open" || value === "allowlist" || value === "disabled") {
    return value;
  }
  throw new Error(`${name} 必须是 open / allowlist / disabled，当前值：${raw}`);
}

function parseStartupProbe(raw: string): "off" | "warn" | "strict" {
  const value = raw.trim().toLowerCase();
  if (!value) return "warn";
  if (value === "off" || value === "warn" || value === "strict") return value;
  throw new Error("WECOM_STARTUP_PROBE 必须是 off / warn / strict，当前值：" + raw);
}

function parseBotMode(raw: string): "callback" | "ws" {
  const value = raw.trim().toLowerCase();
  if (!value) return "callback";
  if (value === "callback" || value === "ws") return value;
  throw new Error("WECOM_BOT_MODE 必须是 callback / ws，当前值：" + raw);
}

function parseUnboundNotice(raw: string): UnboundNoticeScope {
  const value = raw.trim().toLowerCase();
  if (!value) return "dm";
  if (value === "off" || value === "dm" || value === "all") return value;
  throw new Error("WECOM_UNBOUND_NOTICE 必须是 off / dm / all，当前值：" + raw);
}

function parseGroupSenderAllow(raw: string): Record<string, string[]> | undefined {
  if (!raw) return undefined;
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    throw new Error("WECOM_GROUP_SENDER_ALLOW 必须是合法 JSON 对象");
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("WECOM_GROUP_SENDER_ALLOW 必须是 JSON 对象");
  }
  const result: Record<string, string[]> = {};
  for (const [chatId, value] of Object.entries(parsed as Record<string, unknown>)) {
    if (!chatId.trim()) continue;
    if (!Array.isArray(value)) {
      throw new Error(`WECOM_GROUP_SENDER_ALLOW.${chatId} 必须是字符串数组`);
    }
    const users = value.map((item) => String(item).trim()).filter(Boolean);
    if (users.length === 0) continue;
    result[chatId.trim()] = users;
  }
  return Object.keys(result).length > 0 ? result : undefined;
}

export function parseCallers(raw: string): CallerConfig[] {
  if (!raw) return [];
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    throw new Error("WECOM_SERVICE_CALLERS 必须是合法 JSON 数组");
  }
  if (!Array.isArray(parsed)) {
    throw new Error("WECOM_SERVICE_CALLERS 必须是 JSON 数组");
  }
  const seen = new Set<string>();
  const seenApiKeys = new Set<string>();
  const seenMtls = new Set<string>();
  return parsed.map((item, index) => {
    const record = item as Record<string, unknown>;
    const id = String(record?.id ?? "").trim();
    const secret = String(record?.secret ?? "");
    const scopes = expandScopes(
      Array.isArray(record?.scopes) ? record.scopes.map((s) => String(s).trim()).filter(Boolean) : [],
    );
    const apiKey = String(record?.api_key ?? "").trim();
    const mtlsSubject = String(record?.mtls_subject ?? "").trim();
    if (!CALLER_ID_PATTERN.test(id)) {
      throw new Error(`WECOM_SERVICE_CALLERS[${index}].id 非法：${id || "(空)"}`);
    }
    if (seen.has(id)) {
      throw new Error(`WECOM_SERVICE_CALLERS 中存在重复 id：${id}`);
    }
    if (secret.length < 16) {
      throw new Error(`调用方 ${id} 的 secret 至少 16 个字符`);
    }
    if (apiKey && apiKey.length < 16) {
      throw new Error(`调用方 ${id} 的 api_key 至少 16 个字符`);
    }
    if (apiKey && seenApiKeys.has(apiKey)) {
      throw new Error("WECOM_SERVICE_CALLERS 中存在重复 api_key");
    }
    if (mtlsSubject.length > 128) {
      throw new Error(`调用方 ${id} 的 mtls_subject 过长`);
    }
    if (mtlsSubject && seenMtls.has(mtlsSubject)) {
      throw new Error("WECOM_SERVICE_CALLERS 中存在重复 mtls_subject");
    }
    if (scopes.length === 0) {
      throw new Error(`调用方 ${id} 未配置任何 scope`);
    }
    seen.add(id);
    if (apiKey) seenApiKeys.add(apiKey);
    if (mtlsSubject) seenMtls.add(mtlsSubject);
    return {
      id,
      secret,
      scopes,
      ...(apiKey ? { apiKey } : {}),
      ...(mtlsSubject ? { mtlsSubject } : {}),
    };
  });
}

function parseApprovers(raw: string): string[] {
  if (!raw) return [];
  const seen = new Set<string>();
  const values: string[] = [];
  for (const item of raw.split(",")) {
    const value = item.trim();
    if (!value || seen.has(value)) continue;
    if (value.length > 128) {
      throw new Error("WECOM_CONFIRM_APPROVERS 中的 userid 过长");
    }
    seen.add(value);
    values.push(value);
  }
  if (values.length > 20) {
    throw new Error("WECOM_CONFIRM_APPROVERS 最多 20 个");
  }
  return values;
}

function parseRateLimits(
  raw: string,
  name = "WECOM_REST_RATE_LIMITS",
): Record<string, number> | undefined {
  if (!raw) return undefined;
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    throw new Error(`${name} 必须是合法 JSON 对象`);
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error(`${name} 必须是 JSON 对象`);
  }
  const limits: Record<string, number> = {};
  for (const [key, value] of Object.entries(parsed as Record<string, unknown>)) {
    const limit = Number(value);
    if (!Number.isFinite(limit) || limit < 0) {
      throw new Error(`${name}.${key} 必须是非负数字`);
    }
    limits[key] = Math.floor(limit);
  }
  return limits;
}

export function loadConfig(env: NodeJS.ProcessEnv = process.env): ServiceConfig {
  // 服务默认启用：企业配置缺失时仍然启动，由 setup 工具/向导补齐后再生效
  const enabled = readBool(env, "WECOM_ENABLED", true);
  const callers = parseCallers(readString(env, "WECOM_SERVICE_CALLERS"));
  const encodingAESKey = readString(env, "WECOM_ENCODING_AES_KEY");

  const config: ServiceConfig = {
    enabled,
    host: readString(env, "WECOM_SERVICE_HOST", "0.0.0.0"),
    port: readInt(env, "WECOM_SERVICE_PORT", 8787),
    dbPath: readString(env, "WECOM_SERVICE_DB", "./data/wecom-service.db"),
    callbackPath: readString(env, "WECOM_CALLBACK_PATH", "/wecom/callback"),
    tenantId: readString(env, "WECOM_TENANT_ID") || readString(env, "WECOM_CORP_ID"),

    corpId: readString(env, "WECOM_CORP_ID"),
    agentId: readInt(env, "WECOM_AGENT_ID", 0),
    appSecret: readString(env, "WECOM_APP_SECRET"),
    callbackToken: readString(env, "WECOM_CALLBACK_TOKEN"),
    encodingAESKey,

    dedupeTtlHours: readInt(env, "WECOM_DEDUPE_TTL_HOURS", 72),
    callbackMaxSkewSeconds: readInt(env, "WECOM_CALLBACK_MAX_SKEW_SECONDS", 300),
    maxInboundPerMinute: readInt(env, "WECOM_MAX_INBOUND_PER_MINUTE", 30),

    subscriptionMaxAttempts: readInt(env, "WECOM_SUBSCRIPTION_MAX_ATTEMPTS", 5),
    subscriptionTimeoutMs: readInt(env, "WECOM_SUBSCRIPTION_TIMEOUT_MS", 5000),
    allowInsecureSubscriptions: readBool(env, "WECOM_ALLOW_INSECURE_SUBSCRIPTIONS", false),

    callers,
    mcpStdioCaller: readString(env, "WECOM_MCP_STDIO_CALLER", "local"),

    restRateLimits: parseRateLimits(readString(env, "WECOM_REST_RATE_LIMITS")),
    auditRetentionDays: readInt(env, "WECOM_AUDIT_RETENTION_DAYS", 180),
    secretEncryptionKey: readString(env, "WECOM_SECRET_ENCRYPTION_KEY") || undefined,
    docRobotApiKey: readString(env, "WECOM_DOC_ROBOT_APIKEY") || undefined,
    docRobotBaseUrl: readString(env, "WECOM_DOC_ROBOT_BASE_URL") || undefined,
    botMailApiKey: readString(env, "WECOM_BOT_MAIL_APIKEY") || undefined,
    botMailBaseUrl: readString(env, "WECOM_BOT_MAIL_BASE_URL") || undefined,
    botScheduleApiKey: readString(env, "WECOM_BOT_SCHEDULE_APIKEY") || undefined,
    botScheduleBaseUrl: readString(env, "WECOM_BOT_SCHEDULE_BASE_URL") || undefined,
    botTodoApiKey: readString(env, "WECOM_BOT_TODO_APIKEY") || undefined,
    botTodoBaseUrl: readString(env, "WECOM_BOT_TODO_BASE_URL") || undefined,
    botMeetingApiKey: readString(env, "WECOM_BOT_MEETING_APIKEY") || undefined,
    botMeetingBaseUrl: readString(env, "WECOM_BOT_MEETING_BASE_URL") || undefined,
    botContactApiKey: readString(env, "WECOM_BOT_CONTACT_APIKEY") || undefined,
    botContactBaseUrl: readString(env, "WECOM_BOT_CONTACT_BASE_URL") || undefined,
    contactsSecret: readString(env, "WECOM_CONTACTS_SECRET") || undefined,
    directoryCacheTtlSeconds: readInt(env, "WECOM_DIRECTORY_CACHE_TTL_SECONDS", 300),
    confirmApprovers: parseApprovers(readString(env, "WECOM_CONFIRM_APPROVERS")),
    defaultCalId: readString(env, "WECOM_DEFAULT_CAL_ID") || undefined,
    defaultMeetingAdminUserid:
      readString(env, "WECOM_DEFAULT_MEETING_ADMIN_USERID") || undefined,
    resourceLedgerShared: readBool(env, "WECOM_RESOURCE_LEDGER_SHARED", true),
    kfSecret: readString(env, "WECOM_KF_SECRET") || undefined,
    kfCallbackPath: readString(env, "WECOM_KF_CALLBACK_PATH", "/wecom/kf/callback"),
    kfCallbackToken: readString(env, "WECOM_KF_CALLBACK_TOKEN") || undefined,
    kfEncodingAESKey: readString(env, "WECOM_KF_ENCODING_AES_KEY") || undefined,

    botMode: parseBotMode(readString(env, "WECOM_BOT_MODE")),
    botId: readString(env, "WECOM_BOT_ID") || undefined,
    botSecret: readString(env, "WECOM_BOT_SECRET") || undefined,
    botWsUrl: readString(env, "WECOM_BOT_WS_URL") || undefined,
    botCallbackPath: readString(env, "WECOM_BOT_CALLBACK_PATH", "/wecom/bot/callback"),
    botCallbackToken: readString(env, "WECOM_BOT_CALLBACK_TOKEN") || undefined,
    botEncodingAESKey: readString(env, "WECOM_BOT_ENCODING_AES_KEY") || undefined,
    botIds: parseCsv(readString(env, "WECOM_BOT_IDS")),

    mcpSessionTtlSeconds: readInt(env, "WECOM_MCP_SESSION_TTL_SECONDS", 1800),
    mcpRateLimits: parseRateLimits(readString(env, "WECOM_MCP_RATE_LIMITS"), "WECOM_MCP_RATE_LIMITS"),
    trustMtlsHeader: readBool(env, "WECOM_TRUST_MTLS_HEADER", false),
    mtlsHeader: readString(env, "WECOM_MTLS_HEADER", "x-wecom-mtls-subject").toLowerCase(),

    mediaDir: readString(env, "WECOM_MEDIA_DIR", "./data/media"),
    mediaMaxBytes: readInt(env, "WECOM_MEDIA_MAX_BYTES", 20 * 1024 * 1024),
    dmPolicy: parsePolicy(readString(env, "WECOM_DM_POLICY"), "WECOM_DM_POLICY", "open"),
    allowFrom: parseCsv(readString(env, "WECOM_ALLOW_FROM")),
    groupPolicy: parsePolicy(readString(env, "WECOM_GROUP_POLICY"), "WECOM_GROUP_POLICY", "open"),
    groupAllowFrom: parseCsv(readString(env, "WECOM_GROUP_ALLOW_FROM")),
    groupSenderAllowFrom: parseGroupSenderAllow(readString(env, "WECOM_GROUP_SENDER_ALLOW")),
    bindingMode: parseBindingMode(readString(env, "WECOM_BINDING_MODE")),
    bindingSubjectTemplate: readString(env, "WECOM_BINDING_SUBJECT_TEMPLATE", "{userid}"),
    unboundNotice: parseUnboundNotice(readString(env, "WECOM_UNBOUND_NOTICE")),
    unboundNoticeIntervalSeconds: readInt(env, "WECOM_UNBOUND_NOTICE_INTERVAL_SECONDS", 86400),
    unboundNoticeText: readString(env, "WECOM_UNBOUND_NOTICE_TEXT") || undefined,
    pendingActionTtlSeconds: readInt(env, "WECOM_PENDING_ACTION_TTL_SECONDS", 900),
    smartsheetFieldBlacklist: parseCsv(readString(env, "WECOM_SMARTSHEET_FIELD_BLACKLIST")),
    docRedactTerms: parseCsv(readString(env, "WECOM_DOC_REDACT_TERMS")),
    smartsheetCoerce: readBool(env, "WECOM_SMARTSHEET_COERCE", true),
    startupProbe: parseStartupProbe(readString(env, "WECOM_STARTUP_PROBE")),
    subscriptionProbe: readBool(env, "WECOM_SUBSCRIPTION_PROBE", false),
    corsOrigin: (() => {
      const raw = readString(env, "WECOM_CORS_ORIGIN", "*");
      return ["off", "none", "false", "0"].includes(raw.toLowerCase()) ? "" : raw;
    })(),
    publicBaseUrl: readString(env, "WECOM_PUBLIC_BASE_URL").replace(/\/+$/, "") || undefined,
  };

  // 密钥长度错误属于启动期误配，直接失败而不是带病运行
  if (config.secretEncryptionKey) {
    parseEncryptionKey(config.secretEncryptionKey);
  }

  validateConfig(config);
  return config;
}

export function validateConfig(config: ServiceConfig): void {
  if (config.kfEncodingAESKey && config.kfEncodingAESKey.length !== 43) {
    throw new Error("WECOM_KF_ENCODING_AES_KEY 必须为 43 位");
  }
  if (Boolean(config.kfCallbackToken) !== Boolean(config.kfEncodingAESKey)) {
    throw new Error("WECOM_KF_CALLBACK_TOKEN 与 WECOM_KF_ENCODING_AES_KEY 必须同时配置");
  }
  if ((config.kfCallbackPath ?? "").length > 0 && !config.kfCallbackPath!.startsWith("/")) {
    throw new Error("WECOM_KF_CALLBACK_PATH 必须以 / 开头");
  }

  if (config.botEncodingAESKey && config.botEncodingAESKey.length !== 43) {
    throw new Error("WECOM_BOT_ENCODING_AES_KEY 必须为 43 位");
  }
  if (Boolean(config.botCallbackToken) !== Boolean(config.botEncodingAESKey)) {
    throw new Error("WECOM_BOT_CALLBACK_TOKEN 与 WECOM_BOT_ENCODING_AES_KEY 必须同时配置");
  }
  if ((config.botCallbackPath ?? "").length > 0 && !config.botCallbackPath!.startsWith("/")) {
    throw new Error("WECOM_BOT_CALLBACK_PATH 必须以 / 开头");
  }
  if (Boolean(config.botId) !== Boolean(config.botSecret)) {
    throw new Error("WECOM_BOT_ID 与 WECOM_BOT_SECRET 必须同时配置");
  }
  if (config.unboundNoticeText && config.unboundNoticeText.length > 500) {
    throw new Error("WECOM_UNBOUND_NOTICE_TEXT 不能超过 500 字符");
  }
  if (config.bindingMode === "auto" && !(config.bindingSubjectTemplate ?? "").includes("{userid}")) {
    throw new Error("WECOM_BINDING_SUBJECT_TEMPLATE 必须包含 {userid}，避免不同成员映射到同一主体");
  }

  if (config.encodingAESKey && config.encodingAESKey.length !== 43) {
    throw new Error("WECOM_ENCODING_AES_KEY 必须为 43 位");
  }
  if (!config.callbackPath.startsWith("/")) {
    throw new Error("WECOM_CALLBACK_PATH 必须以 / 开头");
  }
  // 企业配置允许缺失：首次接入由 setup 工具/向导补齐，缺失只影响对应通道可用性
  if (config.callers.length === 0) {
    console.warn("[wecom-service] 尚未配置调用方：REST/MCP 仅可通过一次性 setup 码进入配置");
  }
}

/** 自建应用出站是否具备最小凭据（消息/业务接口） */
export function isAppConfigured(config: ServiceConfig): boolean {
  return Boolean(config.corpId && config.agentId && config.appSecret);
}

/** 自建应用入站（回调验签）是否具备完整凭据 */
export function isAppInboundConfigured(config: ServiceConfig): boolean {
  return Boolean(
    config.corpId && config.callbackToken && config.encodingAESKey?.length === 43,
  );
}

/** 至少有一个可用平面即视为“已配置”，用于向导判断是否还需要首次引导 */
export function isServiceConfigured(config: ServiceConfig): boolean {
  return Boolean(
    isAppConfigured(config) ||
      (config.botId && config.botSecret) ||
      config.docRobotApiKey ||
      (config.corpId && config.kfSecret),
  );
}

/** 仅用于本地调试：生成一个随机调用方密钥 */
export function generateCallerSecret(): string {
  return crypto.randomBytes(24).toString("base64url");
}
