import type { AuthContext } from "./auth.js";
import type { CheckinAppClient } from "./checkin-app.js";
import { ServiceError } from "./errors.js";
import type { Store } from "./store.js";
import { requireScopeWithAudit } from "./tool-guards.js";

/**
 * 自建应用打卡能力的聚合 MCP 工具：`app-checkin`。
 *
 * 官方「打卡」对自建应用开放的服务端接口，用 `action` 选择：
 * - 规则：checkin_corp_rules / checkin_user_rules / checkin_rule_create /
 *   checkin_rule_update / checkin_rule_clear_fields / checkin_rule_delete
 * - 数据：checkin_records / checkin_daily_report / checkin_monthly_report /
 *   checkin_device_records
 * - 排班：checkin_schedule_list / checkin_schedule_set
 * - 写入：checkin_punch_correction / checkin_record_add / checkin_face_add
 *
 * 参数放在 payload 中按官方字段透传；服务端只做必填校验、scope 校验与审计。
 */

export type CheckinToolDeps = {
  store: Store;
  /** 自建应用打卡客户端；未注入时返回 CHECKIN_UNAVAILABLE */
  checkinApp?: CheckinAppClient;
};

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: { auth: AuthContext }) => Promise<unknown>;
};

type CheckinActionSpec = {
  path: string;
  scope: "checkin.read" | "checkin.write";
  required: string[];
};

const CHECKIN_ACTIONS: Record<string, CheckinActionSpec> = {
  checkin_corp_rules: {
    path: "/cgi-bin/checkin/getcorpcheckinoption",
    scope: "checkin.read",
    required: [],
  },
  checkin_user_rules: {
    path: "/cgi-bin/checkin/getcheckinoption",
    scope: "checkin.read",
    required: ["datetime", "useridlist"],
  },
  checkin_records: {
    path: "/cgi-bin/checkin/getcheckindata",
    scope: "checkin.read",
    required: ["opencheckindatatype", "starttime", "endtime", "useridlist"],
  },
  checkin_daily_report: {
    path: "/cgi-bin/checkin/getcheckin_daydata",
    scope: "checkin.read",
    required: ["starttime", "endtime", "useridlist"],
  },
  checkin_monthly_report: {
    path: "/cgi-bin/checkin/getcheckin_monthdata",
    scope: "checkin.read",
    required: ["starttime", "endtime", "useridlist"],
  },
  checkin_schedule_list: {
    path: "/cgi-bin/checkin/getcheckinschedulist",
    scope: "checkin.read",
    required: ["starttime", "endtime", "useridlist"],
  },
  checkin_device_records: {
    path: "/cgi-bin/hardware/get_hardware_checkin_data",
    scope: "checkin.read",
    required: ["starttime", "endtime", "useridlist"],
  },
  checkin_schedule_set: {
    path: "/cgi-bin/checkin/setcheckinschedulist",
    scope: "checkin.write",
    required: ["groupid", "items", "yearmonth"],
  },
  checkin_punch_correction: {
    path: "/cgi-bin/checkin/punch_correction",
    scope: "checkin.write",
    required: ["userid", "schedule_date_time", "checkin_time"],
  },
  checkin_record_add: {
    path: "/cgi-bin/checkin/add_checkin_record",
    scope: "checkin.write",
    required: ["records"],
  },
  checkin_face_add: {
    path: "/cgi-bin/checkin/addcheckinuserface",
    scope: "checkin.write",
    required: ["userid", "userface"],
  },
  checkin_rule_create: {
    path: "/cgi-bin/checkin/add_checkin_option",
    scope: "checkin.write",
    required: ["group"],
  },
  checkin_rule_update: {
    path: "/cgi-bin/checkin/update_checkin_option",
    scope: "checkin.write",
    required: ["group"],
  },
  checkin_rule_clear_fields: {
    path: "/cgi-bin/checkin/clear_checkin_option_array_field",
    scope: "checkin.write",
    required: ["groupid", "clear_field"],
  },
  checkin_rule_delete: {
    path: "/cgi-bin/checkin/del_checkin_option",
    scope: "checkin.write",
    required: ["groupid"],
  },
};

const ACTION_HINTS: Record<string, string> = {
  checkin_corp_rules:
    "无参数；返回 group[]，含规则类型（1 固定/2 排班/3 自由）、打卡时间、地点/WiFi、人员范围、加班与补卡配置等",
  checkin_user_rules:
    "datetime（当天 0 点 Unix 秒）、useridlist（≤100）；返回 info[{userid,group}]，按天获取，不同日期规则可能不同",
  checkin_records:
    "opencheckindatatype（1 上下班 / 2 外出 / 3 全部）、starttime、endtime（跨度 ≤30 天）、useridlist（≤100）；返回 checkindata[]，含打卡类型、异常类型、时间、地点、WiFi、附件 media_id",
  checkin_daily_report:
    "starttime、endtime（当天 0 点 Unix 秒）、useridlist（1~100）；返回 datas[] 日报：出勤、异常、假勤、加班统计",
  checkin_monthly_report:
    "starttime、endtime（当天 0 点 Unix 秒）、useridlist（1~100）；返回 datas[] 月报汇总",
  checkin_schedule_list:
    "starttime、endtime（跨度 ≤1 个月）、useridlist（≤100）；仅对“按班次上下班”规则有效，返回 schedule_list[]",
  checkin_device_records:
    "filter_type?（1 按打卡时间 / 2 按设备上传时间，默认 1）、starttime、endtime（跨度 ≤1 个月）、useridlist（≤100）；返回考勤设备原始打卡记录，不含手机打卡",
  checkin_schedule_set:
    "groupid、yearmonth（YYYYMM）、items[{userid,day(1~31),schedule_id(0 表示休息)}]；仅支持“按班次上下班”规则",
  checkin_punch_correction:
    "userid、schedule_date_time（应打卡日期 0 点 Unix 秒）、schedule_checkin_time?（距 0 点秒数，如 9 点为 32400）、checkin_time（实际打卡 Unix 秒）、remark?（≤512 字节）",
  checkin_record_add:
    "records（≤200）[{userid,checkin_time,location_title,location_detail,device_type(1 门禁/2 考勤机/3 其他),device_detail,notes?,wifiname?,wifimac?,mediaids?(≤1),lat?,lng?}]",
  checkin_face_add:
    "userid、userface（人脸图片 base64，≤1MB）；会覆盖已有人脸；权限仅自建应用，频率 10 次/分钟",
  checkin_rule_create:
    "group{grouptype(1 固定/2 排班/3 自由),groupname,...按官方规则字段}、effective_now?；groupid 无需传入",
  checkin_rule_update:
    "group{groupid(必填),grouptype,groupname,...}、effective_now?；数组字段传入即覆盖，非数组字段传入即覆盖，未传不更新；仅创建应用可改",
  checkin_rule_clear_fields:
    "groupid、clear_field[1 清空特殊工作日/2 清空特殊休息日/3 清空 WiFi/4 清空地点]、effective_now?；WiFi 与地点不可同时为空",
  checkin_rule_delete: "groupid、effective_now?；仅创建应用可删除",
};

const MAX_USERIDS = 100;
const MAX_RECORD_SPAN_SECONDS = 30 * 24 * 60 * 60;
const MAX_SCHEDULE_SPAN_SECONDS = 31 * 24 * 60 * 60;
const MAX_ADD_RECORDS = 200;
const MAX_FACE_BYTES = 1024 * 1024;
const WIFIMAC_PATTERN = /^[A-Fa-f0-9]{2}(:[A-Fa-f0-9]{2}){5}$/;

export function createCheckinCategoryTools(deps: CheckinToolDeps): ToolDefinition[] {
  return [
    {
      name: "app-checkin",
      description: buildDescription(),
      inputSchema: {
        type: "object",
        additionalProperties: false,
        properties: {
          action: {
            type: "string",
            enum: Object.keys(CHECKIN_ACTIONS),
            description: "要执行的打卡接口动作",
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
        const spec = CHECKIN_ACTIONS[action];
        if (!spec) {
          throw new ServiceError(
            "INVALID_REQUEST",
            `不支持的 action：${action || "(空)"}；可选：${Object.keys(CHECKIN_ACTIONS).join(" / ")}`,
          );
        }

        const payload = { ...asRecord(args.payload) };
        validateRequired(action, payload);
        requireScopeWithAudit(deps.store, ctx.auth, spec.scope, auditAction(action), "checkin:app");

        if (!deps.checkinApp) {
          throw new ServiceError(
            "CHECKIN_UNAVAILABLE",
            "自建应用打卡客户端未配置（需要 WECOM_CORP_ID + WECOM_APP_SECRET）",
          );
        }

        const started = Date.now();
        try {
          const result = await deps.checkinApp.call(spec.path, payload);
          deps.store.recordAudit({
            requestId: ctx.auth.requestId,
            caller: ctx.auth.callerId,
            action: auditAction(action),
            resource: "checkin:app",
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
            resource: "checkin:app",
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
  const lines = Object.entries(CHECKIN_ACTIONS).map(([action, spec]) => {
    const hint = ACTION_HINTS[action] ?? "";
    return `- ${action} [${spec.scope}]${hint ? `：${hint}` : ""}`;
  });
  return (
    "企业微信自建应用「打卡」接口：查询打卡规则、员工规则、打卡记录、日报/月报、排班与设备原始记录；" +
    "并支持创建/修改/删除规则、排班、补卡、添加打卡记录、录入人脸。" +
    "用 action 选择接口，参数放 payload。调用前需在企业微信管理端「应用管理-打卡-API」把本应用加入「打卡-可调用接口的应用」，" +
    "只能读写应用可见范围内成员的数据；规则仅创建应用可修改/删除；人脸录入频率 10 次/分钟，其余接口多为 60~600 次/分钟。" +
    "人脸录入会覆盖原有人脸，补卡/添加打卡记录会清除原审批打卡信息，请谨慎调用。\n\n" +
    `可选 action：\n${lines.join("\n")}`
  );
}

function validateRequired(action: string, payload: Record<string, unknown>): void {
  const spec = CHECKIN_ACTIONS[action]!;
  for (const key of spec.required) {
    const value = payload[key];
    if (value === undefined || value === null || value === "") {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 缺少必填参数：${key}`);
    }
  }

  switch (action) {
    case "checkin_corp_rules":
      return;
    case "checkin_user_rules":
      requireTimestamp(action, payload, "datetime");
      validateUseridList(action, payload);
      return;
    case "checkin_records":
      validateCheckinType(payload);
      validateTimeRange(action, payload, MAX_RECORD_SPAN_SECONDS);
      validateUseridList(action, payload);
      return;
    case "checkin_daily_report":
    case "checkin_monthly_report":
      validateTimeRange(action, payload, Number.POSITIVE_INFINITY, true);
      validateUseridList(action, payload);
      return;
    case "checkin_schedule_list":
      validateTimeRange(action, payload, MAX_SCHEDULE_SPAN_SECONDS);
      validateUseridList(action, payload);
      return;
    case "checkin_device_records":
      validateFilterType(payload);
      validateTimeRange(action, payload, MAX_SCHEDULE_SPAN_SECONDS);
      validateUseridList(action, payload);
      return;
    case "checkin_schedule_set":
      validateScheduleSet(payload);
      return;
    case "checkin_punch_correction":
      validatePunchCorrection(payload);
      return;
    case "checkin_record_add":
      validateRecordAdd(payload);
      return;
    case "checkin_face_add":
      validateFaceAdd(payload);
      return;
    case "checkin_rule_create":
      validateRuleGroup(payload, false);
      validateEffectiveNow(payload);
      return;
    case "checkin_rule_update":
      validateRuleGroup(payload, true);
      validateEffectiveNow(payload);
      return;
    case "checkin_rule_clear_fields":
      validateClearFields(payload);
      validateEffectiveNow(payload);
      return;
    case "checkin_rule_delete":
      requirePositiveInt(action, payload, "groupid");
      validateEffectiveNow(payload);
      return;
    default:
      return;
  }
}

function validateCheckinType(payload: Record<string, unknown>): void {
  const type = Number(payload.opencheckindatatype);
  if (![1, 2, 3].includes(type)) {
    throw new ServiceError(
      "INVALID_REQUEST",
      "checkin_records 的 opencheckindatatype 只支持 1（上下班）/ 2（外出）/ 3（全部）",
    );
  }
  payload.opencheckindatatype = type;
}

function validateFilterType(payload: Record<string, unknown>): void {
  if (payload.filter_type === undefined || payload.filter_type === null) {
    payload.filter_type = 1;
    return;
  }
  const type = Number(payload.filter_type);
  if (![1, 2].includes(type)) {
    throw new ServiceError(
      "INVALID_REQUEST",
      "checkin_device_records 的 filter_type 只支持 1（按打卡时间）/ 2（按设备上传时间）",
    );
  }
  payload.filter_type = type;
}

function validateTimeRange(
  action: string,
  payload: Record<string, unknown>,
  maxSpanSeconds: number,
  allowEqual = false,
): void {
  const start = requireTimestamp(action, payload, "starttime");
  const end = requireTimestamp(action, payload, "endtime");
  if (allowEqual ? end < start : end <= start) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `action=${action} 的 endtime 必须${allowEqual ? "不早于" : "大于"} starttime`,
    );
  }
  if (Number.isFinite(maxSpanSeconds) && end - start > maxSpanSeconds) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `action=${action} 的查询时间跨度不能超过 ${Math.round(maxSpanSeconds / 86_400)} 天`,
    );
  }
}

function validateUseridList(action: string, payload: Record<string, unknown>): void {
  const list = payload.useridlist;
  if (!Array.isArray(list) || list.length === 0) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 useridlist 必须是非空数组`);
  }
  if (list.length > MAX_USERIDS) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `action=${action} 的 useridlist 最多 ${MAX_USERIDS} 个，请分批获取`,
    );
  }
  for (const userid of list) {
    if (!String(userid ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 的 useridlist 不能包含空值`);
    }
  }
}

function validateScheduleSet(payload: Record<string, unknown>): void {
  requirePositiveInt("checkin_schedule_set", payload, "groupid");
  const yearmonth = Number(payload.yearmonth);
  const month = yearmonth % 100;
  if (!Number.isInteger(yearmonth) || yearmonth < 190001 || month < 1 || month > 12) {
    throw new ServiceError(
      "INVALID_REQUEST",
      "checkin_schedule_set 的 yearmonth 必须是 YYYYMM 格式（如 202601）",
    );
  }
  payload.yearmonth = yearmonth;

  const items = payload.items;
  if (!Array.isArray(items) || items.length === 0) {
    throw new ServiceError("INVALID_REQUEST", "checkin_schedule_set 的 items 必须是非空数组");
  }
  for (const item of items) {
    const record = asRecord(item);
    if (!String(record.userid ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", "checkin_schedule_set 的 items[].userid 不能为空");
    }
    const day = Number(record.day);
    if (!Number.isInteger(day) || day < 1 || day > 31) {
      throw new ServiceError("INVALID_REQUEST", "checkin_schedule_set 的 items[].day 必须在 1~31");
    }
    const scheduleId = Number(record.schedule_id);
    if (!Number.isInteger(scheduleId) || scheduleId < 0) {
      throw new ServiceError(
        "INVALID_REQUEST",
        "checkin_schedule_set 的 items[].schedule_id 必须是非负整数（0 表示休息）",
      );
    }
    record.day = day;
    record.schedule_id = scheduleId;
  }
}

function validatePunchCorrection(payload: Record<string, unknown>): void {
  requireNonEmptyString("checkin_punch_correction", payload, "userid");
  requireTimestamp("checkin_punch_correction", payload, "schedule_date_time");
  requireTimestamp("checkin_punch_correction", payload, "checkin_time");

  if (payload.schedule_checkin_time !== undefined && payload.schedule_checkin_time !== null) {
    const offset = Number(payload.schedule_checkin_time);
    if (!Number.isInteger(offset) || offset < 0 || offset > 86_399) {
      throw new ServiceError(
        "INVALID_REQUEST",
        "checkin_punch_correction 的 schedule_checkin_time 必须是 0~86399 的秒数",
      );
    }
    payload.schedule_checkin_time = offset;
  }

  if (payload.remark !== undefined && payload.remark !== null) {
    if (Buffer.byteLength(String(payload.remark), "utf8") > 512) {
      throw new ServiceError("INVALID_REQUEST", "checkin_punch_correction 的 remark 不能超过 512 字节");
    }
  }
}

function validateRecordAdd(payload: Record<string, unknown>): void {
  const records = payload.records;
  if (!Array.isArray(records) || records.length === 0) {
    throw new ServiceError("INVALID_REQUEST", "checkin_record_add 的 records 必须是非空数组");
  }
  if (records.length > MAX_ADD_RECORDS) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `checkin_record_add 的 records 一批最多 ${MAX_ADD_RECORDS} 个`,
    );
  }

  for (const item of records) {
    const record = asRecord(item);
    requireRecordString(record, "userid");
    requireRecordTimestamp(record, "checkin_time");
    requireRecordString(record, "location_title", 1024);
    requireRecordString(record, "location_detail", 1024);
    requireRecordString(record, "device_detail", 40);

    const deviceType = Number(record.device_type);
    if (![1, 2, 3].includes(deviceType)) {
      throw new ServiceError(
        "INVALID_REQUEST",
        "checkin_record_add 的 records[].device_type 只支持 1 门禁 / 2 考勤机 / 3 其他",
      );
    }
    record.device_type = deviceType;

    if (record.notes !== undefined && record.notes !== null && String(record.notes).length > 1024) {
      throw new ServiceError("INVALID_REQUEST", "checkin_record_add 的 records[].notes 不能超过 1024 字符");
    }
    if (record.wifiname !== undefined && record.wifiname !== null) {
      if (!String(record.wifiname).trim()) {
        throw new ServiceError("INVALID_REQUEST", "checkin_record_add 的 records[].wifiname 不能为空");
      }
      if (record.wifimac === undefined || record.wifimac === null) {
        throw new ServiceError(
          "INVALID_REQUEST",
          "checkin_record_add 传入 wifiname 时必须同时传 wifimac",
        );
      }
    }
    if (record.wifimac !== undefined && record.wifimac !== null) {
      if (!WIFIMAC_PATTERN.test(String(record.wifimac))) {
        throw new ServiceError(
          "INVALID_REQUEST",
          "checkin_record_add 的 records[].wifimac 必须是 aa:bb:cc:dd:ee:ff 格式",
        );
      }
    }
    if (record.mediaids !== undefined && record.mediaids !== null) {
      if (!Array.isArray(record.mediaids) || record.mediaids.length > 1) {
        throw new ServiceError(
          "INVALID_REQUEST",
          "checkin_record_add 的 records[].mediaids 最多只允许 1 个",
        );
      }
    }
    validateCoordinate(record, "lat", 90_000_000);
    validateCoordinate(record, "lng", 180_000_000);
  }
}

function validateFaceAdd(payload: Record<string, unknown>): void {
  requireNonEmptyString("checkin_face_add", payload, "userid");
  requireNonEmptyString("checkin_face_add", payload, "userface");
  const userface = String(payload.userface);
  // base64 长度按 4/3 膨胀，≤1MB 原图约对应 1.4MB 文本
  if (Math.floor((userface.length * 3) / 4) > MAX_FACE_BYTES) {
    throw new ServiceError("INVALID_REQUEST", "checkin_face_add 的 userface 图片不能超过 1MB");
  }
}

function validateRuleGroup(payload: Record<string, unknown>, requireGroupid: boolean): void {
  const group = asRecord(payload.group);
  if (Object.keys(group).length === 0) {
    throw new ServiceError("INVALID_REQUEST", "打卡规则 action 的 group 必须是非空对象");
  }

  if (requireGroupid) {
    const groupid = Number(group.groupid);
    if (!Number.isInteger(groupid) || groupid <= 0) {
      throw new ServiceError("INVALID_REQUEST", "checkin_rule_update 的 group.groupid 必须是正整数");
    }
    group.groupid = groupid;
  }

  if (!requireGroupid || group.grouptype !== undefined) {
    const groupType = Number(group.grouptype);
    if (![1, 2, 3].includes(groupType)) {
      throw new ServiceError(
        "INVALID_REQUEST",
        "打卡规则的 group.grouptype 只支持 1（固定时间上下班）/ 2（按班次上下班）/ 3（自由上下班）",
      );
    }
    group.grouptype = groupType;
  }

  if (!requireGroupid || group.groupname !== undefined) {
    if (!String(group.groupname ?? "").trim()) {
      throw new ServiceError("INVALID_REQUEST", "打卡规则创建时 group.groupname 不能为空");
    }
  }
}

function validateClearFields(payload: Record<string, unknown>): void {
  requirePositiveInt("checkin_rule_clear_fields", payload, "groupid");
  const fields = payload.clear_field;
  if (!Array.isArray(fields) || fields.length === 0) {
    throw new ServiceError(
      "INVALID_REQUEST",
      "checkin_rule_clear_fields 的 clear_field 必须是非空数组",
    );
  }
  for (const field of fields) {
    const value = Number(field);
    if (![1, 2, 3, 4].includes(value)) {
      throw new ServiceError(
        "INVALID_REQUEST",
        "checkin_rule_clear_fields 的 clear_field 只支持 1 特殊工作日 / 2 特殊休息日 / 3 WiFi / 4 地点",
      );
    }
  }
}

function validateEffectiveNow(payload: Record<string, unknown>): void {
  if (payload.effective_now === undefined || payload.effective_now === null) return;
  if (typeof payload.effective_now !== "boolean") {
    throw new ServiceError("INVALID_REQUEST", "effective_now 必须是布尔值");
  }
}

function validateCoordinate(
  record: Record<string, unknown>,
  key: "lat" | "lng",
  limit: number,
): void {
  if (record[key] === undefined || record[key] === null) return;
  const value = Number(record[key]);
  if (!Number.isInteger(value) || Math.abs(value) > limit) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `checkin_record_add 的 records[].${key} 必须在 ±${limit} 范围内`,
    );
  }
}

function requireRecordString(
  record: Record<string, unknown>,
  key: string,
  maxLength?: number,
): void {
  const value = String(record[key] ?? "");
  if (!value.trim()) {
    throw new ServiceError("INVALID_REQUEST", `checkin_record_add 的 records[].${key} 不能为空`);
  }
  if (maxLength !== undefined && value.length > maxLength) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `checkin_record_add 的 records[].${key} 不能超过 ${maxLength} 字符`,
    );
  }
}

function requireRecordTimestamp(record: Record<string, unknown>, key: string): void {
  const value = Number(record[key]);
  if (!Number.isInteger(value) || value <= 0) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `checkin_record_add 的 records[].${key} 必须是 Unix 秒时间戳`,
    );
  }
}

function requireNonEmptyString(action: string, payload: Record<string, unknown>, key: string): void {
  if (!String(payload[key] ?? "").trim()) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 ${key} 不能为空`);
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

function requirePositiveInt(action: string, payload: Record<string, unknown>, key: string): void {
  const value = Number(payload[key]);
  if (!Number.isInteger(value) || value <= 0) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 的 ${key} 必须是正整数`);
  }
  payload[key] = value;
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

function auditAction(action: string): string {
  return `CHECKIN_${action}`.toUpperCase().slice(0, 64);
}

/** 供测试与外部引用：工具动作清单 */
export function listCheckinToolActions(): string[] {
  return Object.keys(CHECKIN_ACTIONS);
}

/** 供测试与外部引用：动作 scope */
export function checkinScopeOfAction(action: string): string | undefined {
  return CHECKIN_ACTIONS[action]?.scope;
}
