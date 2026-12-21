import type { AuthContext } from "./auth.js";
import type { BotMeetingClient } from "./bot-meeting-http.js";
import { ServiceError } from "./errors.js";
import { recordCreatedResourcesSafe } from "./resource-ledger.js";
import type { Store } from "./store.js";
import { requireScopeWithAudit } from "./tool-guards.js";

/**
 * 智能机器人「会议」聚合 MCP 工具：`bot-meeting`。
 *
 * 官方 robot-meeting 提供十个工具：meeting_cancel/create/get/list/search/update/
 * original_get、meeting_rooms_search、meeting_rooms_buildings_list、
 * calendar_schedules_free_list。这里一一对应为 action，参数放在 `payload` 中按
 * 官方字段透传；服务端只做必填校验、scope 校验与审计。
 *
 * 机器人必须先授权「会议」能力；会议是「当前机器人所属成员」视角，
 * 只能操作该成员有权访问的会议。
 */

export type BotMeetingToolDeps = {
  store: Store;
  /** robot-meeting 客户端；未注入时返回 BOT_MEETING_UNAVAILABLE */
  botMeeting?: BotMeetingClient;
};

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: { auth: AuthContext }) => Promise<unknown>;
};

type BotMeetingActionSpec = {
  tool:
    | "meeting_cancel"
    | "meeting_create"
    | "meeting_get"
    | "meeting_list"
    | "meeting_search"
    | "meeting_update"
    | "meeting_original_get"
    | "meeting_rooms_search"
    | "meeting_rooms_buildings_list"
    | "calendar_schedules_free_list";
  scope: "meeting.read" | "meeting.write";
  required: string[];
};

const BOT_MEETING_ACTIONS: Record<string, BotMeetingActionSpec> = {
  meeting_cancel: {
    tool: "meeting_cancel",
    scope: "meeting.write",
    required: ["meeting_id"],
  },
  meeting_create: {
    tool: "meeting_create",
    scope: "meeting.write",
    required: ["subject", "begin_time", "end_time"],
  },
  meeting_get: {
    tool: "meeting_get",
    scope: "meeting.read",
    required: ["meeting_ids"],
  },
  meeting_list: {
    tool: "meeting_list",
    scope: "meeting.read",
    required: [],
  },
  meeting_search: {
    tool: "meeting_search",
    scope: "meeting.read",
    required: ["keywords"],
  },
  meeting_update: {
    tool: "meeting_update",
    scope: "meeting.write",
    required: ["meeting_id"],
  },
  meeting_original_get: {
    tool: "meeting_original_get",
    scope: "meeting.read",
    required: ["meeting_id"],
  },
  meeting_rooms_search: {
    tool: "meeting_rooms_search",
    scope: "meeting.read",
    required: ["begin_time", "end_time"],
  },
  meeting_rooms_buildings_list: {
    tool: "meeting_rooms_buildings_list",
    scope: "meeting.read",
    required: [],
  },
  calendar_schedules_free_list: {
    tool: "calendar_schedules_free_list",
    scope: "meeting.read",
    required: ["userids", "begin_time", "end_time"],
  },
};

const ACTION_HINTS: Record<string, string> = {
  meeting_cancel:
    "meeting_id（mt 前缀长字符串，非 9 位会议号）；周期会议取消单次需指定 sub_meeting_id",
  meeting_create:
    "subject、begin_time、end_time（格式 YYYY-MM-DD HH:mm:ss，end 晚于 begin 且间隔 ≤24h）；可选 attendees[{userid}]、location、meeting_room_id、description、timezone{timezone_id,timezone_offset}；返回 meeting_id、meeting_code、meeting_link",
  meeting_get:
    "meeting_ids[{meeting_id,sub_meeting_id?}]（1~10 个，必须是对象数组）；返回标题、起止时间、时区、会议室、地点、备注、周期规则、参会人、会议状态、纪要 notes/note_url、录制 record_url",
  meeting_list:
    "begin_time、end_time（同时传或同时省略，YYYY-MM-DD HH:mm:ss）、cursor、limit（默认 20）；返回 created_meetings 与 attended_meetings、next_cursor、has_more",
  meeting_search:
    "keywords[]（1~10 个，元素之间 OR、元素内空格为 AND）、begin_time?、end_time?、cursor、limit（固定 20）；返回 meetings、next_cursor、has_more",
  meeting_update:
    "meeting_id；可选 subject、begin_time、end_time、add_attendees[{userid}]、remove_attendees[{userid}]、location、meeting_room_id、description；只需传修改字段，未传字段保持不变；不支持周期会议",
  meeting_original_get:
    "meeting_id、sub_meeting_id?（周期会议某场）、media_index?（第几段，从 0 开始；不传返回全部段）、cursor、limit（默认 100，上限 500）；返回 original_data 逐句转写、next_cursor、has_more",
  meeting_rooms_search:
    "begin_time、end_time（精确时段，必须晚于当前时刻且间隔 ≤24h）；可选 building_city、building_name、room_keyword、floor_name、min_capacity、expand_to_other_buildings、limit（最大 100）；返回 target 与 recommendations",
  meeting_rooms_buildings_list: "无入参；返回 buildings[{name,city,is_current}] 与 total_count",
  calendar_schedules_free_list:
    "userids[{userid}]（≥1，wo 前缀）、begin_time、end_time（间隔 ≤24h）；可选 min_duration_minutes（默认 30）、strategy、limit（默认 10）；返回共同空闲 slots",
};

export function createBotMeetingCategoryTools(deps: BotMeetingToolDeps): ToolDefinition[] {
  return [
    {
      name: "bot-meeting",
      description: buildDescription(),
      inputSchema: {
        type: "object",
        additionalProperties: false,
        properties: {
          action: {
            type: "string",
            enum: Object.keys(BOT_MEETING_ACTIONS),
            description: "要执行的机器人会议工具",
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
        const spec = BOT_MEETING_ACTIONS[action];
        if (!spec) {
          throw new ServiceError(
            "INVALID_REQUEST",
            `不支持的 action：${action || "(空)"}；可选：${Object.keys(BOT_MEETING_ACTIONS).join(" / ")}`,
          );
        }

        const payload = { ...asRecord(args.payload) };
        validateRequired(action, spec, payload);
        requireScopeWithAudit(deps.store, ctx.auth, spec.scope, auditAction(action), "bot-meeting");

        if (!deps.botMeeting) {
          throw new ServiceError(
            "BOT_MEETING_UNAVAILABLE",
            "机器人会议客户端未配置（需要 WECOM_BOT_MEETING_APIKEY 或 WECOM_DOC_ROBOT_APIKEY）",
          );
        }

        const started = Date.now();
        try {
          const result = await deps.botMeeting.invoke(spec.tool, payload);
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
            resource: "bot-meeting",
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
            resource: "bot-meeting",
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
  const lines = Object.entries(BOT_MEETING_ACTIONS).map(([action, spec]) => {
    const hint = ACTION_HINTS[action] ?? "";
    return `- ${action} [${spec.scope}]${hint ? `：${hint}` : ""}`;
  });
  return (
    "企业微信智能机器人「会议」工具（robot-meeting MCP）：创建/查询/搜索/更新/取消会议、" +
    "拉取会议转写原文，查询会议室与楼栋，以及查询成员共同空闲时段。" +
    "用 action 选择工具，参数放 payload。需在机器人管理后台为机器人授权「会议」能力；" +
    "会议以机器人所属成员身份操作，只能访问该成员有权访问的会议。\n\n" +
    `可选 action：\n${lines.join("\n")}`
  );
}

/** meeting_get 单次最多 10 个会议；meeting_search 关键词最多 10 个 */
const MAX_MEETING_IDS = 10;
const MAX_KEYWORDS = 10;
const MAX_ORIGINAL_LIMIT = 500;

function validateRequired(
  action: string,
  spec: BotMeetingActionSpec,
  payload: Record<string, unknown>,
): void {
  for (const key of spec.required) {
    const value = payload[key];
    if (value === undefined || value === null || value === "") {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 缺少必填参数：${key}`);
    }
  }

  if (action === "meeting_get") {
    validateMeetingIds(payload);
  }

  if (action === "meeting_search") {
    validateKeywords(payload);
  }

  if (action === "meeting_list") {
    validateTimePair(action, payload);
  }

  if (action === "meeting_original_get") {
    validateOriginalGet(payload);
  }

  if (action === "meeting_rooms_search") {
    validateRoomsSearch(payload);
  }

  if (action === "calendar_schedules_free_list") {
    validateFreeList(payload);
  }

  if (action === "meeting_create") {
    validateAttendees(action, payload.attendees);
    if (payload.timezone !== undefined && Object.keys(asRecord(payload.timezone)).length === 0) {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 的 timezone 必须是对象`);
    }
  }

  if (action === "meeting_update") {
    validateAttendees(action, payload.add_attendees);
    validateAttendees(action, payload.remove_attendees);
    const modifiable = [
      "subject",
      "begin_time",
      "end_time",
      "add_attendees",
      "remove_attendees",
      "location",
      "meeting_room_id",
      "description",
    ];
    if (!modifiable.some((key) => payload[key] !== undefined)) {
      throw new ServiceError(
        "INVALID_REQUEST",
        "meeting_update 至少需要提供一个待修改字段（subject / begin_time / end_time / add_attendees / remove_attendees / location / meeting_room_id / description）",
      );
    }
  }
}

function validateMeetingIds(payload: Record<string, unknown>): void {
  const items = payload.meeting_ids;
  if (!Array.isArray(items) || items.length === 0) {
    throw new ServiceError("INVALID_REQUEST", "meeting_get 的 meeting_ids 必须是非空数组");
  }
  if (items.length > MAX_MEETING_IDS) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `meeting_get 的 meeting_ids 单次最多 ${MAX_MEETING_IDS} 个，超出请分批调用`,
    );
  }
  for (const item of items) {
    const meeting = asRecord(item);
    if (!String(meeting.meeting_id ?? "").trim()) {
      throw new ServiceError(
        "INVALID_REQUEST",
        "meeting_get 的 meeting_ids 必须是对象数组，且每项含非空 meeting_id",
      );
    }
  }
}

function validateKeywords(payload: Record<string, unknown>): void {
  const keywords = payload.keywords;
  if (!Array.isArray(keywords) || keywords.length === 0) {
    throw new ServiceError("INVALID_REQUEST", "meeting_search 的 keywords 必须是非空数组");
  }
  if (keywords.length > MAX_KEYWORDS) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `meeting_search 的 keywords 最多 ${MAX_KEYWORDS} 个`,
    );
  }
  for (const item of keywords) {
    if (!String(item ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", "meeting_search 的 keywords 不能包含空字符串");
    }
  }
}

/** meeting list 的 begin_time / end_time 必须同时提供或同时省略 */
function validateTimePair(action: string, payload: Record<string, unknown>): void {
  const hasBegin = payload.begin_time !== undefined;
  const hasEnd = payload.end_time !== undefined;
  if (hasBegin !== hasEnd) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `action=${action} 的 begin_time 与 end_time 必须同时传入或同时省略`,
    );
  }
  if (payload.limit !== undefined) {
    const limit = Number(payload.limit);
    if (!Number.isInteger(limit) || limit < 1) {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 的 limit 必须是正整数`);
    }
  }
}

function validateOriginalGet(payload: Record<string, unknown>): void {
  if (payload.media_index !== undefined) {
    const mediaIndex = Number(payload.media_index);
    if (!Number.isInteger(mediaIndex) || mediaIndex < 0) {
      throw new ServiceError("INVALID_REQUEST", "meeting_original_get 的 media_index 必须是从 0 开始的整数");
    }
  }
  if (payload.limit !== undefined) {
    const limit = Number(payload.limit);
    if (!Number.isInteger(limit) || limit < 1 || limit > MAX_ORIGINAL_LIMIT) {
      throw new ServiceError(
        "INVALID_REQUEST",
        `meeting_original_get 的 limit 取值范围为 1~${MAX_ORIGINAL_LIMIT}`,
      );
    }
  }
}

function validateRoomsSearch(payload: Record<string, unknown>): void {
  for (const key of ["begin_time", "end_time"]) {
    if (!String(payload[key] ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", `meeting_rooms_search 的 ${key} 不能为空`);
    }
  }
  if (payload.limit !== undefined) {
    const limit = Number(payload.limit);
    if (!Number.isInteger(limit) || limit < 1 || limit > 100) {
      throw new ServiceError("INVALID_REQUEST", "meeting_rooms_search 的 limit 取值范围为 1~100");
    }
  }
  if (payload.min_capacity !== undefined) {
    const capacity = Number(payload.min_capacity);
    if (!Number.isInteger(capacity) || capacity < 1) {
      throw new ServiceError("INVALID_REQUEST", "meeting_rooms_search 的 min_capacity 必须是正整数");
    }
  }
}

function validateFreeList(payload: Record<string, unknown>): void {
  const userids = payload.userids;
  if (!Array.isArray(userids) || userids.length === 0) {
    throw new ServiceError(
      "INVALID_REQUEST",
      "calendar_schedules_free_list 的 userids 必须是非空对象数组（[{userid}]）",
    );
  }
  for (const item of userids) {
    if (!String(asRecord(item).userid ?? "").trim()) {
      throw new ServiceError(
        "INVALID_REQUEST",
        "calendar_schedules_free_list 的 userids[].userid 不能为空",
      );
    }
  }
  for (const key of ["begin_time", "end_time"]) {
    if (!String(payload[key] ?? "").trim()) {
      throw new ServiceError(
        "INVALID_REQUEST",
        `calendar_schedules_free_list 的 ${key} 不能为空`,
      );
    }
  }
  if (payload.limit !== undefined) {
    const limit = Number(payload.limit);
    if (!Number.isInteger(limit) || limit < 1) {
      throw new ServiceError("INVALID_REQUEST", "calendar_schedules_free_list 的 limit 必须是正整数");
    }
  }
}

function validateAttendees(action: string, value: unknown): void {
  if (value === undefined) return;
  if (!Array.isArray(value)) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的参会人必须是对象数组（[{userid}]）`);
  }
  for (const item of value) {
    if (!String(asRecord(item).userid ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 的参会人 userid 不能为空`);
    }
  }
}

function auditAction(action: string): string {
  return `BOT_MEETING_${action}`.toUpperCase().slice(0, 64);
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

/** 供测试与外部引用：工具动作清单 */
export function listBotMeetingToolActions(): string[] {
  return Object.keys(BOT_MEETING_ACTIONS);
}

/** 供测试与外部引用：动作 scope */
export function botMeetingScopeOfAction(action: string): string | undefined {
  return BOT_MEETING_ACTIONS[action]?.scope;
}
