import type { AuthContext } from "./auth.js";
import { ServiceError } from "./errors.js";
import type { Store } from "./store.js";
import { requireScopeWithAudit } from "./tool-guards.js";
import type { TodoAppClient } from "./todo-app.js";

/**
 * 自建应用待办能力的聚合 MCP 工具：`app-todo`。
 *
 * 官方「效率工具-待办」只开放两个接口，因此这里的 action 也只有两个：
 * - todo_get：`POST /cgi-bin/todo/get`
 * - todo_update：`POST /cgi-bin/todo/update`
 *
 * 参数放在 payload 中按官方字段透传；服务端只做必填校验、scope 校验与审计。
 * 待办的创建在服务端 API 中未开放（官方仅提供客户端 JSSDK 唤起），故本工具不提供 create。
 */

export type TodoToolDeps = {
  store: Store;
  /** 自建应用待办客户端；未注入时返回 TODO_UNAVAILABLE */
  todoApp?: TodoAppClient;
};

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: { auth: AuthContext }) => Promise<unknown>;
};

type TodoActionSpec = {
  path: string;
  scope: "todo.read" | "todo.write";
  required: string[];
};

const TODO_ACTIONS: Record<string, TodoActionSpec> = {
  todo_get: {
    path: "/cgi-bin/todo/get",
    scope: "todo.read",
    required: ["todo_id"],
  },
  todo_update: {
    path: "/cgi-bin/todo/update",
    scope: "todo.write",
    required: ["todo_id"],
  },
};

const ACTION_HINTS: Record<string, string> = {
  todo_get:
    "todo_id；返回 content、creator、status（0 已完成 / 1 进行中）、create_time、end_time、attendees[{userid,status}]、reminders[{remind_time}]",
  todo_update:
    "todo_id；status?（0 完成 / 1 进行中）、attendees?[{userid,status}]（最多 20 人，全量覆盖；不传或空数组表示不修改参与人）；status 与 attendees 至少传一个",
};

/** 待办参与人上限：官方文档规定 attendees 最多 20 人 */
const MAX_ATTENDEES = 20;

export function createTodoCategoryTools(deps: TodoToolDeps): ToolDefinition[] {
  return [
    {
      name: "app-todo",
      description: buildDescription(),
      inputSchema: {
        type: "object",
        additionalProperties: false,
        properties: {
          action: {
            type: "string",
            enum: Object.keys(TODO_ACTIONS),
            description: "要执行的待办接口动作",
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
        const spec = TODO_ACTIONS[action];
        if (!spec) {
          throw new ServiceError(
            "INVALID_REQUEST",
            `不支持的 action：${action || "(空)"}；可选：${Object.keys(TODO_ACTIONS).join(" / ")}`,
          );
        }

        const payload = { ...asRecord(args.payload) };
        validateRequired(action, payload);
        requireScopeWithAudit(deps.store, ctx.auth, spec.scope, auditAction(action), "todo:app");

        if (!deps.todoApp) {
          throw new ServiceError(
            "TODO_UNAVAILABLE",
            "自建应用待办客户端未配置（需要 WECOM_CORP_ID + WECOM_APP_SECRET）",
          );
        }

        const started = Date.now();
        try {
          const result = await deps.todoApp.call(spec.path, payload);
          deps.store.recordAudit({
            requestId: ctx.auth.requestId,
            caller: ctx.auth.callerId,
            action: auditAction(action),
            resource: "todo:app",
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
            resource: "todo:app",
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
  const lines = Object.entries(TODO_ACTIONS).map(([action, spec]) => {
    const hint = ACTION_HINTS[action] ?? "";
    return `- ${action} [${spec.scope}]${hint ? `：${hint}` : ""}`;
  });
  return (
    "企业微信自建应用「待办」接口：读取待办详情、更新待办整体状态与参与人状态。" +
    "用 action 选择接口，参数放 payload。" +
    "官方服务端仅开放这两个待办接口，创建待办需在客户端用 JSSDK 唤起；" +
    "调用前需保证应用可见范围包含根部门，且只能操作本应用创建的待办，已删除的待办不可修改。\n\n" +
    `可选 action：\n${lines.join("\n")}`
  );
}

function validateRequired(action: string, payload: Record<string, unknown>): void {
  const spec = TODO_ACTIONS[action]!;
  for (const key of spec.required) {
    const value = payload[key];
    if (value === undefined || value === null || value === "") {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 缺少必填参数：${key}`);
    }
  }

  if (!String(payload.todo_id ?? "").trim()) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 todo_id 不能为空`);
  }

  if (action !== "todo_update") return;

  const hasStatus = payload.status !== undefined;
  const hasAttendees = payload.attendees !== undefined && payload.attendees !== null;
  if (!hasStatus && !hasAttendees) {
    throw new ServiceError(
      "INVALID_REQUEST",
      "todo_update 需要至少提供 status 或 attendees 之一，否则不会产生任何修改",
    );
  }

  if (hasStatus) {
    const status = Number(payload.status);
    if (![0, 1].includes(status)) {
      throw new ServiceError("INVALID_REQUEST", "todo_update 的 status 只支持 0（完成）或 1（进行中）");
    }
  }

  if (!hasAttendees) return;
  if (!Array.isArray(payload.attendees)) {
    throw new ServiceError("INVALID_REQUEST", "todo_update 的 attendees 必须是数组");
  }
  // 允许传空数组：官方语义为「不修改参与人列表」
  if (payload.attendees.length > MAX_ATTENDEES) {
    throw new ServiceError("INVALID_REQUEST", `todo_update 的 attendees 最多 ${MAX_ATTENDEES} 人`);
  }
  for (const item of payload.attendees as unknown[]) {
    const attendee = asRecord(item);
    if (!String(attendee.userid ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", "todo_update 的 attendees[].userid 不能为空");
    }
    if (attendee.status === undefined || attendee.status === null) {
      throw new ServiceError("INVALID_REQUEST", "todo_update 的 attendees[].status 不能为空");
    }
    if (!Number.isFinite(Number(attendee.status))) {
      throw new ServiceError("INVALID_REQUEST", "todo_update 的 attendees[].status 必须是数字");
    }
  }
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

function auditAction(action: string): string {
  return `TODO_${action}`.toUpperCase().slice(0, 64);
}

/** 供测试与外部引用：工具动作清单 */
export function listTodoToolActions(): string[] {
  return Object.keys(TODO_ACTIONS);
}

/** 供测试与外部引用：动作 scope */
export function todoScopeOfAction(action: string): string | undefined {
  return TODO_ACTIONS[action]?.scope;
}
