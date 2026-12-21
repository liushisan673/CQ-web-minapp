import type { AuthContext } from "./auth.js";
import type { BotScheduleClient } from "./bot-schedule-http.js";
import { ServiceError } from "./errors.js";
import { recordCreatedResourcesSafe } from "./resource-ledger.js";
import type { Store } from "./store.js";
import { requireScopeWithAudit } from "./tool-guards.js";

/**
 * 智能机器人「日程」聚合 MCP 工具：`bot-schedule`。
 *
 * 官方 robot-schedule 提供九个工具：calendar_schedules_cancel/create/get/list/
 * search/update/free_list、meeting_rooms_search、meeting_rooms_buildings_list。
 * 这里一一对应为 action，参数放在 `payload` 中按官方字段透传；服务端只做
 * 必填校验、scope 校验与审计。
 *
 * 机器人必须先授权「日程」能力，且只能操作授权成员可访问的日程/会议室。
 */

export type BotScheduleToolDeps = {
  store: Store;
  /** robot-schedule 客户端；未注入时返回 BOT_SCHEDULE_UNAVAILABLE */
  botSchedule?: BotScheduleClient;
};

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: { auth: AuthContext }) => Promise<unknown>;
};

type BotScheduleActionSpec = {
  tool:
    | "calendar_schedules_cancel"
    | "calendar_schedules_create"
    | "calendar_schedules_get"
    | "calendar_schedules_list"
    | "calendar_schedules_search"
    | "calendar_schedules_update"
    | "calendar_schedules_free_list"
    | "meeting_rooms_search"
    | "meeting_rooms_buildings_list";
  scope: "schedule.read" | "schedule.write";
  required: string[];
};

const BOT_SCHEDULE_ACTIONS: Record<string, BotScheduleActionSpec> = {
  calendar_schedules_cancel: {
    tool: "calendar_schedules_cancel",
    scope: "schedule.write",
    required: ["schedule_id"],
  },
  calendar_schedules_create: {
    tool: "calendar_schedules_create",
    scope: "schedule.write",
    required: [],
  },
  calendar_schedules_get: {
    tool: "calendar_schedules_get",
    scope: "schedule.read",
    required: ["schedule_id"],
  },
  calendar_schedules_list: {
    tool: "calendar_schedules_list",
    scope: "schedule.read",
    required: [],
  },
  calendar_schedules_search: {
    tool: "calendar_schedules_search",
    scope: "schedule.read",
    required: [],
  },
  calendar_schedules_update: {
    tool: "calendar_schedules_update",
    scope: "schedule.write",
    required: ["schedule_id"],
  },
  calendar_schedules_free_list: {
    tool: "calendar_schedules_free_list",
    scope: "schedule.read",
    required: [],
  },
  meeting_rooms_search: {
    tool: "meeting_rooms_search",
    scope: "schedule.read",
    required: [],
  },
  meeting_rooms_buildings_list: {
    tool: "meeting_rooms_buildings_list",
    scope: "schedule.read",
    required: [],
  },
};

const ACTION_HINTS: Record<string, string> = {
  calendar_schedules_cancel: "schedule_id；取消指定日程",
  calendar_schedules_create:
    "日程字段（summary、start_time、end_time、attendees、calendar_id、location、reminders 等）按官方字段透传",
  calendar_schedules_get: "schedule_id；读取日程详情",
  calendar_schedules_list: "calendar_id、时间范围等；拉取日程列表",
  calendar_schedules_search: "关键词、时间范围、参与人等；搜索日程",
  calendar_schedules_update: "schedule_id 以及待更新字段；更新日程",
  calendar_schedules_free_list: "成员与时间范围；查询成员空闲时段",
  meeting_rooms_search: "时间范围与筛选条件；搜索可用会议室",
  meeting_rooms_buildings_list: "查询会议室所在楼栋列表",
};

export function createBotScheduleCategoryTools(
  deps: BotScheduleToolDeps,
): ToolDefinition[] {
  return [
    {
      name: "bot-schedule",
      description: buildDescription(),
      inputSchema: {
        type: "object",
        additionalProperties: false,
        properties: {
          action: {
            type: "string",
            enum: Object.keys(BOT_SCHEDULE_ACTIONS),
            description: "要执行的机器人日程工具",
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
        const spec = BOT_SCHEDULE_ACTIONS[action];
        if (!spec) {
          throw new ServiceError(
            "INVALID_REQUEST",
            `不支持的 action：${action || "(空)"}；可选：${Object.keys(BOT_SCHEDULE_ACTIONS).join(" / ")}`,
          );
        }

        const payload = { ...asRecord(args.payload) };
        validateRequired(action, spec, payload);
        requireScopeWithAudit(
          deps.store,
          ctx.auth,
          spec.scope,
          auditAction(action),
          "bot-schedule",
        );

        if (!deps.botSchedule) {
          throw new ServiceError(
            "BOT_SCHEDULE_UNAVAILABLE",
            "机器人日程客户端未配置（需要 WECOM_BOT_SCHEDULE_APIKEY 或 WECOM_DOC_ROBOT_APIKEY）",
          );
        }

        const started = Date.now();
        try {
          const result = await deps.botSchedule.invoke(spec.tool, payload);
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
            resource: "bot-schedule",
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
            resource: "bot-schedule",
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
  const lines = Object.entries(BOT_SCHEDULE_ACTIONS).map(([action, spec]) => {
    const hint = ACTION_HINTS[action] ?? "";
    return `- ${action} [${spec.scope}]${hint ? `：${hint}` : ""}`;
  });
  return (
    "企业微信智能机器人「日程」工具（robot-schedule MCP）：创建/更新/取消/查询/搜索日程、" +
    "查询成员空闲时段，以及搜索会议室与楼栋。用 action 选择工具，参数放 payload。" +
    "需在机器人管理后台为机器人授权「日程」能力。\n\n" +
    `可选 action：\n${lines.join("\n")}`
  );
}

function validateRequired(
  action: string,
  spec: BotScheduleActionSpec,
  payload: Record<string, unknown>,
): void {
  for (const key of spec.required) {
    const value = payload[key];
    if (value === undefined || value === null || value === "") {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 缺少必填参数：${key}`);
    }
  }
}

function auditAction(action: string): string {
  return `BOT_SCHEDULE_${action}`.toUpperCase().slice(0, 64);
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

/** 供测试与外部引用：工具动作清单 */
export function listBotScheduleToolActions(): string[] {
  return Object.keys(BOT_SCHEDULE_ACTIONS);
}

/** 供测试与外部引用：动作 scope */
export function botScheduleScopeOfAction(action: string): string | undefined {
  return BOT_SCHEDULE_ACTIONS[action]?.scope;
}
