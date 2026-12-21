import type { AuthContext } from "./auth.js";
import type { BotContactClient } from "./bot-contact-http.js";
import { ServiceError } from "./errors.js";
import type { Store } from "./store.js";
import { requireScopeWithAudit } from "./tool-guards.js";

/**
 * 智能机器人「通讯录」聚合 MCP 工具：`bot-contacts`。
 *
 * 官方 robot-contact 提供 contact_users_search：按关键词批量模糊搜索成员，
 * 支持姓名 / 拼音 / 英文名 / 别名；多个关键词之间是 OR 关系。
 * 服务端只做必填校验、scope 校验与审计，参数按官方字段透传。
 *
 * 机器人必须先授权「通讯录」能力，且只能查到授权用户可见范围内的成员。
 */

export type BotContactToolDeps = {
  store: Store;
  /** robot-contact 客户端；未注入时返回 BOT_CONTACT_UNAVAILABLE */
  botContact?: BotContactClient;
};

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: { auth: AuthContext }) => Promise<unknown>;
};

type BotContactActionSpec = {
  tool: "contact_users_search";
  scope: "directory.read";
  required: string[];
};

const BOT_CONTACT_ACTIONS: Record<string, BotContactActionSpec> = {
  users_search: {
    tool: "contact_users_search",
    scope: "directory.read",
    required: ["keywords"],
  },
};

const ACTION_HINTS: Record<string, string> = {
  users_search:
    "keywords[]（必填，1~10 个关键词，按姓名/拼音/英文名/别名匹配，关键词之间 OR）；" +
    "search_mode?（传 \"list\" 才返回全量命中列表，默认只返回最相关候选）；" +
    "返回 users[]（userid、name、alias、email、position、departments、matched_keywords）与 hint",
};

/** 官方约束：一次最多 10 个关键词 */
const MAX_KEYWORDS = 10;

export function createBotContactsCategoryTools(deps: BotContactToolDeps): ToolDefinition[] {
  return [
    {
      name: "bot-contacts",
      description: buildDescription(),
      inputSchema: {
        type: "object",
        additionalProperties: false,
        properties: {
          action: {
            type: "string",
            enum: Object.keys(BOT_CONTACT_ACTIONS),
            description: "要执行的机器人通讯录工具",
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
        const spec = BOT_CONTACT_ACTIONS[action];
        if (!spec) {
          throw new ServiceError(
            "INVALID_REQUEST",
            `不支持的 action：${action || "(空)"}；可选：${Object.keys(BOT_CONTACT_ACTIONS).join(" / ")}`,
          );
        }

        const payload = { ...asRecord(args.payload) };
        validatePayload(action, spec, payload);
        requireScopeWithAudit(
          deps.store,
          ctx.auth,
          spec.scope,
          auditAction(action),
          "bot-contacts",
        );

        if (!deps.botContact) {
          throw new ServiceError(
            "BOT_CONTACT_UNAVAILABLE",
            "机器人通讯录客户端未配置（需要 WECOM_BOT_CONTACT_APIKEY 或 WECOM_DOC_ROBOT_APIKEY）",
          );
        }

        const started = Date.now();
        try {
          const result = await deps.botContact.invoke(spec.tool, payload);
          deps.store.recordAudit({
            requestId: ctx.auth.requestId,
            caller: ctx.auth.callerId,
            action: auditAction(action),
            resource: "bot-contacts",
            decision: "ALLOW",
            result: "SUCCESS",
            latencyMs: Date.now() - started,
            detail: {
              action,
              keyword_count: Array.isArray(payload.keywords) ? payload.keywords.length : 0,
              search_mode: typeof payload.search_mode === "string" ? payload.search_mode : "default",
            },
          });
          return { action, data: result };
        } catch (err) {
          const error = err instanceof ServiceError ? err : null;
          deps.store.recordAudit({
            requestId: ctx.auth.requestId,
            caller: ctx.auth.callerId,
            action: auditAction(action),
            resource: "bot-contacts",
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
  const lines = Object.entries(BOT_CONTACT_ACTIONS).map(([action, spec]) => {
    const hint = ACTION_HINTS[action] ?? "";
    return `- ${action} [${spec.scope}]${hint ? `：${hint}` : ""}`;
  });
  return (
    "企业微信智能机器人「通讯录」工具（robot-contact MCP）：按姓名、拼音、英文名或别名搜索成员，" +
    "返回 userid、姓名、部门、职务等信息，可用于预约多人日程/会议、添加待办参与人等场景。" +
    "用 action 选择工具，参数放 payload。需在机器人管理后台为机器人授权「通讯录」能力。\n\n" +
    `可选 action：\n${lines.join("\n")}`
  );
}

function validatePayload(
  action: string,
  spec: BotContactActionSpec,
  payload: Record<string, unknown>,
): void {
  for (const key of spec.required) {
    const value = payload[key];
    if (value === undefined || value === null || value === "") {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 缺少必填参数：${key}`);
    }
  }

  if (action === "users_search") {
    const keywords = payload.keywords;
    if (!Array.isArray(keywords) || keywords.length === 0) {
      throw new ServiceError("INVALID_REQUEST", "users_search 的 keywords 必须是非空数组");
    }
    if (keywords.length > MAX_KEYWORDS) {
      throw new ServiceError(
        "INVALID_REQUEST",
        `users_search 的 keywords 最多 ${MAX_KEYWORDS} 个`,
      );
    }
    for (const item of keywords) {
      if (typeof item !== "string" || !item.trim()) {
        throw new ServiceError("INVALID_REQUEST", "users_search 的 keywords[] 必须是非空字符串");
      }
    }
  }

  if (payload.search_mode !== undefined && payload.search_mode !== "list") {
    throw new ServiceError("INVALID_REQUEST", "search_mode 只支持 \"list\"（不传则返回最相关候选）");
  }
}

function auditAction(action: string): string {
  return `BOT_CONTACT_${action}`.toUpperCase().slice(0, 64);
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

/** 供测试与外部引用：工具动作清单 */
export function listBotContactToolActions(): string[] {
  return Object.keys(BOT_CONTACT_ACTIONS);
}

/** 供测试与外部引用：动作 scope */
export function botContactScopeOfAction(action: string): string | undefined {
  return BOT_CONTACT_ACTIONS[action]?.scope;
}
