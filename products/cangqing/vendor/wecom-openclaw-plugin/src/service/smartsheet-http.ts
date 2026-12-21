import { ServiceError } from "./errors.js";
import type {
  SmartSheetClient,
  SmartSheetDeleteInput,
  SmartSheetDeleteResult,
  SmartSheetField,
  SmartSheetOperation,
  SmartSheetQueryInput,
  SmartSheetQueryResult,
  SmartSheetRecord,
  SmartSheetSheet,
  SmartSheetUpsertInput,
  SmartSheetUpsertResult,
} from "./smartsheet.js";

/**
 * 基于 2026-10-30 真实账号核验结果的 HTTP 实现。
 * 端点、参数、字段类型与值结构均来自实测，未核验的能力不做猜测：
 * - 文本字段字符串包装为官方 cell 数组（实测）。
 * - 非文本字段默认开启便捷转换（数值/勾选/日期/人员/单选等，按官方 CLI 值格式），
 *   传官方原始数组始终直通；可用 WECOM_SMARTSHEET_COERCE=false 关闭回到严格模式。
 * - filter / sort 原样透传给官方接口，服务端是否生效以官方为准。
 */

const DEFAULT_BASE_URL = "https://qyapi.weixin.qq.com";
const TOKEN_EARLY_REFRESH_MS = 60_000;
const SHEET_CACHE_TTL_MS = 60_000;
const FIELD_CACHE_TTL_MS = 300_000;
const MAX_LIMIT = 1000;
const KEY_TYPE_FIELD_TITLE = "CELL_VALUE_KEY_TYPE_FIELD_TITLE";
const TOKEN_INVALID_CODES = new Set([40014, 42001]);

/** 便捷转换覆盖的字段类型（值格式来自官方 CLI 参考 smart-sheet-record-values.md） */
const NUMBER_LIKE_TYPES = new Set([
  "FIELD_TYPE_NUMBER",
  "FIELD_TYPE_CURRENCY",
  "FIELD_TYPE_PROGRESS",
  "FIELD_TYPE_PERCENTAGE",
]);
const STRING_PASSTHROUGH_TYPES = new Set([
  "FIELD_TYPE_PHONE_NUMBER",
  "FIELD_TYPE_EMAIL",
  "FIELD_TYPE_BARCODE",
  "FIELD_TYPE_URL",
]);
const OPTION_TYPES = new Set(["FIELD_TYPE_SINGLE_SELECT", "FIELD_TYPE_SELECT"]);
const DATE_TIME_PATTERN = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/;

type SheetInfo = { sheet_id: string; title: string; type?: string };
type FieldInfo = { field_id: string; field_title: string; field_type: string };
type ApiRecord = { record_id: string; values?: Record<string, unknown> };
type ApiResponse = { errcode: number; errmsg?: string; [key: string]: unknown };

export type HttpSmartSheetClientOptions = {
  corpId: string;
  appSecret: string;
  baseUrl?: string;
  fetchImpl?: typeof fetch;
  now?: () => number;
  /** 非文本字段便捷转换，默认开启；关闭后非文本字段只接受官方原始 cell 数组 */
  coerce?: boolean;
};

export function createHttpSmartSheetClient(options: HttpSmartSheetClientOptions): SmartSheetClient {
  return new HttpSmartSheetClient(options);
}

class HttpSmartSheetClient implements SmartSheetClient {
  private readonly baseUrl: string;
  private readonly fetchImpl: typeof fetch;
  private readonly now: () => number;
  private readonly corpId: string;
  private readonly appSecret: string;
  private readonly coerce: boolean;
  private token: { value: string; expiresAt: number } | null = null;
  private tokenInflight: Promise<string> | null = null;
  private readonly sheetCache = new Map<string, { at: number; sheets: SheetInfo[] }>();
  private readonly fieldCache = new Map<string, { at: number; fields: FieldInfo[] }>();

  constructor(options: HttpSmartSheetClientOptions) {
    this.baseUrl = options.baseUrl ?? DEFAULT_BASE_URL;
    this.fetchImpl = options.fetchImpl ?? fetch;
    this.now = options.now ?? Date.now;
    this.corpId = options.corpId;
    this.appSecret = options.appSecret;
    this.coerce = options.coerce ?? true;
  }

  async queryRecords(input: SmartSheetQueryInput): Promise<SmartSheetQueryResult> {
    const sheet = await this.resolveSheet(input.docId, input.sheetTitle);
    const limit = clampLimit(input.limit);
    const offset = parseCursor(input.cursor);
    const json = await this.call("/cgi-bin/wedoc/smartsheet/get_records", {
      docid: input.docId,
      sheet_id: sheet.sheet_id,
      offset,
      limit,
      ...(input.filter ? { filter: input.filter } : {}),
      ...(input.sort ? { sort: input.sort } : {}),
    });

    const records = readRecords(json).map((record) => ({
      record_id: record.record_id,
      values: projectValues(flattenValues(record.values), input.fieldTitles),
    }));
    const hasMore = json.has_more === true;
    const next = typeof json.next === "number" ? String(json.next) : String(offset + records.length);
    return { records, nextCursor: hasMore ? next : null };
  }

  async getRecord(input: {
    docId: string;
    sheetTitle: string;
    recordId: string;
  }): Promise<SmartSheetRecord | null> {
    const sheet = await this.resolveSheet(input.docId, input.sheetTitle);
    const json = await this.call("/cgi-bin/wedoc/smartsheet/get_records", {
      docid: input.docId,
      sheet_id: sheet.sheet_id,
      record_ids: [input.recordId],
      limit: 1,
    });
    const record = readRecords(json)[0];
    if (!record) return null;
    return { record_id: record.record_id, values: flattenValues(record.values) };
  }

  async upsertRecord(input: SmartSheetUpsertInput): Promise<SmartSheetUpsertResult> {
    const sheet = await this.resolveSheet(input.docId, input.sheetTitle);
    const fields = await this.getFields(input.docId, sheet.sheet_id);
    const values = toApiValues(input.values, fields, this.coerce);
    const record: Record<string, unknown> = { values };
    if (input.recordId) record.record_id = input.recordId;

    const path = input.recordId
      ? "/cgi-bin/wedoc/smartsheet/update_records"
      : "/cgi-bin/wedoc/smartsheet/add_records";
    const json = await this.call(path, {
      docid: input.docId,
      sheet_id: sheet.sheet_id,
      key_type: KEY_TYPE_FIELD_TITLE,
      records: [record],
    });

    const recordId = readRecords(json)[0]?.record_id ?? input.recordId;
    if (!recordId) {
      throw new ServiceError("WECOM_API_ERROR", "企微接口未返回 record_id，写入结果无法确认");
    }
    return { recordId, created: !input.recordId };
  }

  async deleteRecords(input: SmartSheetDeleteInput): Promise<SmartSheetDeleteResult> {
    const recordIds = input.recordIds.map((id) => id.trim()).filter(Boolean);
    if (recordIds.length === 0) return { deleted: 0 };
    const sheet = await this.resolveSheet(input.docId, input.sheetTitle);
    await this.call("/cgi-bin/wedoc/smartsheet/delete_records", {
      docid: input.docId,
      sheet_id: sheet.sheet_id,
      record_ids: recordIds,
    });
    return { deleted: recordIds.length };
  }

  async listSheets(docId: string): Promise<SmartSheetSheet[]> {
    const sheets = await this.loadSheets(docId);
    return sheets.filter((sheet) => sheet.type !== "smartsheet_dashboard");
  }

  async listFields(docId: string, sheetTitle: string): Promise<SmartSheetField[]> {
    const sheet = await this.resolveSheet(docId, sheetTitle);
    return this.getFields(docId, sheet.sheet_id);
  }

  async invoke(operation: SmartSheetOperation): Promise<Record<string, unknown>> {
    throw new ServiceError(
      "SMARTSHEET_UNAVAILABLE",
      `智能表格操作 ${operation} 仅支持 robot-plane（机器人文档工具）`,
      { next_action: "配置 WECOM_DOC_ROBOT_APIKEY，并使用文档链接或 robot-plane docid" },
    );
  }

  private async loadSheets(docId: string): Promise<SheetInfo[]> {
    const cached = this.sheetCache.get(docId);
    if (cached && this.now() - cached.at < SHEET_CACHE_TTL_MS) {
      return cached.sheets;
    }
    const json = await this.call("/cgi-bin/wedoc/smartsheet/get_sheet", { docid: docId });
    const sheets = Array.isArray(json.sheet_list) ? (json.sheet_list as SheetInfo[]) : [];
    this.sheetCache.set(docId, { at: this.now(), sheets });
    return sheets;
  }

  private async resolveSheet(docId: string, sheetTitle: string): Promise<SheetInfo> {
    return pickSheet(await this.loadSheets(docId), sheetTitle);
  }

  private async getFields(docId: string, sheetId: string): Promise<FieldInfo[]> {
    const key = `${docId}:${sheetId}`;
    const cached = this.fieldCache.get(key);
    if (cached && this.now() - cached.at < FIELD_CACHE_TTL_MS) return cached.fields;
    const json = await this.call("/cgi-bin/wedoc/smartsheet/get_fields", {
      docid: docId,
      sheet_id: sheetId,
    });
    const fields = Array.isArray(json.fields) ? (json.fields as FieldInfo[]) : [];
    this.fieldCache.set(key, { at: this.now(), fields });
    return fields;
  }

  private async call(path: string, body: Record<string, unknown>, retried = false): Promise<ApiResponse> {
    const token = await this.getToken();
    const url = `${this.baseUrl}${path}?access_token=${encodeURIComponent(token)}`;
    let response: Response;
    try {
      response = await this.fetchImpl(url, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
      });
    } catch (err) {
      throw new ServiceError(
        "WECOM_API_ERROR",
        `请求企微接口失败：${err instanceof Error ? err.message : String(err)}`,
      );
    }
    if (!response.ok) {
      throw new ServiceError("WECOM_API_ERROR", `企微接口返回 HTTP ${response.status}`);
    }

    let json: ApiResponse;
    try {
      json = (await response.json()) as ApiResponse;
    } catch {
      throw new ServiceError("WECOM_API_ERROR", "企微接口返回非 JSON 响应");
    }
    if (json.errcode === 0) return json;

    if (TOKEN_INVALID_CODES.has(json.errcode) && !retried) {
      this.token = null;
      return this.call(path, body, true);
    }
    throw mapApiError(json.errcode, json.errmsg);
  }

  private async getToken(): Promise<string> {
    const cached = this.token;
    if (cached && cached.expiresAt > this.now()) return cached.value;
    if (!this.tokenInflight) {
      this.tokenInflight = this.fetchToken().finally(() => {
        this.tokenInflight = null;
      });
    }
    return this.tokenInflight;
  }

  private async fetchToken(): Promise<string> {
    const url = `${this.baseUrl}/cgi-bin/gettoken?corpid=${encodeURIComponent(
      this.corpId,
    )}&corpsecret=${encodeURIComponent(this.appSecret)}`;
    let response: Response;
    try {
      response = await this.fetchImpl(url, { method: "GET" });
    } catch (err) {
      throw new ServiceError(
        "WECOM_API_ERROR",
        `获取企微 access_token 失败：${err instanceof Error ? err.message : String(err)}`,
      );
    }
    if (!response.ok) {
      throw new ServiceError("WECOM_API_ERROR", `获取企微 access_token 返回 HTTP ${response.status}`);
    }
    const json = (await response.json()) as ApiResponse & { access_token?: string; expires_in?: number };
    if (json.errcode !== 0 || !json.access_token) {
      throw new ServiceError(
        "WECOM_API_ERROR",
        `获取企微 access_token 失败：${json.errcode} ${json.errmsg ?? ""}`.trim(),
      );
    }
    const expiresIn = typeof json.expires_in === "number" ? json.expires_in : 7200;
    this.token = {
      value: json.access_token,
      expiresAt: this.now() + Math.max(60, expiresIn) * 1000 - TOKEN_EARLY_REFRESH_MS,
    };
    return json.access_token;
  }
}

function pickSheet(sheets: SheetInfo[], sheetTitle: string): SheetInfo {
  const sheet = sheets.find((item) => item.title === sheetTitle && item.type !== "smartsheet_dashboard");
  if (!sheet) {
    throw new ServiceError("INVALID_REQUEST", `子表不存在：${sheetTitle}`);
  }
  return sheet;
}

function clampLimit(value: number): number {
  const parsed = Math.trunc(value);
  if (!Number.isFinite(parsed) || parsed < 1) {
    throw new ServiceError("INVALID_REQUEST", "limit 必须为正整数");
  }
  return Math.min(parsed, MAX_LIMIT);
}

function parseCursor(cursor?: string): number {
  if (cursor === undefined || cursor === "") return 0;
  const parsed = Number(cursor);
  if (!Number.isInteger(parsed) || parsed < 0) {
    throw new ServiceError("INVALID_REQUEST", "cursor 必须是官方接口返回的 next 偏移量");
  }
  return parsed;
}

function readRecords(json: ApiResponse): ApiRecord[] {
  return Array.isArray(json.records) ? (json.records as ApiRecord[]) : [];
}

/** 只合并已核验的文本 cell 结构；其他类型原样返回，避免猜测 */
function flattenValues(values: Record<string, unknown> | undefined): Record<string, unknown> {
  if (!values) return {};
  const result: Record<string, unknown> = {};
  for (const [title, value] of Object.entries(values)) {
    result[title] = flattenValue(value);
  }
  return result;
}

function flattenValue(value: unknown): unknown {
  if (!Array.isArray(value)) return value;
  if (value.length === 0) return "";
  const isTextCells = value.every(
    (item) =>
      item !== null &&
      typeof item === "object" &&
      typeof (item as { text?: unknown }).text === "string" &&
      ((item as { type?: unknown }).type === "text" || (item as { type?: unknown }).type === undefined),
  );
  if (!isTextCells) return value;
  return value.map((item) => (item as { text: string }).text).join("");
}

function projectValues(
  values: Record<string, unknown>,
  fieldTitles?: string[],
): Record<string, unknown> {
  if (!fieldTitles || fieldTitles.length === 0) return values;
  const result: Record<string, unknown> = {};
  for (const title of fieldTitles) {
    if (title in values) result[title] = values[title];
  }
  return result;
}

/**
 * 写入值归一：
 * - 数组一律视为官方原始 cell 结构，直通不校验。
 * - 文本字段字符串包装为 [{type:"text",text}]（实测）。
 * - coerce 开启时，数值/勾选/日期/人员/单选/字符串直传类字段按官方 CLI 值格式尽力转换；
 *   未覆盖的类型仍要求原始数组。人员/单选的真实写入结构待真实账号联调核验。
 */
function toApiValues(
  values: Record<string, unknown>,
  fields: FieldInfo[],
  coerce: boolean,
): Record<string, unknown> {
  const byTitle = new Map(fields.map((field) => [field.field_title, field]));
  const result: Record<string, unknown> = {};
  for (const [title, value] of Object.entries(values)) {
    const field = byTitle.get(title);
    if (!field) {
      throw new ServiceError("INVALID_REQUEST", `字段不存在：${title}`);
    }
    if (Array.isArray(value)) {
      result[title] = value;
      continue;
    }
    if (typeof value === "string" && field.field_type === "FIELD_TYPE_TEXT") {
      result[title] = [{ type: "text", text: value }];
      continue;
    }
    if (coerce) {
      const coerced = coerceValue(title, field.field_type, value);
      if (coerced.ok) {
        result[title] = coerced.value;
        continue;
      }
      throw new ServiceError("INVALID_REQUEST", coerced.error!);
    }
    throw new ServiceError(
      "INVALID_REQUEST",
      `字段「${title}」类型为 ${field.field_type}，请传官方原始 cell 数组（或开启 WECOM_SMARTSHEET_COERCE）`,
    );
  }
  return result;
}

type CoerceResult = { ok: true; value: unknown } | { ok: false; error?: string };

function coerceSuccess(value: unknown): CoerceResult {
  return { ok: true, value };
}

function coerceFail(error: string): CoerceResult {
  return { ok: false, error };
}

/** 便捷转换：仅处理已知的简单标量场景，未覆盖返回失败由上层统一报错 */
function coerceValue(title: string, fieldType: string, value: unknown): CoerceResult {
  if (NUMBER_LIKE_TYPES.has(fieldType)) {
    if (typeof value === "number" && Number.isFinite(value)) return coerceSuccess(value);
    if (typeof value === "string" && value.trim() !== "" && Number.isFinite(Number(value))) {
      return coerceSuccess(Number(value));
    }
    return coerceFail(`字段「${title}」为 ${fieldType}，请传数字`);
  }
  if (fieldType === "FIELD_TYPE_CHECKBOX") {
    if (typeof value === "boolean") return coerceSuccess(value);
    return coerceFail(`字段「${title}」为勾选字段，请传布尔值`);
  }
  if (fieldType === "FIELD_TYPE_DATE_TIME") {
    if (typeof value === "string" && DATE_TIME_PATTERN.test(value.trim())) {
      return coerceSuccess(value.trim());
    }
    return coerceFail(`字段「${title}」为日期字段，请传 "YYYY-MM-DD HH:mm:ss" 格式字符串`);
  }
  if (fieldType === "FIELD_TYPE_USER") {
    // 官方写入优先支持 userName；userId 写入由调用方传原始数组
    if (typeof value === "string" && value.trim()) return coerceSuccess([{ userName: value.trim() }]);
    return coerceFail(`字段「${title}」为人员字段，请传姓名字符串或官方原始数组`);
  }
  if (OPTION_TYPES.has(fieldType)) {
    // 选项 id 必须来自服务端；这里只做按文本的尽力写入，真实结构待联调核验
    if (typeof value === "string" && value.trim()) return coerceSuccess([{ text: value.trim() }]);
    return coerceFail(`字段「${title}」为单选字段，请传选项文本或官方原始数组`);
  }
  if (STRING_PASSTHROUGH_TYPES.has(fieldType)) {
    if (typeof value === "string" && value.trim()) {
      if (fieldType === "FIELD_TYPE_URL") {
        return coerceSuccess([{ text: value.trim(), link: value.trim() }]);
      }
      return coerceSuccess(value.trim());
    }
    return coerceFail(`字段「${title}」为 ${fieldType}，请传字符串`);
  }
  return coerceFail(`字段「${title}」类型为 ${fieldType}，请传官方原始 cell 数组`);
}

function mapApiError(errcode: number, errmsg?: string): ServiceError {
  const message = errmsg?.trim() || `企微接口错误 ${errcode}`;
  if (errcode === 301085) {
    return new ServiceError("INVALID_REQUEST", `docid 无效或应用无权访问：${message}`);
  }
  if (errcode === 2022001) {
    return new ServiceError("INVALID_REQUEST", `子表不存在：${message}`);
  }
  return new ServiceError("WECOM_API_ERROR", `企微接口错误 ${errcode}：${message}`);
}
