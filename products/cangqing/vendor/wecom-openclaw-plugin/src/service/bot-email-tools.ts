import type { AuthContext } from "./auth.js";
import type { BotMailClient } from "./bot-mail-http.js";
import { ServiceError } from "./errors.js";
import type { Store } from "./store.js";
import { requireScopeWithAudit } from "./tool-guards.js";

/**
 * 智能机器人「邮件」聚合 MCP 工具：`bot-email`。
 *
 * 官方 robot-mail 只提供五个工具：mail_get / mail_search / mail_send /
 * media_download / media_upload。这里一一对应为 action，参数放在 `payload`
 * 中按官方字段透传；服务端只做必填/互斥校验、scope 校验与审计。
 *
 * 机器人必须先授权「邮件」能力，且只能读取授权成员本人的邮件。
 */

export type BotEmailToolDeps = {
  store: Store;
  /** robot-mail 客户端；未注入时返回 BOT_EMAIL_UNAVAILABLE */
  botMail?: BotMailClient;
};

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: { auth: AuthContext }) => Promise<unknown>;
};

type BotEmailActionSpec = {
  tool: "mail_get" | "mail_search" | "mail_send" | "media_download" | "media_upload";
  scope: "email.read" | "email.write";
  required: string[];
};

const BOT_EMAIL_ACTIONS: Record<string, BotEmailActionSpec> = {
  mail_get: {
    tool: "mail_get",
    scope: "email.read",
    required: ["mail_ids"],
  },
  mail_search: {
    tool: "mail_search",
    scope: "email.read",
    required: [],
  },
  mail_send: {
    tool: "mail_send",
    scope: "email.write",
    required: [],
  },
  media_download: {
    tool: "media_download",
    scope: "email.read",
    required: ["media_id"],
  },
  media_upload: {
    tool: "media_upload",
    scope: "email.write",
    required: ["file_name", "base64_content"],
  },
};

const ACTION_HINTS: Record<string, string> = {
  mail_get:
    "mail_ids[]（encode 后的邮件 id，最多 100 个）；返回邮件正文、发件人、时间、附件等信息",
  mail_search:
    "begin_time/end_time(YYYY-MM-DD HH:mm:ss)、keywords[]、sender、receiver、folder_names[]、tag_names[]、" +
    "only_unread、only_subject、has_attachments、has_star、only_reminder、limit(1-100)、cursor；返回邮件列表与 next_cursor",
  mail_send:
    "content、content_type(markdown/html)、to/cc/bcc{emails[],userids[]}、subject、attachments[{media_id}]、inline_images[]；" +
    "回复用 reply{last_mail_id,reply_all}，转发用 forward{last_mail_id}，日程用 schedule{begin_time,end_time,location,reminders}，" +
    "会议在 schedule 基础上再加 meeting{hosts,meeting_admins,option}",
  media_download: "media_id；下载邮件附件或正文内嵌图片",
  media_upload:
    "file_name、base64_content、type?(image/voice/video/file)；返回 media_id，可用于附件或内嵌图片",
};

export function createBotEmailCategoryTools(deps: BotEmailToolDeps): ToolDefinition[] {
  return [
    {
      name: "bot-email",
      description: buildDescription(),
      inputSchema: {
        type: "object",
        additionalProperties: false,
        properties: {
          action: {
            type: "string",
            enum: Object.keys(BOT_EMAIL_ACTIONS),
            description: "要执行的机器人邮件工具",
          },
          payload: {
            type: "object",
            additionalProperties: true,
            description: "按官方字段透传的工具参数；字段名见各 action 说明",
          },
        },
        required: ["action"],
      },
      handler: async (rawArgs, ctx) => {
        const args = asRecord(rawArgs);
        const action = String(args.action ?? "").trim();
        const spec = BOT_EMAIL_ACTIONS[action];
        if (!spec) {
          throw new ServiceError(
            "INVALID_REQUEST",
            `不支持的 action：${action || "(空)"}；可选：${Object.keys(BOT_EMAIL_ACTIONS).join(" / ")}`,
          );
        }

        const payload = { ...asRecord(args.payload) };
        validateRequired(action, spec, payload);
        requireScopeWithAudit(
          deps.store,
          ctx.auth,
          spec.scope,
          auditAction(action),
          "bot-email",
        );

        if (!deps.botMail) {
          throw new ServiceError(
            "BOT_EMAIL_UNAVAILABLE",
            "机器人邮件客户端未配置（需要 WECOM_BOT_MAIL_APIKEY 或 WECOM_DOC_ROBOT_APIKEY）",
          );
        }

        const started = Date.now();
        try {
          const result = await deps.botMail.invoke(spec.tool, payload);
          deps.store.recordAudit({
            requestId: ctx.auth.requestId,
            caller: ctx.auth.callerId,
            action: auditAction(action),
            resource: "bot-email",
            decision: "ALLOW",
            result: "SUCCESS",
            latencyMs: Date.now() - started,
            detail: { action },
          });
          return { action, data: result };
        } catch (err) {
          const error = err instanceof ServiceError ? err : null;
          deps.store.recordAudit({
            requestId: ctx.auth.requestId,
            caller: ctx.auth.callerId,
            action: auditAction(action),
            resource: "bot-email",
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
  const lines = Object.entries(BOT_EMAIL_ACTIONS).map(([action, spec]) => {
    const hint = ACTION_HINTS[action] ?? "";
    return `- ${action} [${spec.scope}]${hint ? `：${hint}` : ""}`;
  });
  return (
    "企业微信智能机器人「邮件」工具（robot-mail MCP）：搜索/读取成员邮件、发送/回复/转发邮件、" +
    "发送日程与会议邮件、附件上传下载。用 action 选择工具，参数放 payload。" +
    "需在机器人管理后台为机器人授权「邮件」能力。\n\n" +
    `可选 action：\n${lines.join("\n")}`
  );
}

function validateRequired(
  action: string,
  spec: BotEmailActionSpec,
  payload: Record<string, unknown>,
): void {
  for (const key of spec.required) {
    const value = payload[key];
    if (value === undefined || value === null || value === "") {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 缺少必填参数：${key}`);
    }
  }

  if (action === "mail_get") {
    const ids = payload.mail_ids;
    if (!Array.isArray(ids) || ids.length === 0) {
      throw new ServiceError("INVALID_REQUEST", "mail_get 的 mail_ids 必须是非空数组");
    }
    if (ids.length > 100) {
      throw new ServiceError("INVALID_REQUEST", "mail_get 单次最多读取 100 封邮件");
    }
  }

  if (action === "mail_search") {
    const limit = payload.limit;
    if (limit !== undefined && (Number(limit) < 1 || Number(limit) > 100)) {
      throw new ServiceError("INVALID_REQUEST", "mail_search 的 limit 必须在 1-100 之间");
    }
  }

  if (action === "mail_send") {
    validateSend(payload);
  }

  if (action === "media_upload") {
    const type = payload.type;
    if (type !== undefined && !["image", "voice", "video", "file"].includes(String(type))) {
      throw new ServiceError("INVALID_REQUEST", "media_upload 的 type 必须是 image/voice/video/file");
    }
  }
}

function validateSend(payload: Record<string, unknown>): void {
  const hasContent = typeof payload.content === "string" && payload.content.trim() !== "";
  const hasContentPath = typeof payload.content_path === "string" && payload.content_path.trim() !== "";
  if (!hasContent && !hasContentPath) {
    throw new ServiceError("INVALID_REQUEST", "mail_send 需要 content 或 content_path");
  }
  if (payload.content_type !== undefined && !["markdown", "html"].includes(String(payload.content_type))) {
    throw new ServiceError("INVALID_REQUEST", "mail_send 的 content_type 必须是 markdown/html");
  }

  const reply = asRecord(payload.reply);
  const forward = asRecord(payload.forward);
  const schedule = asRecord(payload.schedule);
  const hasReply = payload.reply !== undefined;
  const hasForward = payload.forward !== undefined;
  const hasSchedule = payload.schedule !== undefined;
  const hasMeeting = payload.meeting !== undefined;

  const modes = [hasReply, hasForward, hasSchedule].filter(Boolean).length;
  if (modes > 1) {
    throw new ServiceError("INVALID_REQUEST", "reply / forward / schedule 三种模式互斥，不能同时传");
  }
  if (hasMeeting && !hasSchedule) {
    throw new ServiceError("INVALID_REQUEST", "meeting 必须与 schedule 同时传");
  }

  if (hasReply && !String(reply.last_mail_id ?? "").trim()) {
    throw new ServiceError("INVALID_REQUEST", "mail_send 的 reply.last_mail_id 必填");
  }
  if (hasForward && !String(forward.last_mail_id ?? "").trim()) {
    throw new ServiceError("INVALID_REQUEST", "mail_send 的 forward.last_mail_id 必填");
  }
  if (hasSchedule) {
    if (!String(schedule.begin_time ?? "").trim() || !String(schedule.end_time ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", "mail_send 的 schedule.begin_time 与 end_time 必填");
    }
  }

  // 回复全部由接口自动构造收件人；其余模式必须显式给 to
  const replyAll = hasReply && reply.reply_all === true;
  if (!replyAll) {
    requireRecipients("mail_send", payload.to);
  }

  for (const key of ["attachments", "inline_images"]) {
    const list = payload[key];
    if (list === undefined) continue;
    if (!Array.isArray(list)) {
      throw new ServiceError("INVALID_REQUEST", `mail_send 的 ${key} 必须是数组`);
    }
    for (const item of list) {
      if (!String(asRecord(item).media_id ?? "").trim()) {
        throw new ServiceError("INVALID_REQUEST", `mail_send 的 ${key}[].media_id 必填`);
      }
    }
  }
}

function requireRecipients(action: string, value: unknown): void {
  const to = asRecord(value);
  const emails = Array.isArray(to.emails) ? to.emails : [];
  const userids = Array.isArray(to.userids) ? to.userids : [];
  if (emails.length === 0 && userids.length === 0) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `action=${action} 的 to 需要 emails 或 userids 至少一项；` +
        "只有收件人姓名时先调用 bot-contacts.users_search 解析出 email/userid，不要要求用户手填邮箱",
    );
  }
}

function auditAction(action: string): string {
  return `BOT_EMAIL_${action}`.toUpperCase().slice(0, 64);
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

/** 供测试与外部引用：工具动作清单 */
export function listBotEmailToolActions(): string[] {
  return Object.keys(BOT_EMAIL_ACTIONS);
}

/** 供测试与外部引用：动作 scope */
export function botEmailScopeOfAction(action: string): string | undefined {
  return BOT_EMAIL_ACTIONS[action]?.scope;
}
