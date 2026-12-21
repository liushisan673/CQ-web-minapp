import type { AuthContext } from "./auth.js";
import type { BotTodoClient } from "./bot-todo-http.js";
import { ServiceError } from "./errors.js";
import { recordCreatedResourcesSafe } from "./resource-ledger.js";
import type { Store } from "./store.js";
import { requireScopeWithAudit } from "./tool-guards.js";

/**
 * 智能机器人「待办」聚合 MCP 工具：`bot-todo`。
 *
 * 官方 robot-todo 提供六个工具：todo_create / todo_get / todo_list /
 * todo_update / todo_delete / todo_finish。这里一一对应为 action，参数放在
 * `payload` 中按官方字段透传；服务端只做必填校验、scope 校验与审计。
 *
 * 机器人必须先授权「待办」能力；为他人创建待办还需先在机器人管理后台配置
 * 「可加入待办的成员范围」。
 */

export type BotTodoToolDeps = {
  store: Store;
  /** robot-todo 客户端；未注入时返回 BOT_TODO_UNAVAILABLE */
  botTodo?: BotTodoClient;
};

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: { auth: AuthContext }) => Promise<unknown>;
};

type BotTodoActionSpec = {
  tool:
    | "todo_create"
    | "todo_get"
    | "todo_list"
    | "todo_update"
    | "todo_delete"
    | "todo_finish";
  scope: "todo.read" | "todo.write";
  required: string[];
  /** 至少提供一个才允许调用（用于兼容单条 / 批量两种官方入参命名） */
  requiredAny?: string[];
};

const TODO_ID_KEYS = ["todo_id", "todo_ids", "items"];

const BOT_TODO_ACTIONS: Record<string, BotTodoActionSpec> = {
  todo_create: {
    tool: "todo_create",
    scope: "todo.write",
    required: ["title"],
  },
  todo_get: {
    tool: "todo_get",
    scope: "todo.read",
    required: [],
    requiredAny: TODO_ID_KEYS,
  },
  todo_list: {
    tool: "todo_list",
    scope: "todo.read",
    required: [],
  },
  todo_update: {
    tool: "todo_update",
    scope: "todo.write",
    required: [],
    requiredAny: TODO_ID_KEYS,
  },
  todo_delete: {
    tool: "todo_delete",
    scope: "todo.write",
    required: [],
    requiredAny: TODO_ID_KEYS,
  },
  todo_finish: {
    tool: "todo_finish",
    scope: "todo.write",
    required: [],
    requiredAny: TODO_ID_KEYS,
  },
};

const ACTION_HINTS: Record<string, string> = {
  todo_create:
    "title（必填）、description、deadline、参与人（attendees/followers）等按官方字段透传；为他人创建前需配置机器人「可加入待办的成员范围」",
  todo_get: "todo_id 或 todo_ids（批量）；返回标题、描述、状态、截止时间、参与人等信息",
  todo_list: "关键词、状态、时间范围、分页参数；读取机器人有权访问的待办列表",
  todo_update: "todo_id 以及要修改的 title / description / deadline / 参与人等字段",
  todo_delete: "todo_id；删除待办",
  todo_finish: "todo_id（或批量标识）；将待办标记为完成",
};

export function createBotTodoCategoryTools(deps: BotTodoToolDeps): ToolDefinition[] {
  return [
    {
      name: "bot-todo",
      description: buildDescription(),
      inputSchema: {
        type: "object",
        additionalProperties: false,
        properties: {
          action: {
            type: "string",
            enum: Object.keys(BOT_TODO_ACTIONS),
            description: "要执行的机器人待办工具",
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
        const spec = BOT_TODO_ACTIONS[action];
        if (!spec) {
          throw new ServiceError(
            "INVALID_REQUEST",
            `不支持的 action：${action || "(空)"}；可选：${Object.keys(BOT_TODO_ACTIONS).join(" / ")}`,
          );
        }

        const payload = { ...asRecord(args.payload) };
        validateRequired(action, spec, payload);
        requireScopeWithAudit(deps.store, ctx.auth, spec.scope, auditAction(action), "bot-todo");

        if (!deps.botTodo) {
          throw new ServiceError(
            "BOT_TODO_UNAVAILABLE",
            "机器人待办客户端未配置（需要 WECOM_BOT_TODO_APIKEY 或 WECOM_DOC_ROBOT_APIKEY）",
          );
        }

        const started = Date.now();
        try {
          const result = await deps.botTodo.invoke(spec.tool, payload);
          recordCreatedResourcesSafe(deps.store, ctx.auth, {
            action,
            payload,
            result,
            plane: "bot",
          });
          deps.store.recordAudit({
            requestId: ctx.auth.requestId,
            caller: ctx.auth.callerId,
            action: auditAction(action),
            resource: "bot-todo",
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
            resource: "bot-todo",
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
  const lines = Object.entries(BOT_TODO_ACTIONS).map(([action, spec]) => {
    const hint = ACTION_HINTS[action] ?? "";
    return `- ${action} [${spec.scope}]${hint ? `：${hint}` : ""}`;
  });
  return (
    "企业微信智能机器人「待办」工具（robot-todo MCP）：创建、批量查询详情、列表筛选、" +
    "更新、删除与完成待办。用 action 选择工具，参数放 payload。" +
    "需在机器人管理后台为机器人授权「待办」能力；为他人创建待办需配置「可加入待办的成员范围」。\n\n" +
    `可选 action：\n${lines.join("\n")}`
  );
}

function validateRequired(
  action: string,
  spec: BotTodoActionSpec,
  payload: Record<string, unknown>,
): void {
  for (const key of spec.required) {
    const value = payload[key];
    if (value === undefined || value === null || value === "") {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 缺少必填参数：${key}`);
    }
  }

  if (!spec.requiredAny) return;
  const present = spec.requiredAny.some((key) => {
    const value = payload[key];
    if (value === undefined || value === null || value === "") return false;
    if (Array.isArray(value)) return value.length > 0;
    return true;
  });
  if (!present) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `action=${action} 缺少待办标识：${spec.requiredAny.join(" / ")} 至少提供一个`,
    );
  }
}

function auditAction(action: string): string {
  return `BOT_TODO_${action}`.toUpperCase().slice(0, 64);
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

/** 供测试与外部引用：工具动作清单 */
export function listBotTodoToolActions(): string[] {
  return Object.keys(BOT_TODO_ACTIONS);
}

/** 供测试与外部引用：动作 scope */
export function botTodoScopeOfAction(action: string): string | undefined {
  return BOT_TODO_ACTIONS[action]?.scope;
}
