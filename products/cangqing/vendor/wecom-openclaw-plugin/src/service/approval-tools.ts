import type { AuthContext } from "./auth.js";
import type { ApprovalAppClient } from "./approval-app.js";
import { ServiceError } from "./errors.js";
import type { Store } from "./store.js";
import { requireScopeWithAudit } from "./tool-guards.js";

/**
 * 自建应用审批能力的聚合 MCP 工具：`app-oa`。
 *
 * 官方「审批」应用对自建应用开放四个服务端接口，用 `action` 选择：
 * - approval_template_get：`POST /cgi-bin/oa/gettemplatedetail`
 * - approval_submit：`POST /cgi-bin/oa/applyevent`
 * - approval_list：`POST /cgi-bin/oa/getapprovalinfo`
 * - approval_detail：`POST /cgi-bin/oa/getapprovaldetail`
 *
 * 参数放在 payload 中按官方字段透传；服务端只做必填校验、scope 校验与审计。
 * 审批申请状态变化通过「审批状态通知事件」（sys_approval_change）回调推送，
 * 属于入站事件，不在本工具内。
 */

export type ApprovalToolDeps = {
  store: Store;
  /** 自建应用审批客户端；未注入时返回 APPROVAL_UNAVAILABLE */
  approvalApp?: ApprovalAppClient;
};

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: { auth: AuthContext }) => Promise<unknown>;
};

type ApprovalActionSpec = {
  path: string;
  scope: "approval.read" | "approval.write";
  required: string[];
};

const APPROVAL_ACTIONS: Record<string, ApprovalActionSpec> = {
  approval_template_get: {
    path: "/cgi-bin/oa/gettemplatedetail",
    scope: "approval.read",
    required: ["template_id"],
  },
  approval_submit: {
    path: "/cgi-bin/oa/applyevent",
    scope: "approval.write",
    required: ["creator_userid", "template_id", "apply_data", "summary_list"],
  },
  approval_list: {
    path: "/cgi-bin/oa/getapprovalinfo",
    scope: "approval.read",
    required: ["starttime", "endtime"],
  },
  approval_detail: {
    path: "/cgi-bin/oa/getapprovaldetail",
    scope: "approval.read",
    required: ["sp_no"],
  },
};

const ACTION_HINTS: Record<string, string> = {
  approval_template_get:
    "template_id；返回 template_names 与 template_content.controls（control 类型、id、title、require，以及 Date/Selector/Contact/Table/Attendance 等控件的 config）",
  approval_submit:
    "creator_userid、template_id、apply_data{contents[{control,id,value}]}、summary_list[{summary_info[{text,lang}]}]（最多 3 行）；可选 use_template_approver（0-接口指定审批人/抄送人，默认 0；1-使用模板后台流程）、process{node_list[{type,apv_rel,userid[]}]}（use_template_approver=0 时必填）、choose_department；返回 sp_no",
  approval_list:
    "starttime、endtime（Unix 秒，endtime 必须大于 starttime，跨度不超过 31 天）；可选 new_cursor（默认空串）、size（1~100，默认 100）、filters[{key,value}]（key 支持 template_id / creator / department / sp_status / record_type）；返回 sp_no_list 与 new_next_cursor",
  approval_detail:
    "sp_no；返回 sp_name、sp_status（1 审批中 / 2 已通过 / 3 已驳回 / 4 已撤销 / 6 通过后撤销 / 7 已删除 / 10 已支付）、applyer、sp_record 审批流程、notifyer 抄送、apply_data 表单内容、comments 备注、process_list 流程节点",
};

/** 官方约束：批量拉取时间跨度不超过 31 天，单次最多 100 条，频率 600 次/分 */
const MAX_LIST_SPAN_SECONDS = 31 * 24 * 60 * 60;
const MAX_LIST_SIZE = 100;
const MAX_SUMMARY_ROWS = 3;
const FILTER_KEYS = new Set([
  "template_id",
  "creator",
  "department",
  "sp_status",
  "record_type",
]);

export function createApprovalCategoryTools(deps: ApprovalToolDeps): ToolDefinition[] {
  return [
    {
      name: "app-oa",
      description: buildDescription(),
      inputSchema: {
        type: "object",
        additionalProperties: false,
        properties: {
          action: {
            type: "string",
            enum: Object.keys(APPROVAL_ACTIONS),
            description: "要执行的审批接口动作",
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
        const spec = APPROVAL_ACTIONS[action];
        if (!spec) {
          throw new ServiceError(
            "INVALID_REQUEST",
            `不支持的 action：${action || "(空)"}；可选：${Object.keys(APPROVAL_ACTIONS).join(" / ")}`,
          );
        }

        const payload = { ...asRecord(args.payload) };
        validateRequired(action, payload);
        requireScopeWithAudit(deps.store, ctx.auth, spec.scope, auditAction(action), "approval:app");

        if (!deps.approvalApp) {
          throw new ServiceError(
            "APPROVAL_UNAVAILABLE",
            "自建应用审批客户端未配置（需要 WECOM_CORP_ID + WECOM_APP_SECRET）",
          );
        }

        const started = Date.now();
        try {
          const result = await deps.approvalApp.call(spec.path, payload);
          deps.store.recordAudit({
            requestId: ctx.auth.requestId,
            caller: ctx.auth.callerId,
            action: auditAction(action),
            resource: "approval:app",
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
            resource: "approval:app",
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
  const lines = Object.entries(APPROVAL_ACTIONS).map(([action, spec]) => {
    const hint = ACTION_HINTS[action] ?? "";
    return `- ${action} [${spec.scope}]${hint ? `：${hint}` : ""}`;
  });
  return (
    "企业微信自建应用「审批」接口：获取审批模板详情、代员工提交审批申请、批量获取审批编号、获取审批申请详情。" +
    "用 action 选择接口，参数放 payload。调用前需在企业微信管理端「应用管理-审批-API」把本应用加入「可调用接口的应用」，" +
    "提交申请时申请人需在应用可见范围内；接口频率 600 次/分钟。" +
    "暂不支持通过接口提交打卡补卡、调班模板；审批状态变化需在应用回调中订阅「审批状态通知事件」（sys_approval_change）。\n\n" +
    `可选 action：\n${lines.join("\n")}`
  );
}

function validateRequired(action: string, payload: Record<string, unknown>): void {
  const spec = APPROVAL_ACTIONS[action]!;
  for (const key of spec.required) {
    const value = payload[key];
    if (value === undefined || value === null || value === "") {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 缺少必填参数：${key}`);
    }
  }

  if (action === "approval_template_get") {
    requireNonEmptyString(action, payload, "template_id");
    return;
  }

  if (action === "approval_detail") {
    requireNonEmptyString(action, payload, "sp_no");
    return;
  }

  if (action === "approval_list") {
    validateListPayload(payload);
    return;
  }

  validateSubmitPayload(payload);
}

function validateListPayload(payload: Record<string, unknown>): void {
  const start = toTimestamp(payload.starttime);
  const end = toTimestamp(payload.endtime);
  if (start === null || end === null) {
    throw new ServiceError("INVALID_REQUEST", "approval_list 的 starttime / endtime 必须是 Unix 秒时间戳");
  }
  if (end <= start) {
    throw new ServiceError("INVALID_REQUEST", "approval_list 的 endtime 必须大于 starttime");
  }
  if (end - start > MAX_LIST_SPAN_SECONDS) {
    throw new ServiceError("INVALID_REQUEST", "approval_list 的查询时间跨度不能超过 31 天");
  }

  if (payload.new_cursor === undefined || payload.new_cursor === null) {
    payload.new_cursor = "";
  } else if (typeof payload.new_cursor !== "string") {
    throw new ServiceError("INVALID_REQUEST", "approval_list 的 new_cursor 必须是字符串");
  }

  if (payload.size === undefined || payload.size === null) {
    payload.size = MAX_LIST_SIZE;
  } else {
    const size = Number(payload.size);
    if (!Number.isInteger(size) || size < 1 || size > MAX_LIST_SIZE) {
      throw new ServiceError(
        "INVALID_REQUEST",
        `approval_list 的 size 必须是 1~${MAX_LIST_SIZE} 的整数`,
      );
    }
  }

  if (payload.filters === undefined || payload.filters === null) return;
  if (!Array.isArray(payload.filters)) {
    throw new ServiceError("INVALID_REQUEST", "approval_list 的 filters 必须是数组");
  }
  for (const item of payload.filters) {
    const filter = asRecord(item);
    const key = String(filter.key ?? "").trim();
    if (!FILTER_KEYS.has(key)) {
      throw new ServiceError(
        "INVALID_REQUEST",
        `approval_list 的 filters[].key 不支持：${key || "(空)"}；可选：${[...FILTER_KEYS].join(" / ")}`,
      );
    }
    if (filter.value === undefined || filter.value === null || filter.value === "") {
      throw new ServiceError("INVALID_REQUEST", "approval_list 的 filters[].value 不能为空");
    }
  }
}

function validateSubmitPayload(payload: Record<string, unknown>): void {
  requireNonEmptyString("approval_submit", payload, "creator_userid");
  requireNonEmptyString("approval_submit", payload, "template_id");

  const useTemplateApprover =
    payload.use_template_approver === undefined || payload.use_template_approver === null
      ? 0
      : Number(payload.use_template_approver);
  if (![0, 1].includes(useTemplateApprover)) {
    throw new ServiceError(
      "INVALID_REQUEST",
      "approval_submit 的 use_template_approver 只支持 0（接口指定审批人）或 1（使用模板流程）",
    );
  }
  payload.use_template_approver = useTemplateApprover;

  validateApplyData(payload.apply_data);
  validateSummaryList(payload.summary_list);

  if (useTemplateApprover === 0) {
    validateProcess(payload.process);
  }
}

function validateApplyData(value: unknown): void {
  const applyData = asRecord(value);
  const contents = applyData.contents;
  if (!Array.isArray(contents) || contents.length === 0) {
    throw new ServiceError(
      "INVALID_REQUEST",
      "approval_submit 的 apply_data.contents 必须是非空数组，元素形如 {control,id,value}",
    );
  }
  for (const item of contents) {
    const content = asRecord(item);
    if (!String(content.control ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", "approval_submit 的 apply_data.contents[].control 不能为空");
    }
    if (!String(content.id ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", "approval_submit 的 apply_data.contents[].id 不能为空");
    }
    if (content.value === undefined || content.value === null) {
      throw new ServiceError("INVALID_REQUEST", "approval_submit 的 apply_data.contents[].value 不能为空");
    }
    if (typeof content.value !== "object" || Array.isArray(content.value)) {
      throw new ServiceError(
        "INVALID_REQUEST",
        "approval_submit 的 apply_data.contents[].value 必须是对象",
      );
    }
  }
}

function validateSummaryList(value: unknown): void {
  if (!Array.isArray(value) || value.length === 0) {
    throw new ServiceError(
      "INVALID_REQUEST",
      "approval_submit 的 summary_list 必须是非空数组，最多 3 行",
    );
  }
  if (value.length > MAX_SUMMARY_ROWS) {
    throw new ServiceError("INVALID_REQUEST", `approval_submit 的 summary_list 最多 ${MAX_SUMMARY_ROWS} 行`);
  }
  for (const row of value) {
    const summary = asRecord(row);
    const info = summary.summary_info;
    if (!Array.isArray(info) || info.length === 0) {
      throw new ServiceError(
        "INVALID_REQUEST",
        "approval_submit 的 summary_list[].summary_info 必须是非空数组",
      );
    }
    for (const entry of info) {
      const line = asRecord(entry);
      if (!String(line.text ?? "").trim()) {
        throw new ServiceError(
          "INVALID_REQUEST",
          "approval_submit 的 summary_list[].summary_info[].text 不能为空",
        );
      }
      if (!String(line.lang ?? "").trim()) {
        throw new ServiceError(
          "INVALID_REQUEST",
          "approval_submit 的 summary_list[].summary_info[].lang 不能为空（中文用 zh_CN）",
        );
      }
    }
  }
}

function validateProcess(value: unknown): void {
  const process = asRecord(value);
  const nodes = process.node_list;
  if (!Array.isArray(nodes) || nodes.length === 0) {
    throw new ServiceError(
      "INVALID_REQUEST",
      "approval_submit 在 use_template_approver=0 时必须提供 process.node_list（非空数组）",
    );
  }
  for (const item of nodes) {
    const node = asRecord(item);
    const type = Number(node.type);
    if (![1, 2, 3].includes(type)) {
      throw new ServiceError(
        "INVALID_REQUEST",
        "approval_submit 的 process.node_list[].type 只支持 1（审批人）/ 2（抄送人）/ 3（办理人）",
      );
    }
    if (type === 1 || type === 3) {
      const apvRel = Number(node.apv_rel);
      if (![1, 2, 3].includes(apvRel)) {
        throw new ServiceError(
          "INVALID_REQUEST",
          "approval_submit 的审批/办理节点必须提供 apv_rel：1-会签 / 2-或签 / 3-依次审批",
        );
      }
    }
    const userids = node.userid;
    if (!Array.isArray(userids) || userids.length === 0) {
      throw new ServiceError(
        "INVALID_REQUEST",
        "approval_submit 的 process.node_list[].userid 必须是非空数组",
      );
    }
    for (const userid of userids) {
      if (!String(userid ?? "").trim()) {
        throw new ServiceError(
          "INVALID_REQUEST",
          "approval_submit 的 process.node_list[].userid 不能包含空值",
        );
      }
    }
  }
}

function requireNonEmptyString(action: string, payload: Record<string, unknown>, key: string): void {
  if (!String(payload[key] ?? "").trim()) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 ${key} 不能为空`);
  }
}

function toTimestamp(value: unknown): number | null {
  if (typeof value === "number") {
    return Number.isFinite(value) && value > 0 ? value : null;
  }
  const text = String(value ?? "").trim();
  if (!/^\d+$/.test(text)) return null;
  const parsed = Number(text);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

function auditAction(action: string): string {
  return `APPROVAL_${action}`.toUpperCase().slice(0, 64);
}

/** 供测试与外部引用：工具动作清单 */
export function listApprovalToolActions(): string[] {
  return Object.keys(APPROVAL_ACTIONS);
}

/** 供测试与外部引用：动作 scope */
export function approvalScopeOfAction(action: string): string | undefined {
  return APPROVAL_ACTIONS[action]?.scope;
}
