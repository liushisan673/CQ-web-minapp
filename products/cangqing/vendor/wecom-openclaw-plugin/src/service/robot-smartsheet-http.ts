import { ServiceError } from "./errors.js";
import type {
  SmartSheetClient,
  SmartSheetDeleteInput,
  SmartSheetDeleteResult,
  SmartSheetField,
  SmartSheetInvokeInput,
  SmartSheetOperation,
  SmartSheetQueryInput,
  SmartSheetQueryResult,
  SmartSheetRecord,
  SmartSheetSheet,
  SmartSheetUpsertInput,
  SmartSheetUpsertResult,
} from "./smartsheet.js";

/**
 * robot-plane 智能表格客户端。
 *
 * 与 app-plane 的 wedoc/smartsheet 接口不同，robot-doc 的智能表格工具接受
 * docid 或文档 URL，因此能直接消费用户粘贴的 s3_... 链接。
 * 曲线：智能表格链接里的 s3_... 不能当 wedoc docid，但可以作为 robot-doc 的 url。
 */

const DEFAULT_BASE_URL = "https://qyapi.weixin.qq.com/mcp/v2/bot/doc";
const DEFAULT_TIMEOUT_MS = 30_000;

/** 结构化操作 → 官方 MCP 工具名 */
const OPERATION_TOOLS: Record<SmartSheetOperation, string> = {
  get: "smartsheet_get",
  sheets_add: "smartsheet_sheets_add",
  sheets_update: "smartsheet_sheets_update",
  sheets_delete: "smartsheet_sheets_delete",
  fields_add: "smartsheet_fields_add",
  fields_update: "smartsheet_fields_update",
  fields_delete: "smartsheet_fields_delete",
  records_add: "smartsheet_records_add",
  records_update: "smartsheet_records_update",
  records_delete: "smartsheet_records_delete",
  views_list: "smartsheet_views_list",
  views_add: "smartsheet_views_add",
  views_update: "smartsheet_views_update",
  views_delete: "smartsheet_views_delete",
  charts_list: "smartsheet_charts_list",
  charts_add: "smartsheet_charts_add",
  charts_update: "smartsheet_charts_update",
  charts_delete: "smartsheet_charts_delete",
  import_submit: "smartsheet_import_submit",
  import_query: "smartsheet_import_query",
  records_query_submit: "smartsheet_records_query_submit",
  records_query_query: "smartsheet_records_query_query",
  files_upload: "smartsheet_files_upload",
  images_upload: "smartsheet_images_upload",
};

/** 文件级/任务级操作不需要 docid */
const DOCLESS_OPERATIONS = new Set<SmartSheetOperation>([
  "import_submit",
  "import_query",
  "records_query_query",
]);

export type HttpRobotSmartSheetOptions = {
  apiKey: string;
  baseUrl?: string;
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
};

type JsonRpcEnvelope = {
  jsonrpc?: string;
  id?: number;
  result?: {
    content?: { type?: string; text?: string }[];
    isError?: boolean;
  };
  error?: { code?: number | string; message?: string };
};

export function createHttpRobotSmartSheetClient(
  options: HttpRobotSmartSheetOptions,
): SmartSheetClient {
  const apiKey = options.apiKey?.trim();
  if (!apiKey) {
    throw new Error("robot-plane 智能表格需要 WECOM_DOC_ROBOT_APIKEY");
  }
  return new HttpRobotSmartSheetClient({ ...options, apiKey });
}

class HttpRobotSmartSheetClient implements SmartSheetClient {
  private readonly apiKey: string;
  private readonly baseUrl: string;
  private readonly fetchImpl: typeof fetch;
  private readonly timeoutMs: number;
  private rpcId = 0;

  constructor(options: HttpRobotSmartSheetOptions & { apiKey: string }) {
    this.apiKey = options.apiKey;
    this.baseUrl = (options.baseUrl ?? DEFAULT_BASE_URL).replace(/\/+$/, "");
    this.fetchImpl = options.fetchImpl ?? fetch;
    this.timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  }

  async queryRecords(input: SmartSheetQueryInput): Promise<SmartSheetQueryResult> {
    const payload = await this.call("smartsheet_records_list", {
      docid: targetOf(input),
      sheet_title: input.sheetTitle,
      type: "records",
      limit: input.limit,
      ...(input.cursor ? { cursor: input.cursor } : {}),
      ...(input.filter ? { filter_spec: input.filter } : {}),
      ...(Array.isArray(input.sort) ? { sort: input.sort } : {}),
    });
    const records = extractRecords(payload);
    const next = firstString(payload, ["next_cursor", "nextCursor", "next", "cursor"]);
    return { records, nextCursor: next || null };
  }

  async getRecord(input: {
    docId: string;
    sheetTitle: string;
    recordId: string;
    docUrl?: string;
  }): Promise<SmartSheetRecord | null> {
    const result = await this.queryRecords({
      docId: input.docId,
      sheetTitle: input.sheetTitle,
      limit: 1000,
      ...(input.docUrl ? { docUrl: input.docUrl } : {}),
    });
    return result.records.find((record) => record.record_id === input.recordId) ?? null;
  }

  async upsertRecord(input: SmartSheetUpsertInput): Promise<SmartSheetUpsertResult> {
    const created = !input.recordId;
    const payload = await this.call(
      created ? "smartsheet_records_add" : "smartsheet_records_update",
      {
        docid: targetOf(input),
        sheet_title: input.sheetTitle,
        type: created ? "add" : "update",
        records: [
          {
            ...(input.recordId ? { record_id: input.recordId } : {}),
            values: input.values,
          },
        ],
      },
    );
    const records = extractRecords(payload);
    const recordId =
      records[0]?.record_id ??
      firstString(payload, ["record_id", "recordId"]) ??
      input.recordId ??
      "";
    if (!recordId) {
      throw new ServiceError("WECOM_API_ERROR", "robot-doc 智能表格写入未返回 record_id");
    }
    return { recordId, created };
  }

  async deleteRecords(input: SmartSheetDeleteInput): Promise<SmartSheetDeleteResult> {
    if (input.recordIds.length === 0) return { deleted: 0 };
    const payload = await this.call("smartsheet_records_delete", {
      docid: targetOf(input),
      sheet_title: input.sheetTitle,
      records: input.recordIds.map((recordId) => ({ record_id: recordId })),
    });
    const deleted = Number(payload.deleted ?? payload.deleted_count ?? input.recordIds.length);
    return { deleted: Number.isFinite(deleted) ? deleted : input.recordIds.length };
  }

  async listSheets(docId: string, docUrl?: string): Promise<SmartSheetSheet[]> {
    const payload = await this.call("smartsheet_sheets_list", {
      docid: docUrl ?? docId,
    });
    return extractArray(payload, ["sheets", "sub_sheets", "sheet_list"]).map((item) => ({
      sheet_id: firstString(item, ["sheet_id", "sheetId", "id"]) ?? "",
      title: firstString(item, ["title", "name", "sheet_title"]) ?? "",
      ...(firstString(item, ["type", "sheet_type"])
        ? { type: firstString(item, ["type", "sheet_type"]) }
        : {}),
    }));
  }

  async listFields(
    docId: string,
    sheetTitle: string,
    docUrl?: string,
  ): Promise<SmartSheetField[]> {
    const payload = await this.call("smartsheet_fields_list", {
      docid: docUrl ?? docId,
      sheet_title: sheetTitle,
      type: "fields",
    });
    return extractArray(payload, ["fields", "field_list"]).map((item) => ({
      field_id: firstString(item, ["field_id", "fieldId", "id"]) ?? "",
      field_title: firstString(item, ["field_title", "title", "name"]) ?? "",
      field_type: firstString(item, ["field_type", "type"]) ?? "",
    }));
  }

  async invoke(
    operation: SmartSheetOperation,
    input: SmartSheetInvokeInput,
  ): Promise<Record<string, unknown>> {
    const tool = OPERATION_TOOLS[operation];
    if (!tool) {
      throw new ServiceError("INVALID_REQUEST", `不支持的智能表格操作：${String(operation)}`);
    }
    const docid = (input.docUrl ?? input.docId ?? "").trim();
    if (!docid && !DOCLESS_OPERATIONS.has(operation)) {
      throw new ServiceError("INVALID_REQUEST", "doc_id 或 doc_url 必填");
    }
    // docid 由服务端解析后统一注入，避免调用方用参数覆盖目标文档
    return this.call(tool, stripUndefined({ ...(input.args ?? {}), ...(docid ? { docid } : {}) }));
  }

  private async call(name: string, args: Record<string, unknown>): Promise<Record<string, unknown>> {
    this.rpcId += 1;
    const url = `${this.baseUrl}?apikey=${encodeURIComponent(this.apiKey)}`;
    let response: Response;
    try {
      response = await this.fetchImpl(url, {
        method: "POST",
        headers: {
          "content-type": "application/json",
          accept: "application/json, text/event-stream",
        },
        body: JSON.stringify({
          jsonrpc: "2.0",
          id: this.rpcId,
          method: "tools/call",
          params: { name, arguments: args },
        }),
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      throw new ServiceError("WECOM_API_ERROR", `请求 robot-doc 失败：${message}`);
    }
    if (response.status === 401 || response.status === 403) {
      throw new ServiceError("FORBIDDEN_RESOURCE", "robot-doc apikey 无效或无智能表格权限");
    }
    if (!response.ok) {
      throw new ServiceError("WECOM_API_ERROR", `robot-doc 返回 HTTP ${response.status}`);
    }
    const envelope = parseEnvelope(await response.text());
    if (envelope.error) {
      throw mapUpstreamError(envelope.error.code, envelope.error.message);
    }
    if (!envelope.result) {
      throw new ServiceError("WECOM_API_ERROR", "robot-doc 响应缺少 result");
    }
    return parseToolPayload(envelope.result, name);
  }
}

function targetOf(input: { docId: string; docUrl?: string }): string {
  return input.docUrl ?? input.docId;
}

function stripUndefined(input: Record<string, unknown>): Record<string, unknown> {
  return Object.fromEntries(Object.entries(input).filter(([, value]) => value !== undefined));
}

function parseEnvelope(raw: string): JsonRpcEnvelope {
  const text = raw.trim();
  if (text.startsWith("event:") || text.startsWith("data:") || text.includes("\ndata:")) {
    const chunks = text
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter((line) => line.startsWith("data:"))
      .map((line) => line.slice(5).trim());
    if (chunks.length > 0) return JSON.parse(chunks.join("")) as JsonRpcEnvelope;
  }
  return JSON.parse(text) as JsonRpcEnvelope;
}

function parseToolPayload(
  result: NonNullable<JsonRpcEnvelope["result"]>,
  name: string,
): Record<string, unknown> {
  const text = result.content?.[0]?.text ?? "";
  if (result.isError === true) {
    throw mapUpstreamText(text, name);
  }
  const trimmed = text.trim();
  if (!trimmed) return {};
  if (trimmed.startsWith("{")) {
    try {
      const parsed = JSON.parse(trimmed) as Record<string, unknown>;
      if (parsed && typeof parsed === "object") {
        const errcode = typeof parsed.errcode === "number" ? parsed.errcode : 0;
        if (errcode !== 0) {
          throw mapUpstreamError(errcode, typeof parsed.errmsg === "string" ? parsed.errmsg : undefined);
        }
        return parsed;
      }
    } catch (err) {
      if (err instanceof ServiceError) throw err;
    }
  }
  return { content: text };
}

function mapUpstreamText(text: string, name: string): never {
  try {
    const parsed = JSON.parse(text) as { errcode?: unknown; errmsg?: unknown; message?: unknown };
    if (parsed && typeof parsed === "object") {
      if (parsed.errcode !== undefined) throw mapUpstreamError(parsed.errcode, String(parsed.errmsg ?? ""));
      if (typeof parsed.message === "string") {
        throw new ServiceError("WECOM_API_ERROR", parsed.message.slice(0, 256));
      }
    }
  } catch (err) {
    if (err instanceof ServiceError) throw err;
  }
  throw new ServiceError("WECOM_API_ERROR", text.trim().slice(0, 256) || `${name} 调用失败`);
}

function mapUpstreamError(code: unknown, message?: string): ServiceError {
  const errcode = typeof code === "number" ? code : Number(code);
  const detail = message?.trim() || `robot-doc 错误 ${String(code)}`;
  if (errcode === 640008 || errcode === 851003 || errcode === 851008) {
    return new ServiceError("FORBIDDEN_RESOURCE", `无智能表格权限：${detail}`, {
      next_action: "让文档所有者把机器人创建者加入文档，或用 bot-doc 的 create 重新创建",
    });
  }
  if (errcode === 301085 || errcode === 2022001 || errcode === 640027) {
    return new ServiceError("INVALID_REQUEST", `智能表格参数或类型不正确：${detail}`, {
      next_action: "先用 bot-smartsheet 的 describe 查询子表与字段",
    });
  }
  return new ServiceError("WECOM_API_ERROR", detail.slice(0, 256));
}

function firstString(record: Record<string, unknown>, keys: string[]): string | undefined {
  for (const key of keys) {
    const value = record[key];
    if (typeof value === "string" && value.trim()) return value.trim();
    if (typeof value === "number") return String(value);
  }
  return undefined;
}

function extractArray(
  record: Record<string, unknown>,
  keys: string[],
): Record<string, unknown>[] {
  for (const key of keys) {
    const value = record[key];
    if (Array.isArray(value)) {
      return value.filter(
        (item): item is Record<string, unknown> => Boolean(item) && typeof item === "object",
      );
    }
  }
  const data = record.data;
  if (data && typeof data === "object" && !Array.isArray(data)) {
    return extractArray(data as Record<string, unknown>, keys);
  }
  return [];
}

function extractRecords(payload: Record<string, unknown>): SmartSheetRecord[] {
  return extractArray(payload, ["records", "items", "rows"]).map((item) => {
    const values = item.values ?? item.fields ?? item.cells ?? {};
    return {
      record_id: firstString(item, ["record_id", "recordId", "id"]) ?? "",
      values:
        values && typeof values === "object" && !Array.isArray(values)
          ? (values as Record<string, unknown>)
          : {},
    };
  });
}
