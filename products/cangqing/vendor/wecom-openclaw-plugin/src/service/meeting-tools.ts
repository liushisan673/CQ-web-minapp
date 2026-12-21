import type { AuthContext } from "./auth.js";
import type { BotMeetingClient } from "./bot-meeting-http.js";
import { ServiceError } from "./errors.js";
import { recordCreatedResourcesSafe } from "./resource-ledger.js";
import type { MeetingAppClient } from "./meeting-app.js";
import type { Store } from "./store.js";
import { requireScopeWithAudit } from "./tool-guards.js";

/**
 * 自建应用会议能力的聚合 MCP 工具：`app-meeting`。
 *
 * 官方「预约会议基础管理」共五个接口，这里用 `action` 选择具体接口，
 * 参数放在 `payload` 中按官方字段透传；服务端只做必填校验、scope 校验与审计。
 *
 * 注意：应用只能操作本应用创建的会议；高级管理（受邀成员列表、会中控制、
 * 录制转写等）不在本工具范围内。
 */

export type MeetingToolDeps = {
  store: Store;
  /** 自建应用会议客户端；未注入时返回 MEETING_UNAVAILABLE */
  meetingApp?: MeetingAppClient;
  /** 机器人会议客户端：app 接口判定会议 ID 无效时，若台账显示是机器人会议则自动转机器人平面取消 */
  botMeeting?: BotMeetingClient;
  /** 默认会议管理员 userid：创建会议/查询成员会议未传 userid 时自动注入 */
  defaultAdminUserid?: string;
};

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: { auth: AuthContext }) => Promise<unknown>;
};

type MeetingActionSpec = {
  path: string;
  scope: "meeting.read" | "meeting.write";
  required: string[];
};

const MEETING_ACTIONS: Record<string, MeetingActionSpec> = {
  meeting_create: {
    path: "/cgi-bin/meeting/create",
    scope: "meeting.write",
    required: ["admin_userid", "title", "meeting_start", "meeting_duration"],
  },
  meeting_update: {
    path: "/cgi-bin/meeting/update",
    scope: "meeting.write",
    required: ["meetingid"],
  },
  meeting_cancel: {
    path: "/cgi-bin/meeting/cancel",
    scope: "meeting.write",
    required: ["meetingid"],
  },
  meeting_get_info: {
    path: "/cgi-bin/meeting/get_info",
    scope: "meeting.read",
    required: ["meetingid"],
  },
  meeting_list_by_user: {
    path: "/cgi-bin/meeting/get_user_meetingid",
    scope: "meeting.read",
    required: ["userid"],
  },
};

const ACTION_HINTS: Record<string, string> = {
  meeting_create:
    "admin_userid（会议管理员 userid）、title、meeting_start（Unix 秒，需大于当前时间）、meeting_duration（秒，300~86399）；可选 description、location、attendees{userid[]}、settings{password,enable_waiting_room,allow_enter_before_host,remind_scope,enable_enter_mute,enable_screen_watermark,hosts{userid[]},ring_users{userid[]}}、cal_id、reminders{is_repeat,repeat_type,repeat_until,repeat_interval,remind_before[]}；返回 meetingid 与 excess_users",
  meeting_update:
    "meetingid；可选 title、meeting_start、meeting_duration、description、location、attendees{userid[]}、settings、cal_id、reminders；修改开始时间必须同时指定时长，反之亦然；仅允许修改预约状态下的会议",
  meeting_cancel: "meetingid（本应用创建会议返回的字符串，不是 9 位会议号）；仅允许取消预约状态下的会议",
  meeting_get_info:
    "meetingid；返回 title、meeting_start、meeting_duration、location、status（1 待开始/2 会议中/3 已结束/4 已取消/5 已过期）、attendees、settings 等",
  meeting_list_by_user:
    "userid、cursor?（首次传 0）、begin_time?、end_time?（与 begin_time 同时传或同时省略，跨度不超过 180 天）、limit?（1~100，默认 100）；返回 meetingid_list 与 next_cursor",
};

export function createMeetingCategoryTools(deps: MeetingToolDeps): ToolDefinition[] {
  return [
    {
      name: "app-meeting",
      description: buildDescription(),
      inputSchema: {
        type: "object",
        additionalProperties: false,
        properties: {
          action: {
            type: "string",
            enum: Object.keys(MEETING_ACTIONS),
            description: "要执行的会议接口动作",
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
        const spec = MEETING_ACTIONS[action];
        if (!spec) {
          throw new ServiceError(
            "INVALID_REQUEST",
            `不支持的 action：${action || "(空)"}；可选：${Object.keys(MEETING_ACTIONS).join(" / ")}`,
          );
        }

        const payload = { ...asRecord(args.payload) };
        const injected = applyDefaultAdminUserid(deps.defaultAdminUserid, action, payload);
        validateRequired(action, payload);
        requireScopeWithAudit(deps.store, ctx.auth, spec.scope, auditAction(action), "meeting:app");

        if (!deps.meetingApp) {
          throw new ServiceError(
            "MEETING_UNAVAILABLE",
            "自建应用会议客户端未配置（需要 WECOM_CORP_ID + WECOM_APP_SECRET）",
          );
        }

        const started = Date.now();
        try {
          const result = await deps.meetingApp.call(spec.path, payload);
          recordCreatedResourcesSafe(deps.store, ctx.auth, { action, payload, result });
          deps.store.recordAudit({
            requestId: ctx.auth.requestId,
            caller: ctx.auth.callerId,
            action: auditAction(action),
            resource: "meeting:app",
            decision: "ALLOW",
            result: "SUCCESS",
            latencyMs: Date.now() - started,
            detail: { action, ...(injected.length > 0 ? { injected_fields: injected } : {}) },
          });
          return {
            action,
            data: result,
            ...(injected.length > 0
              ? { injected_from: "config", injected_fields: injected }
              : {}),
          };
        } catch (err) {
          const error = err instanceof ServiceError ? err : null;
          let finalError = enrichMeetingIdError(deps.store, payload, error);

          // 会议 ID 跨平面兜底：app 接口不认这个 ID 时，若创建台账显示是机器人会议，
          // 自动转 bot-meeting 取消（两类会议 ID 空间不同，app 接口必然报 90602）。
          if (error?.code === "MEETING_ID_INVALID" && action === "meeting_cancel") {
            const routed = await cancelViaBotPlane(deps, payload);
            if (routed.data) {
              deps.store.recordAudit({
                requestId: ctx.auth.requestId,
                caller: ctx.auth.callerId,
                action: auditAction(action),
                resource: "meeting:app",
                decision: "ALLOW",
                result: "SUCCESS",
                latencyMs: Date.now() - started,
                detail: { action, routed_to: "bot-meeting" },
              });
              return { action, data: routed.data, routed_to: "bot-meeting" };
            }
            if (routed.error) finalError = routed.error;
          }

          deps.store.recordAudit({
            requestId: ctx.auth.requestId,
            caller: ctx.auth.callerId,
            action: auditAction(action),
            resource: "meeting:app",
            decision: "ALLOW",
            result: "FAILURE",
            ...(finalError ? { errorCode: finalError.code } : {}),
            latencyMs: Date.now() - started,
          });
          throw finalError ?? err;
        }
      },
    },
  ];
}

function buildDescription(): string {
  const lines = Object.entries(MEETING_ACTIONS).map(([action, spec]) => {
    const hint = ACTION_HINTS[action] ?? "";
    return `- ${action} [${spec.scope}]${hint ? `：${hint}` : ""}`;
  });
  return (
    "企业微信自建应用「会议」接口（预约会议基础管理）：创建/修改/取消预约会议、获取会议详情、获取成员会议 ID 列表。" +
    "用 action 选择接口，参数放 payload。调用前需在企业微信管理端「协作-会议-API」把本应用加入「可调用接口的应用」；" +
    "应用只能操作本应用创建的会议，发起人与参会人需在应用可见范围内。\n\n" +
    `可选 action：\n${lines.join("\n")}`
  );
}

/** 官方约束：会议时长 300 秒 ~ 86399 秒；会议 ID 列表查询跨度不超过 180 天 */
const MIN_DURATION_SECONDS = 300;
const MAX_DURATION_SECONDS = 86_399;
const MAX_LIST_SPAN_SECONDS = 180 * 24 * 60 * 60;

/**
 * 默认会议管理员注入：创建会议必填 admin_userid，查询成员会议必填 userid。
 * 只补缺省值，不覆盖调用方显式传参。
 */
function applyDefaultAdminUserid(
  defaultUserid: string | undefined,
  action: string,
  payload: Record<string, unknown>,
): string[] {
  const userid = defaultUserid?.trim();
  if (!userid) return [];

  if (action === "meeting_create") {
    if (typeof payload.admin_userid === "string" && payload.admin_userid.trim()) return [];
    payload.admin_userid = userid;
    return ["admin_userid"];
  }

  if (action === "meeting_list_by_user") {
    if (typeof payload.userid === "string" && payload.userid.trim()) return [];
    payload.userid = userid;
    return ["userid"];
  }

  return [];
}

/**
 * app 接口报 90602 时，按创建台账判断这个 meetingid 属于哪个平面：
 * - 机器人会议 → 自动转 bot-meeting 取消（若机器人客户端可用）；
 * - 自建应用会议 / 查不到 → 返回带定位指引的 MEETING_ID_INVALID，不再让调用方盲猜。
 */
async function cancelViaBotPlane(
  deps: MeetingToolDeps,
  payload: Record<string, unknown>,
): Promise<{ data?: Record<string, unknown>; error?: ServiceError }> {
  if (!deps.botMeeting) return {};
  const meetingId = String(payload.meetingid ?? "").trim();
  const botRow = findMeetingRows(deps.store, meetingId).find((row) => row.plane === "bot");
  if (!botRow) return {};
  try {
    return { data: await deps.botMeeting.invoke("meeting_cancel", { meeting_id: meetingId }) };
  } catch (err) {
    return {
      error:
        err instanceof ServiceError
          ? err
          : new ServiceError(
              "WECOM_API_ERROR",
              err instanceof Error ? err.message : String(err),
            ),
    };
  }
}

function enrichMeetingIdError(
  store: Store,
  payload: Record<string, unknown>,
  error: ServiceError | null,
): ServiceError | null {
  if (error?.code !== "MEETING_ID_INVALID") return error;

  const meetingId = String(payload.meetingid ?? "").trim();
  const rows = findMeetingRows(store, meetingId);
  const botRow = rows.find((row) => row.plane === "bot");
  if (botRow) {
    return new ServiceError(
      "MEETING_ID_INVALID",
      "该会议由机器人通道创建，自建应用会议接口无法识别（90602）",
      {
        meeting_id: meetingId,
        plane: "bot",
        title: botRow.title,
        next_action:
          "改用 bot-meeting 的 meeting_cancel（payload.meeting_id 传同一个 ID）；本服务未配置机器人会议客户端时无法自动转取消",
        suggested_tool: "bot-meeting",
      },
    );
  }

  const appRow = rows.find((row) => row.plane === "app");
  if (appRow) {
    return new ServiceError(
      "MEETING_ID_INVALID",
      "台账显示该会议由自建应用创建，但接口判定无效（90602）；会议可能已取消/已过期，或应用配置已变更",
      {
        meeting_id: meetingId,
        plane: "app",
        title: appRow.title,
        next_action:
          "先 meeting_get_info 确认状态；已取消/过期无需再取消；仍失败请核对「协作-会议-API-可调用接口的应用」配置",
        suggested_tool: "app-meeting",
      },
    );
  }

  return new ServiceError("MEETING_ID_INVALID", "会议 ID 无效，且不在本服务创建台账中", {
    meeting_id: meetingId,
    next_action:
      "用 wecom-resource.resolve（type=meeting，keyword=会议名称）从创建台账取回 meetingid；" +
      "不要使用 9 位会议号或日程里的 meeting_id；台账也查不到说明会议不是本服务创建的，应用无法操作",
    suggested_tool: "wecom-resource",
  });
}

function findMeetingRows(store: Store, meetingId: string) {
  if (!meetingId) return [];
  return store.findAppResources({
    externalId: meetingId,
    resourceType: "meeting",
    limit: 10,
  }).items;
}

function validateRequired(action: string, payload: Record<string, unknown>): void {
  const spec = MEETING_ACTIONS[action]!;
  for (const key of spec.required) {
    const value = payload[key];
    if (value === undefined || value === null || value === "") {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 缺少必填参数：${key}`);
    }
  }

  if (action === "meeting_create") {
    if (!String(payload.admin_userid ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", "meeting_create 的 admin_userid 不能为空");
    }
    if (!String(payload.title ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", "meeting_create 的 title 不能为空");
    }
    validateTimeRange(action, payload, true);
    validateMeetingAttendees(action, payload.attendees);
    validateSettings(action, payload);
    validateCalId(action, payload);
  }

  if (action === "meeting_update") {
    const hasStart = payload.meeting_start !== undefined;
    const hasDuration = payload.meeting_duration !== undefined;
    if (hasStart !== hasDuration) {
      throw new ServiceError(
        "INVALID_REQUEST",
        "meeting_update 修改 meeting_start 时必须同时指定 meeting_duration，反之亦然",
      );
    }
    if (hasStart) {
      validateTimeRange(action, payload, true);
    }
    if (payload.title !== undefined && !String(payload.title).trim()) {
      throw new ServiceError("INVALID_REQUEST", "meeting_update 的 title 不能为空字符串");
    }
    validateMeetingAttendees(action, payload.attendees);
    validateSettings(action, payload);
    validateCalId(action, payload);
  }

  if (action === "meeting_cancel" || action === "meeting_get_info") {
    if (!String(payload.meetingid ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 的 meetingid 不能为空`);
    }
  }

  if (action === "meeting_list_by_user") {
    if (!String(payload.userid ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", "meeting_list_by_user 的 userid 不能为空");
    }
    validateListQuery(action, payload);
  }
}

function validateTimeRange(
  action: string,
  payload: Record<string, unknown>,
  requireFuture: boolean,
): void {
  const start = Number(payload.meeting_start);
  const duration = Number(payload.meeting_duration);
  if (!Number.isFinite(start) || start <= 0) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 meeting_start 必须是 Unix 秒`);
  }
  if (requireFuture && start <= Math.floor(Date.now() / 1000)) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 meeting_start 必须大于当前时间`);
  }
  if (!Number.isFinite(duration)) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 meeting_duration 必须是数字秒`);
  }
  if (duration < MIN_DURATION_SECONDS || duration > MAX_DURATION_SECONDS) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `action=${action} 的 meeting_duration 取值范围为 ${MIN_DURATION_SECONDS}~${MAX_DURATION_SECONDS} 秒`,
    );
  }
}

function validateMeetingAttendees(action: string, value: unknown): void {
  if (value === undefined) return;
  const attendees = asRecord(value);
  if (!Array.isArray(attendees.userid)) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 attendees.userid 必须是数组`);
  }
  for (const item of attendees.userid as unknown[]) {
    if (!String(item ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 的 attendees.userid 不能包含空值`);
    }
  }
}

function validateSettings(action: string, payload: Record<string, unknown>): void {
  if (payload.settings === undefined) return;
  const settings = asRecord(payload.settings);
  if (Object.keys(settings).length === 0) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 settings 必须是对象`);
  }
  const password = settings.password;
  if (password !== undefined && !/^\d{4,6}$/.test(String(password))) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 settings.password 仅支持 4~6 位纯数字`);
  }
  const hosts = asRecord(settings.hosts);
  if (Array.isArray(hosts.userid) && hosts.userid.length > 10) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的主持人最多 10 人`);
  }
}

function validateCalId(action: string, payload: Record<string, unknown>): void {
  if (payload.cal_id === undefined) return;
  const calId = String(payload.cal_id);
  if (Buffer.byteLength(calId) > 64) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 cal_id 不能超过 64 字节`);
  }
}

function validateListQuery(action: string, payload: Record<string, unknown>): void {
  const hasBegin = payload.begin_time !== undefined;
  const hasEnd = payload.end_time !== undefined;
  if (hasBegin !== hasEnd) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `action=${action} 的 begin_time 与 end_time 必须同时传入或同时省略`,
    );
  }
  if (hasBegin) {
    const begin = Number(payload.begin_time);
    const end = Number(payload.end_time);
    if (!Number.isFinite(begin) || !Number.isFinite(end) || begin <= 0 || end <= 0) {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 的时间范围必须是 Unix 秒`);
    }
    if (end <= begin) {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 的 end_time 必须晚于 begin_time`);
    }
    if (end - begin > MAX_LIST_SPAN_SECONDS) {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 的时间跨度不能超过 180 天`);
    }
  }
  if (payload.limit !== undefined) {
    const limit = Number(payload.limit);
    if (!Number.isInteger(limit) || limit < 1 || limit > 100) {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 的 limit 取值范围为 1~100`);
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
  return `MEETING_${action}`.toUpperCase().slice(0, 64);
}

/** 供测试与外部引用：工具动作清单 */
export function listMeetingToolActions(): string[] {
  return Object.keys(MEETING_ACTIONS);
}

/** 供测试与外部引用：动作 scope */
export function meetingScopeOfAction(action: string): string | undefined {
  return MEETING_ACTIONS[action]?.scope;
}
