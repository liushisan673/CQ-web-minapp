import type { AuthContext } from "./auth.js";
import { ServiceError } from "./errors.js";
import { recordCreatedResourcesSafe } from "./resource-ledger.js";
import type { ExmailAppClient } from "./exmail-app.js";
import type { Store } from "./store.js";
import { requireScopeWithAudit } from "./tool-guards.js";

/**
 * 自建应用邮件能力的聚合 MCP 工具：`app-email`。
 *
 * 官方邮件接口按「应用邮箱 / 邮件群组 / 公共邮箱 / 成员邮箱设置」四类组织，
 * 这里用 `action` 选择具体接口，参数放在 `payload` 中按官方字段透传；
 * 服务端只做必填校验、scope 校验与审计。
 */

export type EmailToolDeps = {
  store: Store;
  /** 自建应用邮件客户端；未注入时返回 EMAIL_UNAVAILABLE */
  emailApp?: ExmailAppClient;
};

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: { auth: AuthContext }) => Promise<unknown>;
};

type EmailActionSpec = {
  path: string;
  method: "GET" | "POST";
  scope: "email.read" | "email.write";
  required: string[];
};

const EMAIL_ACTIONS: Record<string, EmailActionSpec> = {
  // 应用邮箱：发信
  send_mail: {
    path: "/cgi-bin/exmail/app/compose_send",
    method: "POST",
    scope: "email.write",
    required: ["to", "subject", "content"],
  },
  send_schedule_mail: {
    path: "/cgi-bin/exmail/app/compose_send",
    method: "POST",
    scope: "email.write",
    required: ["to", "subject", "content", "schedule"],
  },
  send_meeting_mail: {
    path: "/cgi-bin/exmail/app/compose_send",
    method: "POST",
    scope: "email.write",
    required: ["to", "subject", "content", "schedule", "meeting"],
  },
  // 应用邮箱：收信
  list_inbox: {
    path: "/cgi-bin/exmail/app/get_mail_list",
    method: "POST",
    scope: "email.read",
    required: ["begin_time", "end_time"],
  },
  read_mail: {
    path: "/cgi-bin/exmail/app/read_mail",
    method: "POST",
    scope: "email.read",
    required: ["mail_id"],
  },
  // 应用邮箱：账号
  get_account: {
    path: "/cgi-bin/exmail/app/get_email_alias",
    method: "POST",
    scope: "email.read",
    required: [],
  },
  update_account: {
    path: "/cgi-bin/exmail/app/update_email_alias",
    method: "POST",
    scope: "email.write",
    required: ["new_email"],
  },
  // 邮件群组
  group_create: {
    path: "/cgi-bin/exmail/group/create",
    method: "POST",
    scope: "email.write",
    required: ["groupid", "groupname"],
  },
  group_update: {
    path: "/cgi-bin/exmail/group/update",
    method: "POST",
    scope: "email.write",
    required: ["groupid", "groupname"],
  },
  group_delete: {
    path: "/cgi-bin/exmail/group/delete",
    method: "POST",
    scope: "email.write",
    required: ["groupid"],
  },
  group_get: {
    path: "/cgi-bin/exmail/group/get",
    method: "GET",
    scope: "email.read",
    required: ["groupid"],
  },
  group_search: {
    path: "/cgi-bin/exmail/group/search",
    method: "GET",
    scope: "email.read",
    required: ["fuzzy"],
  },
  // 公共邮箱（官方文档旧称「业务邮箱」）
  publicmail_create: {
    path: "/cgi-bin/exmail/publicmail/create",
    method: "POST",
    scope: "email.write",
    required: ["email", "name"],
  },
  publicmail_update: {
    path: "/cgi-bin/exmail/publicmail/update",
    method: "POST",
    scope: "email.write",
    required: ["id"],
  },
  publicmail_delete: {
    path: "/cgi-bin/exmail/publicmail/delete",
    method: "POST",
    scope: "email.write",
    required: ["id"],
  },
  publicmail_get: {
    path: "/cgi-bin/exmail/publicmail/get",
    method: "POST",
    scope: "email.read",
    required: ["id_list"],
  },
  publicmail_search: {
    path: "/cgi-bin/exmail/publicmail/search",
    method: "GET",
    scope: "email.read",
    required: ["fuzzy"],
  },
  // 成员邮箱设置
  useroption_get: {
    path: "/cgi-bin/exmail/useroption/get",
    method: "POST",
    scope: "email.read",
    required: ["userid", "type"],
  },
  useroption_update: {
    path: "/cgi-bin/exmail/useroption/update",
    method: "POST",
    scope: "email.write",
    required: ["userid", "option"],
  },
  account_act: {
    path: "/cgi-bin/exmail/account/act_email",
    method: "POST",
    scope: "email.write",
    required: ["type"],
  },
  mail_newcount: {
    path: "/cgi-bin/exmail/mail/get_newcount",
    method: "POST",
    scope: "email.read",
    required: ["userid"],
  },
};

const ACTION_HINTS: Record<string, string> = {
  send_mail:
    "to{emails[],userids[]}、subject、content、content_type?(html/text)、cc?、bcc?、attachment_list[{file_name,content(base64)}]、enable_id_trans?；附件+正文不超过 50M 且附件不超过 200 个",
  send_schedule_mail:
    "在 send_mail 参数基础上增加 schedule{start_time,end_time,method?,schedule_id?,location?,reminders?,schedule_admins?}，发送邮件同时创建/修改/取消日程",
  send_meeting_mail:
    "在 send_schedule_mail 参数基础上增加 meeting{option?,hosts?,meeting_admins?}，发送邮件同时创建/修改/取消会议；需同时具备日程与会议权限",
  list_inbox:
    "begin_time、end_time（Unix 秒）、cursor?、limit?（默认 100，最大 1000）；返回应用邮箱收件箱的 mail_id 列表",
  read_mail: "mail_id（来自 list_inbox）；返回邮件 eml 原文",
  get_account: "无参数；返回应用发件邮箱与别名邮箱列表",
  update_account:
    "new_email（完整邮箱地址）；原应用邮箱会转为别名，仍可收信",
  group_create:
    "groupid（邮箱格式）、groupname、email_list{list[]}?、group_list{list[]}?、department_list{list[]}?、tag_list{list[]}?（至少一项）、allow_type?(0企业成员/1任何人/2组内成员/3自定义)",
  group_update:
    "groupid、groupname；数组字段不传保持不变，传空数组清空，成员不允许全部清空",
  group_delete: "groupid（邮箱格式）；只能删除本应用创建的群组",
  group_get: "groupid；返回群组名称、成员与使用权限",
  group_search: "fuzzy（1 模糊搜索 / 0 获取全部）、groupid?",
  publicmail_create:
    "email（公共邮箱地址）、name、userid_list{list[]}?、department_list{list[]}?、tag_list{list[]}?（至少一项）；返回公共邮箱 id",
  publicmail_update:
    "id、name?、userid_list?/department_list?/tag_list?；不传保持不变，传空数组清空，使用成员不允许全部清空",
  publicmail_delete: "id（公共邮箱 ID）",
  publicmail_get: "id_list[]（公共邮箱 ID 列表）；返回邮箱地址、名称与使用权限",
  publicmail_search: "fuzzy（1 模糊搜索 / 0 获取全部）、email?（名称或地址）",
  useroption_get:
    "userid、type[]（1 强制启用安全登录 / 2 IMAP/SMTP / 3 POP/SMTP / 4 是否启用安全登录）",
  useroption_update: "userid、option{list:[{type,value}]}；value 用字符串 \"0\"/\"1\"",
  account_act:
    "type（1 启用 / 2 禁用）、userid 或 publicemail_id（同时传只操作 userid）；不可禁用超管与企业创建人",
  mail_newcount: "userid；返回成员邮箱未读邮件数",
};

export function createEmailCategoryTools(deps: EmailToolDeps): ToolDefinition[] {
  return [
    {
      name: "app-email",
      description: buildDescription(),
      inputSchema: {
        type: "object",
        additionalProperties: false,
        properties: {
          action: {
            type: "string",
            enum: Object.keys(EMAIL_ACTIONS),
            description: "要执行的邮件接口动作",
          },
          payload: {
            type: "object",
            additionalProperties: true,
            description: "按官方字段透传的动作参数；字段名见各 action 说明",
          },
        },
        required: ["action"],
      },
      handler: async (rawArgs, ctx) => {
        const args = asRecord(rawArgs);
        const action = String(args.action ?? "").trim();
        const spec = EMAIL_ACTIONS[action];
        if (!spec) {
          throw new ServiceError(
            "INVALID_REQUEST",
            `不支持的 action：${action || "(空)"}；可选：${Object.keys(EMAIL_ACTIONS).join(" / ")}`,
          );
        }

        const payload = { ...asRecord(args.payload) };
        validateRequired(action, spec, payload);
        requireScopeWithAudit(
          deps.store,
          ctx.auth,
          spec.scope,
          auditAction(action),
          "email:app",
        );

        if (!deps.emailApp) {
          throw new ServiceError(
            "EMAIL_UNAVAILABLE",
            "自建应用邮件客户端未配置（需要 WECOM_CORP_ID + WECOM_APP_SECRET）",
          );
        }

        const started = Date.now();
        try {
          const result = await deps.emailApp.call(spec.path, payload, spec.method);
          recordCreatedResourcesSafe(deps.store, ctx.auth, { action, payload, result });
          deps.store.recordAudit({
            requestId: ctx.auth.requestId,
            caller: ctx.auth.callerId,
            action: auditAction(action),
            resource: "email:app",
            decision: "ALLOW",
            result: "SUCCESS",
            latencyMs: Date.now() - started,
            detail: { action, method: spec.method },
          });
          return { action, data: result };
        } catch (err) {
          const error = err instanceof ServiceError ? err : null;
          deps.store.recordAudit({
            requestId: ctx.auth.requestId,
            caller: ctx.auth.callerId,
            action: auditAction(action),
            resource: "email:app",
            decision: "ALLOW",
            result: "FAILURE",
            ...(error ? { errorCode: error.code } : {}),
            latencyMs: Date.now() - started,
          });
          throw err;
        }
      },
    },
  ];
}

function buildDescription(): string {
  const lines = Object.entries(EMAIL_ACTIONS).map(([action]) => {
    const hint = ACTION_HINTS[action] ?? "";
    return `- ${action} [${EMAIL_ACTIONS[action].scope}]${hint ? `：${hint}` : ""}`;
  });
  return (
    "企业微信自建应用「邮件」接口：应用邮箱发信/收信、应用邮箱账号、邮件群组、公共邮箱与成员邮箱设置。" +
    "用 action 选择接口，参数放 payload。调用前需在企业微信管理端「协作-邮件-可调用接口的应用」把本应用加入可调用列表。\n\n" +
    `可选 action：\n${lines.join("\n")}`
  );
}

function validateRequired(
  action: string,
  spec: EmailActionSpec,
  payload: Record<string, unknown>,
): void {
  for (const key of spec.required) {
    const value = payload[key];
    if (value === undefined || value === null || value === "") {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 缺少必填参数：${key}`);
    }
  }

  if (action.startsWith("send_")) {
    requireRecipients(action, payload.to);
    if (payload.schedule !== undefined) {
      const schedule = asRecord(payload.schedule);
      if (schedule.start_time === undefined || schedule.end_time === undefined) {
        throw new ServiceError("INVALID_REQUEST", `action=${action} 的 schedule 需要 start_time 与 end_time`);
      }
    }
  }

  if (action === "group_create") {
    requireOneList(action, payload, ["email_list", "group_list", "department_list", "tag_list"]);
  }
  if (action === "publicmail_create") {
    requireOneList(action, payload, ["userid_list", "department_list", "tag_list"]);
  }
  if (action === "account_act" && !payload.userid && payload.publicemail_id === undefined) {
    throw new ServiceError("INVALID_REQUEST", "account_act 需要 userid 或 publicemail_id");
  }
  if (action === "publicmail_get" && !Array.isArray(payload.id_list)) {
    throw new ServiceError("INVALID_REQUEST", "publicmail_get 的 id_list 必须是数组");
  }
  if (action === "useroption_get" && !Array.isArray(payload.type)) {
    throw new ServiceError("INVALID_REQUEST", "useroption_get 的 type 必须是数组");
  }
}

function requireRecipients(action: string, value: unknown): void {
  const to = asRecord(value);
  const emails = Array.isArray(to.emails) ? to.emails : [];
  const userids = Array.isArray(to.userids) ? to.userids : [];
  if (emails.length === 0 && userids.length === 0) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `action=${action} 的 to 需要 emails 或 userids 至少一项`,
    );
  }
}

function requireOneList(
  action: string,
  payload: Record<string, unknown>,
  keys: string[],
): void {
  const hasList = keys.some((key) => {
    const group = asRecord(payload[key]);
    return Array.isArray(group.list) && group.list.length > 0;
  });
  if (!hasList) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `action=${action} 需要 ${keys.map((key) => `${key}.list`).join(" / ")} 至少一项非空`,
    );
  }
}

function auditAction(action: string): string {
  return `EMAIL_${action}`.toUpperCase().slice(0, 64);
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

/** 供测试与外部引用：工具动作清单 */
export function listEmailToolActions(): string[] {
  return Object.keys(EMAIL_ACTIONS);
}

/** 供测试与外部引用：动作 scope */
export function emailScopeOfAction(action: string): string | undefined {
  return EMAIL_ACTIONS[action]?.scope;
}
