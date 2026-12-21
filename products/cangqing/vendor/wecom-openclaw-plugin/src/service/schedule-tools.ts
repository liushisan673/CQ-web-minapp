import type { AuthContext } from "./auth.js";
import { ServiceError } from "./errors.js";
import { recordCreatedResourcesSafe } from "./resource-ledger.js";
import type { ScheduleAppClient } from "./schedule-app.js";
import type { Store } from "./store.js";
import { requireScopeWithAudit } from "./tool-guards.js";

/**
 * 自建应用日程能力的聚合 MCP 工具：`app-schedule`。
 *
 * 官方日程接口按「日历 / 日程」两组组织，这里用 `action` 选择具体接口，
 * 参数放在 `payload` 中按官方字段透传；服务端只做必填校验、scope 校验与审计。
 */

export type ScheduleToolDeps = {
  store: Store;
  /** 自建应用日程客户端；未注入时返回 SCHEDULE_UNAVAILABLE */
  scheduleApp?: ScheduleAppClient;
  /** 默认日历 cal_id：未显式传 cal_id 时自动注入，让「本应用日程」落到固定日历 */
  defaultCalId?: string;
};

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: { auth: AuthContext }) => Promise<unknown>;
};

type ScheduleActionSpec = {
  path: string;
  method: "GET" | "POST";
  scope: "schedule.read" | "schedule.write";
  required: string[];
};

const SCHEDULE_ACTIONS: Record<string, ScheduleActionSpec> = {
  // 日历
  calendar_create: {
    path: "/cgi-bin/oa/calendar/add",
    method: "POST",
    scope: "schedule.write",
    required: ["calendar"],
  },
  calendar_update: {
    path: "/cgi-bin/oa/calendar/update",
    method: "POST",
    scope: "schedule.write",
    required: ["calendar"],
  },
  calendar_get: {
    path: "/cgi-bin/oa/calendar/get",
    method: "POST",
    scope: "schedule.read",
    required: ["cal_id_list"],
  },
  calendar_delete: {
    path: "/cgi-bin/oa/calendar/del",
    method: "POST",
    scope: "schedule.write",
    required: ["cal_id"],
  },
  // 日程
  schedule_create: {
    path: "/cgi-bin/oa/schedule/add",
    method: "POST",
    scope: "schedule.write",
    required: ["schedule"],
  },
  schedule_update: {
    path: "/cgi-bin/oa/schedule/update",
    method: "POST",
    scope: "schedule.write",
    required: ["schedule"],
  },
  schedule_add_attendees: {
    path: "/cgi-bin/oa/schedule/add_attendees",
    method: "POST",
    scope: "schedule.write",
    required: ["schedule_id", "attendees"],
  },
  schedule_del_attendees: {
    path: "/cgi-bin/oa/schedule/del_attendees",
    method: "POST",
    scope: "schedule.write",
    required: ["schedule_id", "attendees"],
  },
  schedule_list: {
    path: "/cgi-bin/oa/schedule/get_by_calendar",
    method: "POST",
    scope: "schedule.read",
    required: ["cal_id"],
  },
  schedule_get: {
    path: "/cgi-bin/oa/schedule/get",
    method: "POST",
    scope: "schedule.read",
    required: ["schedule_id_list"],
  },
  schedule_cancel: {
    path: "/cgi-bin/oa/schedule/del",
    method: "POST",
    scope: "schedule.write",
    required: ["schedule_id"],
  },
};

const ACTION_HINTS: Record<string, string> = {
  calendar_create:
    "calendar{summary,color,description?,admins[]?,set_as_default?,is_public?,public_range{userids[],partyids[]}?,is_corp_calendar?,shares[{userid,permission}]?}；summary 1~128 字符，color 为 #RRGGBB；返回 cal_id 与 fail_result",
  calendar_update:
    "calendar{cal_id,summary,color,description?,admins[]?,public_range?,shares[]}?、skip_public_range?；覆盖式更新，不可更新 is_public/is_corp_calendar",
  calendar_get: "cal_id_list[]（一次最多 1000 条）；返回日历列表与通知范围",
  calendar_delete: "cal_id；只能删除本应用创建的日历",
  schedule_create:
    "schedule{start_time,end_time（Unix 秒，必填）,summary?,description?,is_whole_day?,location?,attendees[{userid}]?,admins[]?,cal_id?,reminders{is_remind,is_repeat,remind_before_event_secs?,remind_time_diffs?,repeat_type?,repeat_until?,is_custom_repeat?,repeat_interval?,repeat_day_of_week?,repeat_day_of_month?,timezone?}}",
  schedule_update:
    "schedule{schedule_id,start_time,end_time,summary?,description?,is_whole_day?,location?,attendees?,admins[]?,reminders?}；覆盖式更新，不可改创建者与 cal_id；重复日程可配 op_mode(0全部/1仅此/2本次及后续) + op_start_time，skip_attendees?",
  schedule_add_attendees: "schedule_id、attendees[{userid}]（增量追加，累计最多 1000 人）",
  schedule_del_attendees: "schedule_id、attendees[{userid}]（增量删除）",
  schedule_list:
    "cal_id、offset?（默认 0）、limit?（默认 500，1~1000）；仅能读取本应用创建的日历；返回 schedule_list，空列表表示已到末尾",
  schedule_get: "schedule_id_list[]（一次最多 1000 条）；返回日程详情，已取消日程也可查，需检查 status",
  schedule_cancel:
    "schedule_id；重复日程可配 op_mode(0全部/1仅此/2本次及后续) + op_start_time",
};

export function createScheduleCategoryTools(deps: ScheduleToolDeps): ToolDefinition[] {
  return [
    {
      name: "app-schedule",
      description: buildDescription(),
      inputSchema: {
        type: "object",
        additionalProperties: false,
        properties: {
          action: {
            type: "string",
            enum: Object.keys(SCHEDULE_ACTIONS),
            description: "要执行的日程接口动作",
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
        const spec = SCHEDULE_ACTIONS[action];
        if (!spec) {
          throw new ServiceError(
            "INVALID_REQUEST",
            `不支持的 action：${action || "(空)"}；可选：${Object.keys(SCHEDULE_ACTIONS).join(" / ")}`,
          );
        }

        const payload = { ...asRecord(args.payload) };
        const injected = applyDefaultCalId(deps.defaultCalId, action, payload);
        const ledgerInjected = applyLedgerCalIds(deps.store, action, payload);
        const injectedFields = [...injected, ...ledgerInjected];
        validateRequired(action, payload);
        requireScopeWithAudit(
          deps.store,
          ctx.auth,
          spec.scope,
          auditAction(action),
          "schedule:app",
        );

        if (!deps.scheduleApp) {
          throw new ServiceError(
            "SCHEDULE_UNAVAILABLE",
            "自建应用日程客户端未配置（需要 WECOM_CORP_ID + WECOM_APP_SECRET）",
          );
        }

        const started = Date.now();
        try {
          const result = await deps.scheduleApp.call(spec.path, payload, spec.method);
          recordCreatedResourcesSafe(deps.store, ctx.auth, { action, payload, result });
          deps.store.recordAudit({
            requestId: ctx.auth.requestId,
            caller: ctx.auth.callerId,
            action: auditAction(action),
            resource: "schedule:app",
            decision: "ALLOW",
            result: "SUCCESS",
            latencyMs: Date.now() - started,
            detail: {
              action,
              method: spec.method,
              ...(injectedFields.length > 0 ? { injected_fields: injectedFields } : {}),
            },
          });
          return {
            action,
            data: result,
            ...(injectedFields.length > 0
              ? {
                  injected_from: injected.length > 0 ? "config" : "ledger",
                  injected_fields: injectedFields,
                }
              : {}),
          };
        } catch (err) {
          const error = err instanceof ServiceError ? err : null;
          deps.store.recordAudit({
            requestId: ctx.auth.requestId,
            caller: ctx.auth.callerId,
            action: auditAction(action),
            resource: "schedule:app",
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
  const lines = Object.entries(SCHEDULE_ACTIONS).map(([action, spec]) => {
    const hint = ACTION_HINTS[action] ?? "";
    return `- ${action} [${spec.scope}]${hint ? `：${hint}` : ""}`;
  });
  return (
    "企业微信自建应用「日程」接口：日历的创建/更新/查询/删除，日程的创建/更新/查询/取消与参与者增减。" +
    "用 action 选择接口，参数放 payload。调用前需在企业微信管理端「协作-日程」配置「可调用接口的应用」。" +
    "注意：日历/日程不可跨应用操作，通知范围成员需在应用可见范围内。\n\n" +
    `可选 action：\n${lines.join("\n")}`
  );
}

/**
 * 默认日历注入：解决「用户不知道该传哪个 cal_id」。
 * 只补缺省值，不覆盖调用方显式传参。
 */
function applyDefaultCalId(
  defaultCalId: string | undefined,
  action: string,
  payload: Record<string, unknown>,
): string[] {
  const calId = defaultCalId?.trim();
  if (!calId) return [];

  if (action === "calendar_get") {
    const list = payload.cal_id_list;
    if (Array.isArray(list) && list.length > 0) return [];
    payload.cal_id_list = [calId];
    return ["cal_id_list"];
  }

  if (action === "schedule_list") {
    if (typeof payload.cal_id === "string" && payload.cal_id.trim()) return [];
    payload.cal_id = calId;
    return ["cal_id"];
  }

  if (action === "schedule_create") {
    const schedule = asRecord(payload.schedule);
    if (typeof schedule.cal_id === "string" && schedule.cal_id.trim()) return [];
    payload.schedule = { ...schedule, cal_id: calId };
    return ["schedule.cal_id"];
  }

  return [];
}

/**
 * 台账兜底注入：未配置默认日历、调用方又没带 cal_id 时，
 * 用本服务创建过的日历回填。官方没有「列出我所有日历」接口，
 * 台账是唯一能拿到 cal_id 的来源。
 */
function applyLedgerCalIds(
  store: Store,
  action: string,
  payload: Record<string, unknown>,
): string[] {
  if (action === "calendar_get") {
    const list = payload.cal_id_list;
    if (Array.isArray(list) && list.length > 0) return [];
    const calIds = listLedgerCalIds(store);
    if (calIds.length === 0) return [];
    payload.cal_id_list = calIds;
    return ["cal_id_list"];
  }

  if (action === "schedule_list") {
    if (typeof payload.cal_id === "string" && payload.cal_id.trim()) return [];
    const calIds = listLedgerCalIds(store);
    // 多个日历无法替调用方选择，保持缺参报错，由上层用 resolve 按名称定位
    if (calIds.length !== 1) return [];
    payload.cal_id = calIds[0]!;
    return ["cal_id"];
  }

  return [];
}

/** 台账里本应用创建的日历：日历行本身 + 日程行记录过的父级 cal_id */
function listLedgerCalIds(store: Store): string[] {
  const ids = new Set<string>();
  for (const row of store.findAppResources({
    plane: "app",
    resourceType: "calendar",
    limit: 200,
  }).items) {
    ids.add(row.external_id);
  }
  for (const row of store.findAppResources({
    plane: "app",
    resourceType: "schedule",
    limit: 500,
  }).items) {
    if (row.parent_id) ids.add(row.parent_id);
  }
  return [...ids];
}

function validateRequired(action: string, payload: Record<string, unknown>): void {
  const spec = SCHEDULE_ACTIONS[action]!;
  for (const key of spec.required) {
    const value = payload[key];
    if (value === undefined || value === null || value === "") {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 缺少必填参数：${key}`);
    }
  }

  if (action === "calendar_create" || action === "calendar_update") {
    const calendar = asRecord(payload.calendar);
    if (!String(calendar.summary ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 的 calendar.summary 不能为空`);
    }
    if (!String(calendar.color ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 的 calendar.color 不能为空`);
    }
    if (action === "calendar_update" && !String(calendar.cal_id ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", "calendar_update 的 calendar.cal_id 不能为空");
    }
  }

  if (action === "calendar_get" && !isNonEmptyArray(payload.cal_id_list)) {
    throw new ServiceError("INVALID_REQUEST", "calendar_get 的 cal_id_list 必须是非空数组");
  }

  if (action === "schedule_create" || action === "schedule_update") {
    const schedule = asRecord(payload.schedule);
    if (action === "schedule_update" && !String(schedule.schedule_id ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", "schedule_update 的 schedule.schedule_id 不能为空");
    }
    validateTimeRange(action, schedule);
    if (action === "schedule_create" && Array.isArray(schedule.attendees) && schedule.attendees.length > 1000) {
      throw new ServiceError("INVALID_REQUEST", "schedule.attendees 最多 1000 人");
    }
    const reminders = asRecord(schedule.reminders);
    if (schedule.reminders !== undefined && Object.keys(reminders).length === 0) {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 的 schedule.reminders 必须是对象`);
    }
  }

  if (action === "schedule_add_attendees" || action === "schedule_del_attendees") {
    if (!isNonEmptyArray(payload.attendees)) {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 的 attendees 必须是非空数组`);
    }
    for (const item of payload.attendees as unknown[]) {
      if (!String(asRecord(item).userid ?? "").trim()) {
        throw new ServiceError("INVALID_REQUEST", `action=${action} 的 attendees[].userid 不能为空`);
      }
    }
  }

  if (action === "schedule_list") {
    if (payload.limit !== undefined) {
      const limit = Number(payload.limit);
      if (!Number.isFinite(limit) || limit < 1 || limit > 1000) {
        throw new ServiceError("INVALID_REQUEST", "schedule_list 的 limit 取值范围为 1~1000");
      }
    }
  }

  if (action === "schedule_get" && !isNonEmptyArray(payload.schedule_id_list)) {
    throw new ServiceError("INVALID_REQUEST", "schedule_get 的 schedule_id_list 必须是非空数组");
  }

  if (action === "schedule_update" || action === "schedule_cancel") {
    validateRepeatMode(action, payload);
  }
}

function validateTimeRange(action: string, schedule: Record<string, unknown>): void {
  const start = Number(schedule.start_time);
  const end = Number(schedule.end_time);
  if (!Number.isFinite(start) || start <= 0) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 schedule.start_time 必须是 Unix 秒`);
  }
  if (!Number.isFinite(end) || end <= 0) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 schedule.end_time 必须是 Unix 秒`);
  }
  if (end < start) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 end_time 不能早于 start_time`);
  }
}

/** op_mode=1/2 必须带 op_start_time；非重复日程误用会在上游报 90485，这里提前拦截 */
function validateRepeatMode(action: string, payload: Record<string, unknown>): void {
  const mode = payload.op_mode;
  if (mode === undefined) return;
  const parsed = Number(mode);
  if (![0, 1, 2].includes(parsed)) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 op_mode 只支持 0 / 1 / 2`);
  }
  if (parsed === 1 || parsed === 2) {
    const start = Number(payload.op_start_time);
    if (!Number.isFinite(start) || start <= 0) {
      throw new ServiceError(
        "INVALID_REQUEST",
        `action=${action} 在 op_mode=${parsed} 时必须提供 op_start_time（某次重复的开始时间）`,
      );
    }
  }
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

function isNonEmptyArray(value: unknown): value is unknown[] {
  return Array.isArray(value) && value.length > 0;
}

function auditAction(action: string): string {
  return `SCHEDULE_${action}`.toUpperCase().slice(0, 64);
}

/** 供测试与外部引用：工具动作清单 */
export function listScheduleToolActions(): string[] {
  return Object.keys(SCHEDULE_ACTIONS);
}

/** 供测试与外部引用：动作 scope */
export function scheduleScopeOfAction(action: string): string | undefined {
  return SCHEDULE_ACTIONS[action]?.scope;
}
