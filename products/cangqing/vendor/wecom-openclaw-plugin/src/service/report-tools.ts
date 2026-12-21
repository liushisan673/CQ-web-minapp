import type { AuthContext } from "./auth.js";
import { ServiceError } from "./errors.js";
import type { ReportAppClient } from "./report-app.js";
import type { Store } from "./store.js";
import { requireScopeWithAudit } from "./tool-guards.js";

/**
 * 自建应用汇报能力的聚合 MCP 工具：`app-report`。
 *
 * 官方「汇报」对自建应用只开放三个查询接口，用 `action` 选择：
 * - report_record_list：`POST /cgi-bin/oa/journal/get_record_list`
 * - report_record_detail：`POST /cgi-bin/oa/journal/get_record_detail`
 * - report_stat_list：`POST /cgi-bin/oa/journal/get_stat_list`
 *
 * 官方未开放提交/修改/删除汇报的服务端接口，因此本工具为只读工具。
 * 参数放在 payload 中按官方字段透传；服务端只做必填校验、scope 校验与审计。
 */

export type ReportToolDeps = {
  store: Store;
  /** 自建应用汇报客户端；未注入时返回 REPORT_UNAVAILABLE */
  reportApp?: ReportAppClient;
};

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: { auth: AuthContext }) => Promise<unknown>;
};

type ReportActionSpec = {
  path: string;
  scope: "report.read";
  required: string[];
};

const REPORT_ACTIONS: Record<string, ReportActionSpec> = {
  report_record_list: {
    path: "/cgi-bin/oa/journal/get_record_list",
    scope: "report.read",
    required: ["starttime", "endtime"],
  },
  report_record_detail: {
    path: "/cgi-bin/oa/journal/get_record_detail",
    scope: "report.read",
    required: ["journaluuid"],
  },
  report_stat_list: {
    path: "/cgi-bin/oa/journal/get_stat_list",
    scope: "report.read",
    required: ["template_id", "starttime", "endtime"],
  },
};

const ACTION_HINTS: Record<string, string> = {
  report_record_list:
    "starttime、endtime（间隔 ≤1 个月）、cursor?（首次传 0，后续传 next_cursor）、limit?（1~100，默认 100）、filters?[{key,value}]（key 支持 creator / department / template_id）；返回 journaluuid_list、next_cursor、endflag（0 还有数据 / 1 已拉完）",
  report_record_detail:
    "journaluuid（≤256 字节）；返回 template_name、report_time、submitter、receivers、readed_receivers、apply_data 表单内容、sys_journal_data 富文本、comments 评论",
  report_stat_list:
    "template_id（≤256 字节）、starttime、endtime（区间 ≤1 年）；返回 stat_list[]：汇报范围、接收人、已汇报/未汇报用户、周期与统计时间、迟交标记",
};

/** 官方约束：记录单号查询跨度 ≤1 个月，统计查询跨度 ≤1 年，单次最多 100 条 */
const MAX_RECORD_SPAN_SECONDS = 31 * 24 * 60 * 60;
const MAX_STAT_SPAN_SECONDS = 366 * 24 * 60 * 60;
const MAX_LIST_LIMIT = 100;
const MAX_FILTER_TEXT_BYTES = 256;
const FILTER_KEYS = new Set(["creator", "department", "template_id"]);

export function createReportCategoryTools(deps: ReportToolDeps): ToolDefinition[] {
  return [
    {
      name: "app-report",
      description: buildDescription(),
      inputSchema: {
        type: "object",
        additionalProperties: false,
        properties: {
          action: {
            type: "string",
            enum: Object.keys(REPORT_ACTIONS),
            description: "要执行的汇报接口动作",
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
        const spec = REPORT_ACTIONS[action];
        if (!spec) {
          throw new ServiceError(
            "INVALID_REQUEST",
            `不支持的 action：${action || "(空)"}；可选：${Object.keys(REPORT_ACTIONS).join(" / ")}`,
          );
        }

        const payload = { ...asRecord(args.payload) };
        validateRequired(action, payload);
        requireScopeWithAudit(deps.store, ctx.auth, spec.scope, auditAction(action), "report:app");

        if (!deps.reportApp) {
          throw new ServiceError(
            "REPORT_UNAVAILABLE",
            "自建应用汇报客户端未配置（需要 WECOM_CORP_ID + WECOM_APP_SECRET）",
          );
        }

        const started = Date.now();
        try {
          const result = await deps.reportApp.call(spec.path, payload);
          deps.store.recordAudit({
            requestId: ctx.auth.requestId,
            caller: ctx.auth.callerId,
            action: auditAction(action),
            resource: "report:app",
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
            resource: "report:app",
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
  const lines = Object.entries(REPORT_ACTIONS).map(([action, spec]) => {
    const hint = ACTION_HINTS[action] ?? "";
    return `- ${action} [${spec.scope}]${hint ? `：${hint}` : ""}`;
  });
  return (
    "企业微信自建应用「汇报」接口：批量获取汇报记录单号、获取汇报记录详情、获取汇报统计数据。" +
    "用 action 选择接口，参数放 payload。调用前需在企业微信管理端「应用管理-汇报-API」把本应用加入「可调用接口的应用」。" +
    "官方仅开放查询接口，不支持通过服务端提交/修改/删除汇报；表单 template_id 可在管理后台汇报内容设置页获取。" +
    "记录单号查询时间跨度不超过 1 个月，单次最多 100 条；统计查询跨度不超过 1 年。\n\n" +
    `可选 action：\n${lines.join("\n")}`
  );
}

function validateRequired(action: string, payload: Record<string, unknown>): void {
  const spec = REPORT_ACTIONS[action]!;
  for (const key of spec.required) {
    const value = payload[key];
    if (value === undefined || value === null || value === "") {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 缺少必填参数：${key}`);
    }
  }

  if (action === "report_record_detail") {
    validateBoundedText("report_record_detail", payload, "journaluuid");
    return;
  }

  if (action === "report_stat_list") {
    validateBoundedText("report_stat_list", payload, "template_id");
    validateTimeRange(action, payload, MAX_STAT_SPAN_SECONDS);
    return;
  }

  validateTimeRange(action, payload, MAX_RECORD_SPAN_SECONDS);

  if (payload.cursor === undefined || payload.cursor === null) {
    payload.cursor = 0;
  } else {
    const cursor = Number(payload.cursor);
    if (!Number.isInteger(cursor) || cursor < 0) {
      throw new ServiceError("INVALID_REQUEST", "report_record_list 的 cursor 必须是非负整数");
    }
    payload.cursor = cursor;
  }

  if (payload.limit === undefined || payload.limit === null) {
    payload.limit = MAX_LIST_LIMIT;
  } else {
    const limit = Number(payload.limit);
    if (!Number.isInteger(limit) || limit < 1 || limit > MAX_LIST_LIMIT) {
      throw new ServiceError(
        "INVALID_REQUEST",
        `report_record_list 的 limit 必须是 1~${MAX_LIST_LIMIT} 的整数`,
      );
    }
    payload.limit = limit;
  }

  if (payload.filters === undefined || payload.filters === null) return;
  if (!Array.isArray(payload.filters)) {
    throw new ServiceError("INVALID_REQUEST", "report_record_list 的 filters 必须是数组");
  }
  for (const item of payload.filters) {
    const filter = asRecord(item);
    const key = String(filter.key ?? "").trim();
    if (!FILTER_KEYS.has(key)) {
      throw new ServiceError(
        "INVALID_REQUEST",
        `report_record_list 的 filters[].key 不支持：${key || "(空)"}；可选：${[...FILTER_KEYS].join(" / ")}`,
      );
    }
    if (filter.value === undefined || filter.value === null || String(filter.value).trim() === "") {
      throw new ServiceError("INVALID_REQUEST", "report_record_list 的 filters[].value 不能为空");
    }
    if (Buffer.byteLength(String(filter.value), "utf8") > MAX_FILTER_TEXT_BYTES) {
      throw new ServiceError(
        "INVALID_REQUEST",
        `report_record_list 的 filters[].value 不能超过 ${MAX_FILTER_TEXT_BYTES} 字节`,
      );
    }
  }
}

function validateTimeRange(action: string, payload: Record<string, unknown>, maxSpanSeconds: number): void {
  const start = requireTimestamp(action, payload, "starttime");
  const end = requireTimestamp(action, payload, "endtime");
  if (end <= start) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 endtime 必须大于 starttime`);
  }
  if (end - start > maxSpanSeconds) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `action=${action} 的查询时间跨度不能超过 ${Math.round(maxSpanSeconds / 86_400)} 天`,
    );
  }
}

function validateBoundedText(action: string, payload: Record<string, unknown>, key: string): void {
  const value = String(payload[key] ?? "").trim();
  if (!value) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 ${key} 不能为空`);
  }
  if (Buffer.byteLength(value, "utf8") > 256) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 ${key} 不能超过 256 字节`);
  }
}

function requireTimestamp(
  action: string,
  payload: Record<string, unknown>,
  key: string,
): number {
  const value = Number(payload[key]);
  if (!Number.isInteger(value) || value <= 0) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `action=${action} 的 ${key} 必须是 Unix 秒时间戳`,
    );
  }
  return value;
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

function auditAction(action: string): string {
  return `REPORT_${action}`.toUpperCase().slice(0, 64);
}

/** 供测试与外部引用：工具动作清单 */
export function listReportToolActions(): string[] {
  return Object.keys(REPORT_ACTIONS);
}

/** 供测试与外部引用：动作 scope */
export function reportScopeOfAction(action: string): string | undefined {
  return REPORT_ACTIONS[action]?.scope;
}
