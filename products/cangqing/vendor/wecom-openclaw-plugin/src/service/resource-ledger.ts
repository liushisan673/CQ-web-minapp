import type { AuthContext } from "./auth.js";
import { log } from "./logger.js";
import type { AppResourcePlane, AppResourceType, Store } from "./store.js";

/**
 * 应用资源台账写入。
 *
 * 企业微信多数列表接口要求先有父级 ID（cal_id / docid / userid），服务端没有
 * 「列出本应用创建过的资源」的官方接口，因此在创建类 action 成功后，把返回的
 * 资源 ID 记到本地 app_resource 表，供 `wecom-resource.list` 查询。
 *
 * 台账只做旁路记录：写失败只打日志，不影响主流程。
 */

export type AppResourceWrite = {
  plane?: AppResourcePlane;
  resourceType: AppResourceType;
  externalId: string;
  parentId?: string;
  title?: string;
  url?: string;
};

export function recordAppResourceSafe(
  store: Store,
  auth: Pick<AuthContext, "callerId">,
  input: AppResourceWrite & { sourceAction: string; corpId?: string },
): void {
  try {
    store.upsertAppResource({
      plane: input.plane ?? "app",
      resourceType: input.resourceType,
      externalId: input.externalId,
      parentId: input.parentId ?? null,
      title: input.title ?? null,
      url: input.url ?? null,
      caller: auth.callerId,
      sourceAction: input.sourceAction,
      corpId: input.corpId ?? null,
    });
  } catch (err) {
    log.warn("resource_ledger_write_failed", {
      resource_type: input.resourceType,
      source_action: input.sourceAction,
      message: err instanceof Error ? err.message : String(err),
    });
  }
}

/** 创建成功后统一写台账；抽不到 ID 时静默跳过（官方响应结构可能随版本变化） */
export function recordCreatedResourcesSafe(
  store: Store,
  auth: Pick<AuthContext, "callerId">,
  params: {
    action: string;
    payload: Record<string, unknown>;
    result: unknown;
    plane?: AppResourcePlane;
    /** 文档类工具的分类（DOC / SHEET / SMARTPAGE / SMARTSHEET），用于判定资源类型 */
    category?: string;
    corpId?: string;
  },
): void {
  const plane = params.plane ?? "app";
  for (const item of extractCreatedResources(params.action, params.payload, params.result, {
    plane,
    category: params.category,
  })) {
    recordAppResourceSafe(store, auth, {
      ...item,
      plane,
      sourceAction: params.action,
      corpId: params.corpId,
    });
  }
}

export function extractCreatedResources(
  action: string,
  payload: Record<string, unknown>,
  result: unknown,
  options: { plane?: AppResourcePlane; category?: string } = {},
): AppResourceWrite[] {
  if (options.plane === "bot") {
    return extractBotCreatedResources(action, payload, result, options.category);
  }
  const data = asRecord(result);
  switch (action) {
    case "create": {
      // 自建应用文档创建：create_doc 返回 docid / url
      const docType = appDocResourceType(payload.doc_type);
      const externalId = text(data.docid);
      if (!docType || !externalId) return [];
      return [
        {
          resourceType: docType,
          externalId,
          title: text(payload.doc_name),
          url: text(data.url),
        },
      ];
    }
    case "calendar_create": {
      const externalId = text(data.cal_id);
      const calendar = asRecord(payload.calendar);
      if (!externalId) return [];
      return [{ resourceType: "calendar", externalId, title: text(calendar.summary) }];
    }
    case "schedule_create": {
      const externalId = text(data.schedule_id);
      const schedule = asRecord(payload.schedule);
      const calId = text(schedule.cal_id);
      if (!externalId) return [];
      return [
        {
          resourceType: "schedule",
          externalId,
          ...(calId ? { parentId: calId } : {}),
          title: text(schedule.summary),
        },
      ];
    }
    case "meeting_create": {
      const externalId = text(data.meetingid);
      if (!externalId) return [];
      return [{ resourceType: "meeting", externalId, title: text(payload.title) }];
    }
    case "booking_book":
    case "booking_book_by_schedule":
    case "booking_book_by_meeting": {
      const externalId = text(data.booking_id);
      if (!externalId) return [];
      return [
        {
          resourceType: "booking",
          externalId,
          ...(text(payload.meetingroom_id)
            ? { parentId: text(payload.meetingroom_id) }
            : {}),
        },
      ];
    }
    case "group_create": {
      const externalId = text(payload.groupid);
      if (!externalId) return [];
      return [
        { resourceType: "mail_group", externalId, title: text(payload.groupname) },
      ];
    }
    case "publicmail_create": {
      const externalId = text(data.id);
      if (!externalId) return [];
      return [{ resourceType: "public_mail", externalId, title: text(payload.name) }];
    }
    default:
      return [];
  }
}

/**
 * 机器人平面：robot-MCP 返回结构随工具而异（规范化的 docId 与原始 docid 都可能出现），
 * 这里做宽松抽取，顶层找不到再看一层嵌套；抽不到就跳过。
 */
function extractBotCreatedResources(
  action: string,
  payload: Record<string, unknown>,
  result: unknown,
  category?: string,
): AppResourceWrite[] {
  const data = asRecord(result);

  if (action === "create" || action === "create_with_content") {
    const resourceType = botDocResourceType(category, payload.doc_type);
    const externalId = pick(data, "docId") ?? pick(data, "docid");
    if (!resourceType || !externalId) return [];
    return [
      {
        resourceType,
        externalId,
        title: text(payload.name) ?? text(payload.doc_name) ?? text(data.title),
        url: text(data.url),
      },
    ];
  }

  if (action === "calendar_schedules_create") {
    const externalId = pick(data, "schedule_id");
    if (!externalId) return [];
    const calId = text(payload.calendar_id);
    return [
      {
        resourceType: "schedule",
        externalId,
        ...(calId ? { parentId: calId } : {}),
        title: text(payload.summary),
      },
    ];
  }

  if (action === "meeting_create") {
    const externalId = pick(data, "meeting_id") ?? pick(data, "meetingid");
    if (!externalId) return [];
    return [{ resourceType: "meeting", externalId, title: text(payload.subject) }];
  }

  if (action === "todo_create") {
    const externalId = pick(data, "todo_id") ?? pick(data, "id");
    if (!externalId) return [];
    return [{ resourceType: "todo", externalId, title: text(payload.title) }];
  }

  return [];
}

/** 机器人文档工具按分类判定类型；doc 工具再按 doc_type 细分 */
function botDocResourceType(
  category: string | undefined,
  docType: unknown,
): AppResourceType | undefined {
  if (category === "SHEET") return "sheet";
  if (category === "SMARTPAGE") return "smartpage";
  if (category === "SMARTSHEET") return "smartsheet";
  if (category === "DOC") return appDocResourceType(docType) ?? "doc";
  return undefined;
}

/** 顶层取不到时，再看 data / result / schedule / meeting / todo 一层嵌套 */
function pick(record: Record<string, unknown>, key: string): string | undefined {
  const direct = text(record[key]);
  if (direct) return direct;
  for (const nestedKey of ["data", "result", "schedule", "meeting", "todo"]) {
    const value = text(asRecord(record[nestedKey])[key]);
    if (value) return value;
  }
  return undefined;
}

/** 官方 doc_type：3 文档 / 4 表格 / 10 智能表格 / 11 智能文档 */
export function appDocResourceType(value: unknown): AppResourceType | undefined {
  const code = Number(value);
  if (code === 3) return "doc";
  if (code === 4) return "sheet";
  if (code === 10) return "smartsheet";
  if (code === 11) return "smartpage";
  return undefined;
}

function text(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  const trimmed = value.trim();
  return trimmed ? trimmed : undefined;
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}
