import {
  parseBindingMode,
  parseCallers,
  parsePolicy,
  type ServiceConfig,
} from "./config.js";
import type { SettingEntry } from "./store.js";

/**
 * 首次接入配置的字段注册表。
 *
 * - env 只作为兜底：DB 里有的键覆盖 env，没配的键仍从 env 读取；
 * - secret 字段在 store 层加密，接口只回显掩码；
 * - `apply` 负责把字符串转换成 ServiceConfig 字段，并做单字段校验，
 *   校验失败直接返回 400，不会把坏值写进库。
 */

export type SettingFieldType = "text" | "password" | "number" | "select" | "csv" | "json";

export type SettingGroupId = "app" | "bot" | "kf" | "robot" | "inbound" | "defaults";

export type SettingField = {
  key: string;
  env: string;
  group: SettingGroupId;
  label: string;
  type: SettingFieldType;
  secret?: boolean;
  options?: string[];
  hint?: string;
  /** 让服务跑起来的最小必填项；其余字段前端会归入"可选配置"折叠区 */
  required?: boolean;
  apply: (config: ServiceConfig, raw: string) => void;
};

export const SETTING_GROUPS: { id: SettingGroupId; label: string; hint: string }[] = [
  {
    id: "app",
    label: "自建应用",
    hint: "企业微信后台 → 应用管理 → 自建 → 应用详情；用于应用消息、通讯录、文档、邮件、日程、会议、审批、打卡、汇报、人事",
  },
  {
    id: "bot",
    label: "智能机器人",
    hint: "企业微信后台 → 智能机器人 → 开发配置；用于机器人侧文档、表格、邮件、日程、会议、待办、通讯录",
  },
  {
    id: "kf",
    label: "微信客服",
    hint: "企业微信后台 → 微信客服 → API；需要独立 Secret，与自建应用 Secret 不同",
  },
  {
    id: "robot",
    label: "机器人能力 apikey",
    hint: "官方 v2/bot/* MCP 每个能力一把独立 apikey；只有文档 apikey 时其余能力会回落到它",
  },
  {
    id: "inbound",
    label: "入站策略",
    hint: "控制谁可以给应用/机器人发消息，以及首次消息是否自动绑定身份",
  },
  {
    id: "defaults",
    label: "默认值与确认人",
    hint: "调用方未显式传参时自动补齐的默认上下文，以及 L2 高风险操作的确认人",
  },
];

function positiveInt(raw: string, label: string): number {
  const value = Number(raw);
  if (!Number.isFinite(value) || value <= 0) {
    throw new Error(`${label} 必须是正整数`);
  }
  return Math.floor(value);
}

function selectOf(raw: string, options: string[], label: string): string {
  const value = raw.trim().toLowerCase();
  if (!options.includes(value)) {
    throw new Error(`${label} 必须是 ${options.join(" / ")}`);
  }
  return value;
}

export const SETTING_FIELDS: SettingField[] = [
  // ---------------------------------------------------------------- 自建应用
  {
    key: "corp_id",
    env: "WECOM_CORP_ID",
    group: "app",
    label: "企业 ID（CorpID）",
    type: "text",
    required: true,
    hint: "企业微信后台 → 我的企业 → 企业信息 → 企业 ID",
    apply: (config, raw) => {
      config.corpId = raw.trim();
    },
  },
  {
    key: "agent_id",
    env: "WECOM_AGENT_ID",
    group: "app",
    label: "应用 AgentId",
    type: "number",
    required: true,
    hint: "自建应用详情页顶部的 AgentId",
    apply: (config, raw) => {
      config.agentId = positiveInt(raw, "应用 AgentId");
    },
  },
  {
    key: "app_secret",
    env: "WECOM_APP_SECRET",
    group: "app",
    label: "应用 Secret",
    type: "password",
    required: true,
    secret: true,
    hint: "自建应用详情页 → Secret；泄露后需在企业微信后台重置",
    apply: (config, raw) => {
      config.appSecret = raw;
    },
  },
  {
    key: "callback_token",
    env: "WECOM_CALLBACK_TOKEN",
    group: "app",
    label: "回调 Token",
    type: "password",
    secret: true,
    hint: "接收消息服务器配置 → Token，需与企微后台完全一致",
    apply: (config, raw) => {
      config.callbackToken = raw;
    },
  },
  {
    key: "encoding_aes_key",
    env: "WECOM_ENCODING_AES_KEY",
    group: "app",
    label: "回调 EncodingAESKey",
    type: "password",
    secret: true,
    hint: "接收消息服务器配置 → EncodingAESKey，固定 43 位",
    apply: (config, raw) => {
      if (raw.length !== 43) throw new Error("回调 EncodingAESKey 必须为 43 位");
      config.encodingAESKey = raw;
    },
  },
  {
    key: "tenant_id",
    env: "WECOM_TENANT_ID",
    group: "app",
    label: "租户标识（可选）",
    type: "text",
    hint: "留空时使用企业 ID；用于把本服务的数据与其他租户区分",
    apply: (config, raw) => {
      config.tenantId = raw.trim();
    },
  },
  {
    key: "contacts_secret",
    env: "WECOM_CONTACTS_SECRET",
    group: "app",
    label: "通讯录同步 Secret（可选）",
    type: "password",
    secret: true,
    hint: "通讯录同步助手 Secret；留空时回落到应用 Secret（只能读取应用可见范围）",
    apply: (config, raw) => {
      config.contactsSecret = raw;
    },
  },
  {
    key: "public_base_url",
    env: "WECOM_PUBLIC_BASE_URL",
    group: "app",
    label: "对外公网地址（可选）",
    type: "text",
    hint: "例如 https://example.com/wecom-svc；只用于向导展示完整回调 URL，不影响监听",
    apply: (config, raw) => {
      config.publicBaseUrl = raw.replace(/\/+$/, "") || undefined;
    },
  },

  // ------------------------------------------------------------ 智能机器人
  {
    key: "bot_mode",
    env: "WECOM_BOT_MODE",
    group: "bot",
    label: "接入模式",
    type: "select",
    options: ["callback", "ws"],
    hint: "ws = 长连接（推荐，无需公网回调）；callback = HTTP 回调",
    apply: (config, raw) => {
      config.botMode = selectOf(raw, ["callback", "ws"], "接入模式") as "callback" | "ws";
    },
  },
  {
    key: "bot_id",
    env: "WECOM_BOT_ID",
    group: "bot",
    label: "机器人 ID",
    type: "password",
    secret: true,
    apply: (config, raw) => {
      config.botId = raw;
    },
  },
  {
    key: "bot_secret",
    env: "WECOM_BOT_SECRET",
    group: "bot",
    label: "机器人 Secret",
    type: "password",
    secret: true,
    apply: (config, raw) => {
      config.botSecret = raw;
    },
  },
  {
    key: "bot_callback_token",
    env: "WECOM_BOT_CALLBACK_TOKEN",
    group: "bot",
    label: "机器人回调 Token（callback 模式）",
    type: "password",
    secret: true,
    apply: (config, raw) => {
      config.botCallbackToken = raw;
    },
  },
  {
    key: "bot_encoding_aes_key",
    env: "WECOM_BOT_ENCODING_AES_KEY",
    group: "bot",
    label: "机器人回调 EncodingAESKey（callback 模式）",
    type: "password",
    secret: true,
    apply: (config, raw) => {
      if (raw.length !== 43) throw new Error("机器人回调 EncodingAESKey 必须为 43 位");
      config.botEncodingAESKey = raw;
    },
  },

  // ---------------------------------------------------------------- 微信客服
  {
    key: "kf_secret",
    env: "WECOM_KF_SECRET",
    group: "kf",
    label: "微信客服 Secret",
    type: "password",
    secret: true,
    apply: (config, raw) => {
      config.kfSecret = raw;
    },
  },
  {
    key: "kf_callback_token",
    env: "WECOM_KF_CALLBACK_TOKEN",
    group: "kf",
    label: "客服回调 Token",
    type: "password",
    secret: true,
    apply: (config, raw) => {
      config.kfCallbackToken = raw;
    },
  },
  {
    key: "kf_encoding_aes_key",
    env: "WECOM_KF_ENCODING_AES_KEY",
    group: "kf",
    label: "客服回调 EncodingAESKey",
    type: "password",
    secret: true,
    apply: (config, raw) => {
      if (raw.length !== 43) throw new Error("客服回调 EncodingAESKey 必须为 43 位");
      config.kfEncodingAESKey = raw;
    },
  },

  // ------------------------------------------------------- 机器人能力 apikey
  {
    key: "doc_robot_apikey",
    env: "WECOM_DOC_ROBOT_APIKEY",
    group: "robot",
    label: "文档 apikey（v2/bot/doc）",
    type: "password",
    secret: true,
    hint: "同时作为智能表格、以及其余机器人能力的回落 apikey",
    apply: (config, raw) => {
      config.docRobotApiKey = raw;
    },
  },
  {
    key: "bot_mail_apikey",
    env: "WECOM_BOT_MAIL_APIKEY",
    group: "robot",
    label: "邮件 apikey（v2/bot/mail）",
    type: "password",
    secret: true,
    apply: (config, raw) => {
      config.botMailApiKey = raw;
    },
  },
  {
    key: "bot_schedule_apikey",
    env: "WECOM_BOT_SCHEDULE_APIKEY",
    group: "robot",
    label: "日程 apikey（v2/bot/schedule）",
    type: "password",
    secret: true,
    apply: (config, raw) => {
      config.botScheduleApiKey = raw;
    },
  },
  {
    key: "bot_todo_apikey",
    env: "WECOM_BOT_TODO_APIKEY",
    group: "robot",
    label: "待办 apikey（v2/bot/todo）",
    type: "password",
    secret: true,
    apply: (config, raw) => {
      config.botTodoApiKey = raw;
    },
  },
  {
    key: "bot_meeting_apikey",
    env: "WECOM_BOT_MEETING_APIKEY",
    group: "robot",
    label: "会议 apikey（v2/bot/meeting）",
    type: "password",
    secret: true,
    apply: (config, raw) => {
      config.botMeetingApiKey = raw;
    },
  },
  {
    key: "bot_contact_apikey",
    env: "WECOM_BOT_CONTACT_APIKEY",
    group: "robot",
    label: "通讯录 apikey（v2/bot/contact）",
    type: "password",
    secret: true,
    apply: (config, raw) => {
      config.botContactApiKey = raw;
    },
  },

  // ---------------------------------------------------------------- 入站策略
  {
    key: "dm_policy",
    env: "WECOM_DM_POLICY",
    group: "inbound",
    label: "单聊策略",
    type: "select",
    options: ["open", "allowlist", "disabled"],
    apply: (config, raw) => {
      config.dmPolicy = parsePolicy(raw, "单聊策略", "open");
    },
  },
  {
    key: "group_policy",
    env: "WECOM_GROUP_POLICY",
    group: "inbound",
    label: "群聊策略",
    type: "select",
    options: ["open", "allowlist", "disabled"],
    apply: (config, raw) => {
      config.groupPolicy = parsePolicy(raw, "群聊策略", "open");
    },
  },
  {
    key: "binding_mode",
    env: "WECOM_BINDING_MODE",
    group: "inbound",
    label: "身份绑定模式",
    type: "select",
    options: ["auto", "strict"],
    hint: "auto：首次消息自动建立身份绑定；strict：必须先在控制台/接口绑定",
    apply: (config, raw) => {
      config.bindingMode = parseBindingMode(raw);
    },
  },
  {
    key: "binding_subject_template",
    env: "WECOM_BINDING_SUBJECT_TEMPLATE",
    group: "inbound",
    label: "绑定主体模板",
    type: "text",
    hint: "必须包含 {userid}，可用 {corpId} / {tenantId}",
    apply: (config, raw) => {
      if (!raw.includes("{userid}")) throw new Error("绑定主体模板必须包含 {userid}");
      config.bindingSubjectTemplate = raw;
    },
  },

  // -------------------------------------------------------------- 默认与确认
  {
    key: "confirm_approvers",
    env: "WECOM_CONFIRM_APPROVERS",
    group: "defaults",
    label: "确认人 userid（逗号分隔）",
    type: "csv",
    hint: "L2 高风险操作会向这些成员发送确认卡片；留空则只在管理端确认",
    apply: (config, raw) => {
      config.confirmApprovers = raw
        .split(",")
        .map((item) => item.trim())
        .filter(Boolean);
    },
  },
  {
    key: "default_cal_id",
    env: "WECOM_DEFAULT_CAL_ID",
    group: "defaults",
    label: "默认日历 cal_id（可选）",
    type: "text",
    apply: (config, raw) => {
      config.defaultCalId = raw.trim();
    },
  },
  {
    key: "default_meeting_admin_userid",
    env: "WECOM_DEFAULT_MEETING_ADMIN_USERID",
    group: "defaults",
    label: "默认会议管理员 userid（可选）",
    type: "text",
    apply: (config, raw) => {
      config.defaultMeetingAdminUserid = raw.trim();
    },
  },

  // ------------------------------------------------------------ 调用方凭据
  {
    key: "callers",
    env: "WECOM_SERVICE_CALLERS",
    group: "defaults",
    label: "调用方凭据（JSON 数组）",
    type: "json",
    secret: true,
    hint:
      '至少 16 位 secret，例如 [{"id":"partner","secret":"<32位随机串>","scopes":["*"]}]；scopes 可用 "*" 授予全部能力',
    apply: (config, raw) => {
      config.callers = parseCallers(raw);
    },
  },
];

const FIELD_BY_KEY = new Map(SETTING_FIELDS.map((field) => [field.key, field]));

/** 首次引导自动生成的配置管理员；不属于用户可编辑字段 */
export const OWNER_SETTING_KEY = "setup_owner";

export function getSettingField(key: string): SettingField | undefined {
  return FIELD_BY_KEY.get(key);
}

/** store 里的键值（已解密）转成可应用的表单值 */
export function settingValues(entries: SettingEntry[]): Record<string, string> {
  const values: Record<string, string> = {};
  for (const entry of entries) {
    if (entry.key === OWNER_SETTING_KEY) continue;
    if (!FIELD_BY_KEY.has(entry.key)) continue;
    values[entry.key] = entry.value;
  }
  return values;
}

/** 合并：DB 覆盖 env，返回全新对象，避免热更新时改到旧的引用 */
export function applySettings(
  base: ServiceConfig,
  values: Record<string, string>,
): ServiceConfig {
  const config: ServiceConfig = {
    ...base,
    callers: [...base.callers],
    ...(base.confirmApprovers ? { confirmApprovers: [...base.confirmApprovers] } : {}),
  };
  for (const [key, raw] of Object.entries(values)) {
    const field = FIELD_BY_KEY.get(key);
    if (!field || raw === "") continue;
    field.apply(config, raw);
  }
  if (!config.tenantId) config.tenantId = config.corpId;
  return config;
}

/** 密钥回显：只保留末 4 位，其余以 * 代替 */
export function maskSecret(value: string): string {
  const trimmed = value.trim();
  if (!trimmed) return "";
  if (trimmed.length <= 4) return "*".repeat(trimmed.length);
  return `${"*".repeat(Math.min(8, trimmed.length - 4))}${trimmed.slice(-4)}`;
}
