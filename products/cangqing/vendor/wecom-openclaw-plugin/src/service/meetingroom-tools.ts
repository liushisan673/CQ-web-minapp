import type { AuthContext } from "./auth.js";
import { ServiceError } from "./errors.js";
import { recordCreatedResourcesSafe } from "./resource-ledger.js";
import type { MeetingRoomAppClient } from "./meetingroom-app.js";
import type { Store } from "./store.js";
import { requireScopeWithAudit } from "./tool-guards.js";

/**
 * 自建应用会议室能力的聚合 MCP 工具：`app-meetingroom`。
 *
 * 官方「会议室」两组共十个接口，这里一一对应为 action，参数放在 `payload`
 * 中按官方字段透传；服务端只做必填校验、位置层级校验、scope 校验与审计。
 *
 * 注意：仅自建应用可用（代开发/第三方暂不支持）；预定接口只能预定
 * 「无需审批」的会议室；通过日程/会议预定仅能使用本应用创建的日程/会议。
 */

export type MeetingRoomToolDeps = {
  store: Store;
  /** 自建应用会议室客户端；未注入时返回 MEETINGROOM_UNAVAILABLE */
  meetingroomApp?: MeetingRoomAppClient;
};

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: { auth: AuthContext }) => Promise<unknown>;
};

type MeetingRoomActionSpec = {
  path: string;
  scope: "meetingroom.read" | "meetingroom.write";
  required: string[];
};

const MEETINGROOM_ACTIONS: Record<string, MeetingRoomActionSpec> = {
  // 会议室管理
  meetingroom_add: {
    path: "/cgi-bin/oa/meetingroom/add",
    scope: "meetingroom.write",
    required: ["name", "capacity"],
  },
  meetingroom_list: {
    path: "/cgi-bin/oa/meetingroom/list",
    scope: "meetingroom.read",
    required: [],
  },
  meetingroom_edit: {
    path: "/cgi-bin/oa/meetingroom/edit",
    scope: "meetingroom.write",
    required: ["meetingroom_id"],
  },
  meetingroom_delete: {
    path: "/cgi-bin/oa/meetingroom/del",
    scope: "meetingroom.write",
    required: ["meetingroom_id"],
  },
  // 会议室预定
  booking_list: {
    path: "/cgi-bin/oa/meetingroom/get_booking_info",
    scope: "meetingroom.read",
    required: [],
  },
  booking_book: {
    path: "/cgi-bin/oa/meetingroom/book",
    scope: "meetingroom.write",
    required: ["meetingroom_id", "start_time", "end_time", "booker"],
  },
  booking_book_by_schedule: {
    path: "/cgi-bin/oa/meetingroom/book_by_schedule",
    scope: "meetingroom.write",
    required: ["meetingroom_id", "schedule_id", "booker"],
  },
  booking_book_by_meeting: {
    path: "/cgi-bin/oa/meetingroom/book_by_meeting",
    scope: "meetingroom.write",
    required: ["meetingroom_id", "meetingid", "booker"],
  },
  booking_cancel: {
    path: "/cgi-bin/oa/meetingroom/cancel_book",
    scope: "meetingroom.write",
    required: ["booking_id"],
  },
  booking_get: {
    path: "/cgi-bin/oa/meetingroom/bookinfo/get",
    scope: "meetingroom.read",
    required: ["meetingroom_id", "booking_id"],
  },
};

const ACTION_HINTS: Record<string, string> = {
  meetingroom_add:
    "name（≤30 字符）、capacity（容纳人数）；可选 city/building/floor（三者需同时提供）、equipment[1-5]（电视/电话/投影/白板/视频）、coordinate{latitude,longitude}、range{user_list[],department_list[]}（≤1000，缺省为全公司可用）；返回 meetingroom_id",
  meetingroom_list:
    "可选 city/building/floor、equipment[]；按位置过滤时需补齐上一级（用 building 必须带 city）；返回 meetingroom_list",
  meetingroom_edit:
    "meetingroom_id；其余字段按需透传；range 为覆盖语义；修改位置需同时提供 city/building/floor，已生成建筑的经纬度不可改",
  meetingroom_delete: "meetingroom_id；删除指定会议室",
  booking_list:
    "可选 meetingroom_id、start_time、end_time（Unix 秒，默认当前时间到明日 0 点，不支持跨天）、city/building/floor；返回 booking_list 及各时段 status（0 已预定 / 2 申请中 / 3 审批中）",
  booking_book:
    "meetingroom_id、start_time、end_time（Unix 秒，最小 30 分钟并按 30 分钟取整）、booker；可选 subject、attendees[]；仅支持无需审批的会议室；返回 booking_id 与 schedule_id",
  booking_book_by_schedule:
    "meetingroom_id、schedule_id（仅限本应用创建的日程）、booker；重复日程部分冲突时返回 conflict_date",
  booking_book_by_meeting:
    "meetingroom_id、meetingid（仅限本应用创建的会议）、booker；重复会议部分冲突时返回 conflict_date",
  booking_cancel:
    "booking_id；可选 keep_schedule（0 同步删除日程 / 1 保留，仅对非重复日程有效）、cancel_date（重复日程取消指定日期，不传取消全部）",
  booking_get: "meetingroom_id、booking_id；返回预定详情与 status（0 已预定 / 1 已取消 / 2 申请中 / 3 审批中）",
};

/** 官方附录：会议室设备 id 枚举 */
const EQUIPMENT_IDS = [1, 2, 3, 4, 5];
/** 官方约束：最小预定时长 30 分钟 */
const MIN_BOOKING_SECONDS = 30 * 60;

export function createMeetingRoomCategoryTools(deps: MeetingRoomToolDeps): ToolDefinition[] {
  return [
    {
      name: "app-meetingroom",
      description: buildDescription(),
      inputSchema: {
        type: "object",
        additionalProperties: false,
        properties: {
          action: {
            type: "string",
            enum: Object.keys(MEETINGROOM_ACTIONS),
            description: "要执行的会议室接口动作",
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
        const spec = MEETINGROOM_ACTIONS[action];
        if (!spec) {
          throw new ServiceError(
            "INVALID_REQUEST",
            `不支持的 action：${action || "(空)"}；可选：${Object.keys(MEETINGROOM_ACTIONS).join(" / ")}`,
          );
        }

        const payload = { ...asRecord(args.payload) };
        validateRequired(action, payload);
        requireScopeWithAudit(
          deps.store,
          ctx.auth,
          spec.scope,
          auditAction(action),
          "meetingroom:app",
        );

        if (!deps.meetingroomApp) {
          throw new ServiceError(
            "MEETINGROOM_UNAVAILABLE",
            "自建应用会议室客户端未配置（需要 WECOM_CORP_ID + WECOM_APP_SECRET）",
          );
        }

        const started = Date.now();
        try {
          const result = await deps.meetingroomApp.call(spec.path, payload);
          recordCreatedResourcesSafe(deps.store, ctx.auth, { action, payload, result });
          deps.store.recordAudit({
            requestId: ctx.auth.requestId,
            caller: ctx.auth.callerId,
            action: auditAction(action),
            resource: "meetingroom:app",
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
            resource: "meetingroom:app",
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
  const lines = Object.entries(MEETINGROOM_ACTIONS).map(([action, spec]) => {
    const hint = ACTION_HINTS[action] ?? "";
    return `- ${action} [${spec.scope}]${hint ? `：${hint}` : ""}`;
  });
  return (
    "企业微信自建应用「会议室」接口：会议室的添加/查询/编辑/删除，" +
    "以及会议室预定、按日程/会议预定、取消预定与预定详情查询。" +
    "用 action 选择接口，参数放 payload。" +
    "调用前需在管理端「应用管理-会议室-可调用接口的应用」把本应用加入可调用列表；" +
    "预定接口仅支持无需审批的会议室。\n\n" +
    `可选 action：\n${lines.join("\n")}`
  );
}

function validateRequired(action: string, payload: Record<string, unknown>): void {
  const spec = MEETINGROOM_ACTIONS[action]!;
  for (const key of spec.required) {
    const value = payload[key];
    if (value === undefined || value === null || value === "") {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 缺少必填参数：${key}`);
    }
  }

  if (action === "meetingroom_add" || action === "meetingroom_edit") {
    if (payload.name !== undefined) {
      const name = String(payload.name).trim();
      if (!name) {
        throw new ServiceError("INVALID_REQUEST", `action=${action} 的 name 不能为空`);
      }
      if (name.length > 30) {
        throw new ServiceError("INVALID_REQUEST", `action=${action} 的 name 最多 30 个字符`);
      }
    }
    if (payload.capacity !== undefined) {
      const capacity = Number(payload.capacity);
      if (!Number.isFinite(capacity) || capacity <= 0) {
        throw new ServiceError("INVALID_REQUEST", `action=${action} 的 capacity 必须是正整数`);
      }
    }
    validateEquipment(action, payload.equipment);
    validateRange(action, payload.range);
    // 添加时三个位置字段必须同时提供；编辑时修改位置同样要求三者齐全
    requireAllOrNone(action, payload, ["city", "building", "floor"]);
  }

  if (action === "meetingroom_list") {
    validateEquipment(action, payload.equipment);
    requireUpperLevelCity(action, payload);
  }

  if (action === "booking_list") {
    requireUpperLevelCity(action, payload);
    if (payload.start_time !== undefined || payload.end_time !== undefined) {
      const start = toTimestamp(action, "start_time", payload.start_time);
      const end = toTimestamp(action, "end_time", payload.end_time);
      if (start !== undefined && end !== undefined && end < start) {
        throw new ServiceError("INVALID_REQUEST", "booking_list 的 end_time 不能早于 start_time");
      }
    }
  }

  if (action === "booking_book" || action === "booking_book_by_schedule" || action === "booking_book_by_meeting") {
    if (payload.booker !== undefined && !String(payload.booker).trim()) {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 的 booker 不能为空`);
    }
  }

  if (action === "booking_book") {
    const start = toTimestamp(action, "start_time", payload.start_time);
    const end = toTimestamp(action, "end_time", payload.end_time);
    if (start === undefined || end === undefined) {
      throw new ServiceError("INVALID_REQUEST", "booking_book 的 start_time / end_time 必须是 Unix 秒");
    }
    if (end <= start) {
      throw new ServiceError("INVALID_REQUEST", "booking_book 的 end_time 必须晚于 start_time");
    }
    if (end - start < MIN_BOOKING_SECONDS) {
      throw new ServiceError("INVALID_REQUEST", "booking_book 的最小预定时长为 30 分钟");
    }
  }

  if (action === "booking_cancel") {
    if (payload.keep_schedule !== undefined) {
      const keep = Number(payload.keep_schedule);
      if (![0, 1].includes(keep)) {
        throw new ServiceError("INVALID_REQUEST", "booking_cancel 的 keep_schedule 只支持 0 或 1");
      }
    }
    if (payload.cancel_date !== undefined) {
      toTimestamp(action, "cancel_date", payload.cancel_date);
    }
  }
}

/** 位置为层级结构：用楼宇必须带城市，用楼层必须带城市和楼宇 */
function requireUpperLevelCity(action: string, payload: Record<string, unknown>): void {
  const hasCity = isFilled(payload.city);
  if (isFilled(payload.floor) && !isFilled(payload.building)) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 使用 floor 时必须同时提供 building`);
  }
  if ((isFilled(payload.building) || isFilled(payload.floor)) && !hasCity) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 使用位置过滤时必须先提供 city`);
  }
}

function requireAllOrNone(action: string, payload: Record<string, unknown>, keys: string[]): void {
  const filled = keys.filter((key) => isFilled(payload[key]));
  if (filled.length === 0 || filled.length === keys.length) return;
  throw new ServiceError(
    "INVALID_REQUEST",
    `action=${action} 设置位置信息必须同时提供 ${keys.join(" / ")}`,
  );
}

function validateEquipment(action: string, value: unknown): void {
  if (value === undefined || value === null) return;
  if (!Array.isArray(value)) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 equipment 必须是数组`);
  }
  for (const item of value) {
    const id = Number(item);
    if (!EQUIPMENT_IDS.includes(id)) {
      throw new ServiceError(
        "INVALID_REQUEST",
        `action=${action} 的 equipment 只支持 1-5（电视/电话/投影/白板/视频）`,
      );
    }
  }
}

function validateRange(action: string, value: unknown): void {
  if (value === undefined || value === null) return;
  const range = asRecord(value);
  if (Object.keys(range).length === 0) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 range 必须是对象`);
  }
  for (const key of ["user_list", "department_list"]) {
    const list = range[key];
    if (list === undefined || list === null) continue;
    if (!Array.isArray(list)) {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 的 range.${key} 必须是数组`);
    }
    if (list.length > 1000) {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 的 range.${key} 最多 1000 个`);
    }
  }
}

function toTimestamp(action: string, key: string, value: unknown): number | undefined {
  if (value === undefined || value === null || value === "") return undefined;
  const parsed = Number(value);
  if (!Number.isFinite(parsed) || parsed <= 0) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 ${key} 必须是 Unix 秒`);
  }
  return parsed;
}

function isFilled(value: unknown): boolean {
  return value !== undefined && value !== null && String(value).trim() !== "";
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

function auditAction(action: string): string {
  return `MEETINGROOM_${action}`.toUpperCase().slice(0, 64);
}

/** 供测试与外部引用：工具动作清单 */
export function listMeetingRoomToolActions(): string[] {
  return Object.keys(MEETINGROOM_ACTIONS);
}

/** 供测试与外部引用：动作 scope */
export function meetingRoomScopeOfAction(action: string): string | undefined {
  return MEETINGROOM_ACTIONS[action]?.scope;
}
