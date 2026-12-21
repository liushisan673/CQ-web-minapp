import type { AuthContext } from "./auth.js";
import { ServiceError } from "./errors.js";
import type { HrAppClient } from "./hr-app.js";
import type { Store } from "./store.js";
import { requireScopeWithAudit } from "./tool-guards.js";

/**
 * 自建应用人事助手能力的聚合 MCP 工具：`app-hr`。
 *
 * 官方「人事助手」对自建应用开放三个员工花名册接口，用 `action` 选择：
 * - hr_fields_get：`GET  /cgi-bin/hr/get_fields`
 * - hr_staff_get：`POST /cgi-bin/hr/get_staff_info`
 * - hr_staff_update：`POST /cgi-bin/hr/update_staff_info`
 *
 * 参数放在 payload 中按官方字段透传；服务端只做必填校验、scope 校验与审计。
 * 员工需在应用可见范围内；年龄、社会工龄、员工状态三个字段不支持更新。
 */

export type HrToolDeps = {
  store: Store;
  /** 自建应用人事助手客户端；未注入时返回 HR_UNAVAILABLE */
  hrApp?: HrAppClient;
};

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: { auth: AuthContext }) => Promise<unknown>;
};

type HrActionSpec = {
  path: string;
  method: "GET" | "POST";
  scope: "hr.read" | "hr.write";
  required: string[];
};

const HR_ACTIONS: Record<string, HrActionSpec> = {
  hr_fields_get: {
    path: "/cgi-bin/hr/get_fields",
    method: "GET",
    scope: "hr.read",
    required: [],
  },
  hr_staff_get: {
    path: "/cgi-bin/hr/get_staff_info",
    method: "POST",
    scope: "hr.read",
    required: ["userid"],
  },
  hr_staff_update: {
    path: "/cgi-bin/hr/update_staff_info",
    method: "POST",
    scope: "hr.write",
    required: ["userid"],
  },
};

const ACTION_HINTS: Record<string, string> = {
  hr_fields_get:
    "无参数；返回 group_list[{group_id,group_name,field_list[{fieldid,field_name,field_type,value_type,is_must,option_list}]}]；字段类型：1 文本 / 2 选项 / 3 时间 / 4 图片 / 5 单文件 / 6 多文件",
  hr_staff_get:
    "userid；可选 get_all（默认 false）、fieldids[{fieldid,sub_idx}]（get_all=false 时必填，sub_idx 默认 0）；可重复组：1 教育经历 / 2 工作经历 / 3 家庭成员 / 4 紧急联系人 / 5 合同信息；返回 field_info[{fieldid,sub_idx,result,value_type,value_string/value_uint64/value_uint32/value_int64/value_mobile/value_file}]",
  hr_staff_update:
    "userid；update_items[{fieldid,sub_idx,value_string/value_uint64/value_uint32/value_int64/value_mobile}]、remove_items[{group_type,sub_idx}]、insert_items[{group_type,item:[...]}] 至少传一个；年龄 11006、社会工龄 11012、员工状态 12004 不支持更新；返回 update_results/remove_results/insert_result 的逐项结果码",
};

/** 官方约束：可重复字段组 group_type 1~5；以下字段不支持更新 */
const REPEAT_GROUP_TYPES = new Set([1, 2, 3, 4, 5]);
const FORBIDDEN_UPDATE_FIELDIDS = new Set([11006, 11012, 12004]);

export function createHrCategoryTools(deps: HrToolDeps): ToolDefinition[] {
  return [
    {
      name: "app-hr",
      description: buildDescription(),
      inputSchema: {
        type: "object",
        additionalProperties: false,
        properties: {
          action: {
            type: "string",
            enum: Object.keys(HR_ACTIONS),
            description: "要执行的人事助手接口动作",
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
        const spec = HR_ACTIONS[action];
        if (!spec) {
          throw new ServiceError(
            "INVALID_REQUEST",
            `不支持的 action：${action || "(空)"}；可选：${Object.keys(HR_ACTIONS).join(" / ")}`,
          );
        }

        const payload = { ...asRecord(args.payload) };
        validateRequired(action, payload);
        requireScopeWithAudit(deps.store, ctx.auth, spec.scope, auditAction(action), "hr:app");

        if (!deps.hrApp) {
          throw new ServiceError(
            "HR_UNAVAILABLE",
            "自建应用人事助手客户端未配置（需要 WECOM_CORP_ID + WECOM_APP_SECRET）",
          );
        }

        const started = Date.now();
        try {
          const result =
            spec.method === "GET"
              ? await deps.hrApp.get(spec.path)
              : await deps.hrApp.post(spec.path, payload);
          deps.store.recordAudit({
            requestId: ctx.auth.requestId,
            caller: ctx.auth.callerId,
            action: auditAction(action),
            resource: "hr:app",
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
            resource: "hr:app",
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
  const lines = Object.entries(HR_ACTIONS).map(([action, spec]) => {
    const hint = ACTION_HINTS[action] ?? "";
    return `- ${action} [${spec.scope}]${hint ? `：${hint}` : ""}`;
  });
  return (
    "企业微信自建应用「人事助手」接口：读取员工字段配置、读取员工花名册、更新员工花名册。" +
    "用 action 选择接口，参数放 payload。调用前需在企业微信管理端「应用管理-人事助手-API」把本应用加入「可调用接口的应用」，" +
    "被查询/更新的员工需在应用可见范围内。年龄、社会工龄、员工状态三个字段不支持更新；" +
    "更新结果按字段返回 1 成功 / 2 失败 / 3 未找到字段 / 4 必填字段缺失 / 5 不支持更新。\n\n" +
    `可选 action：\n${lines.join("\n")}`
  );
}

function validateRequired(action: string, payload: Record<string, unknown>): void {
  const spec = HR_ACTIONS[action]!;
  for (const key of spec.required) {
    const value = payload[key];
    if (value === undefined || value === null || value === "") {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 缺少必填参数：${key}`);
    }
  }

  if (action === "hr_fields_get") return;

  requireNonEmptyString(action, payload, "userid");
  if (action === "hr_staff_get") {
    validateStaffGet(payload);
    return;
  }
  validateStaffUpdate(payload);
}

function validateStaffGet(payload: Record<string, unknown>): void {
  const getAll =
    payload.get_all === undefined || payload.get_all === null ? false : payload.get_all;
  if (typeof getAll !== "boolean") {
    throw new ServiceError("INVALID_REQUEST", "hr_staff_get 的 get_all 必须是布尔值");
  }
  payload.get_all = getAll;

  if (getAll) {
    if (payload.fieldids !== undefined) {
      // 官方语义：get_all=true 时 fieldids 会被忽略，这里直接移除避免误解
      delete payload.fieldids;
    }
    return;
  }

  const fieldids = payload.fieldids;
  if (!Array.isArray(fieldids) || fieldids.length === 0) {
    throw new ServiceError(
      "INVALID_REQUEST",
      "hr_staff_get 在 get_all=false 时 fieldids 必须是非空数组",
    );
  }
  for (const item of fieldids) {
    const field = asRecord(item);
    const fieldid = Number(field.fieldid);
    if (!Number.isInteger(fieldid) || fieldid <= 0) {
      throw new ServiceError("INVALID_REQUEST", "hr_staff_get 的 fieldids[].fieldid 必须是正整数");
    }
    field.fieldid = fieldid;
    if (field.sub_idx === undefined || field.sub_idx === null) {
      field.sub_idx = 0;
      continue;
    }
    const subIdx = Number(field.sub_idx);
    if (!Number.isInteger(subIdx) || subIdx < 0) {
      throw new ServiceError(
        "INVALID_REQUEST",
        "hr_staff_get 的 fieldids[].sub_idx 必须是非负整数",
      );
    }
    field.sub_idx = subIdx;
  }
}

function validateStaffUpdate(payload: Record<string, unknown>): void {
  const updateItems = asOptionalArray(payload.update_items, "update_items");
  const removeItems = asOptionalArray(payload.remove_items, "remove_items");
  const insertItems = asOptionalArray(payload.insert_items, "insert_items");

  if (updateItems.length === 0 && removeItems.length === 0 && insertItems.length === 0) {
    throw new ServiceError(
      "INVALID_REQUEST",
      "hr_staff_update 需要至少提供 update_items / remove_items / insert_items 之一（且不能为空数组）",
    );
  }

  for (const item of updateItems) {
    const field = asRecord(item);
    const fieldid = Number(field.fieldid);
    if (!Number.isInteger(fieldid) || fieldid <= 0) {
      throw new ServiceError(
        "INVALID_REQUEST",
        "hr_staff_update 的 update_items[].fieldid 必须是正整数",
      );
    }
    if (FORBIDDEN_UPDATE_FIELDIDS.has(fieldid)) {
      throw new ServiceError(
        "INVALID_REQUEST",
        `hr_staff_update 不支持更新字段 ${fieldid}（年龄 11006 / 社会工龄 11012 / 员工状态 12004 为只读字段）`,
      );
    }
    field.fieldid = fieldid;
    validateSubIdx(field, "hr_staff_update 的 update_items[].sub_idx", true);
  }

  for (const item of removeItems) {
    const group = asRecord(item);
    validateGroupType(group, "hr_staff_update 的 remove_items[].group_type");
    validateSubIdx(group, "hr_staff_update 的 remove_items[].sub_idx", false);
  }

  for (const item of insertItems) {
    const group = asRecord(item);
    validateGroupType(group, "hr_staff_update 的 insert_items[].group_type");
    if (group.item === undefined || group.item === null) continue;
    if (!Array.isArray(group.item)) {
      throw new ServiceError(
        "INVALID_REQUEST",
        "hr_staff_update 的 insert_items[].item 必须是数组",
      );
    }
    for (const child of group.item) {
      const field = asRecord(child);
      const fieldid = Number(field.fieldid);
      if (!Number.isInteger(fieldid) || fieldid <= 0) {
        throw new ServiceError(
          "INVALID_REQUEST",
          "hr_staff_update 的 insert_items[].item[].fieldid 必须是正整数",
        );
      }
      if (FORBIDDEN_UPDATE_FIELDIDS.has(fieldid)) {
        throw new ServiceError(
          "INVALID_REQUEST",
          `hr_staff_update 不支持更新字段 ${fieldid}（年龄 11006 / 社会工龄 11012 / 员工状态 12004 为只读字段）`,
        );
      }
      field.fieldid = fieldid;
      validateSubIdx(field, "hr_staff_update 的 insert_items[].item[].sub_idx", true);
    }
  }
}

function asOptionalArray(value: unknown, key: string): unknown[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value)) {
    throw new ServiceError("INVALID_REQUEST", `hr_staff_update 的 ${key} 必须是数组`);
  }
  return value;
}

function validateGroupType(group: Record<string, unknown>, label: string): void {
  const groupType = Number(group.group_type);
  if (!REPEAT_GROUP_TYPES.has(groupType)) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `${label} 只支持 1 教育经历 / 2 工作经历 / 3 家庭成员 / 4 紧急联系人 / 5 合同信息`,
    );
  }
  group.group_type = groupType;
}

function validateSubIdx(record: Record<string, unknown>, label: string, optional: boolean): void {
  if (optional && (record.sub_idx === undefined || record.sub_idx === null)) {
    record.sub_idx = 0;
    return;
  }
  const subIdx = Number(record.sub_idx);
  if (!Number.isInteger(subIdx) || subIdx < 0) {
    throw new ServiceError("INVALID_REQUEST", `${label} 必须是非负整数`);
  }
  record.sub_idx = subIdx;
}

function requireNonEmptyString(action: string, payload: Record<string, unknown>, key: string): void {
  if (!String(payload[key] ?? "").trim()) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 ${key} 不能为空`);
  }
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

function auditAction(action: string): string {
  return `HR_${action}`.toUpperCase().slice(0, 64);
}

/** 供测试与外部引用：工具动作清单 */
export function listHrToolActions(): string[] {
  return Object.keys(HR_ACTIONS);
}

/** 供测试与外部引用：动作 scope */
export function hrScopeOfAction(action: string): string | undefined {
  return HR_ACTIONS[action]?.scope;
}
