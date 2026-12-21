import { ServiceError } from "./errors.js";

/**
 * 智能表格能力的最小客户端契约。
 *
 * 官方端点尚未核验，因此这里只固定「能力语义」，不猜测 HTTP 路径、鉴权位置或字段名。
 * 真实实现（HTTP / wecom-cli / Webhook）通过 ToolDeps.smartSheet 注入，测试用替身即可覆盖全部分支。
 */

export type SmartSheetRecord = {
  record_id: string;
  values: Record<string, unknown>;
};

export type SmartSheetQueryInput = {
  docId: string;
  /** robot-plane 可直接接受文档链接；app-plane 忽略 */
  docUrl?: string;
  sheetTitle: string;
  fieldTitles?: string[];
  filter?: Record<string, unknown>;
  sort?: unknown;
  limit: number;
  cursor?: string;
};

export type SmartSheetQueryResult = {
  records: SmartSheetRecord[];
  nextCursor: string | null;
};

export type SmartSheetUpsertInput = {
  docId: string;
  docUrl?: string;
  sheetTitle: string;
  recordId?: string;
  values: Record<string, unknown>;
};

export type SmartSheetUpsertResult = {
  recordId: string;
  created: boolean;
};

export type SmartSheetDeleteInput = {
  docId: string;
  docUrl?: string;
  sheetTitle: string;
  recordIds: string[];
};

export type SmartSheetDeleteResult = {
  deleted: number;
};

/** 子表元信息：用于发现 sheet_id / 标题，避免调用方猜测子表名 */
export type SmartSheetSheet = {
  sheet_id: string;
  title: string;
  type?: string;
};

/** 字段元信息：用于发现字段名与类型，避免调用方猜列名 */
export type SmartSheetField = {
  field_id: string;
  field_title: string;
  field_type: string;
};

/**
 * robot-doc 智能表格的结构化操作。
 *
 * 这些能力（子表/字段增删改、视图、图表、导入、SQL 查询、附件上传）官方只在
 * 机器人平面提供 MCP 工具，因此统一走 invoke 透传，避免在契约层重复二十份
 * 几乎相同的签名。参数结构以官方工具为准，服务端只做必要校验与审计。
 */
export type SmartSheetOperation =
  | "get"
  | "sheets_add"
  | "sheets_update"
  | "sheets_delete"
  | "fields_add"
  | "fields_update"
  | "fields_delete"
  | "records_add"
  | "records_update"
  | "records_delete"
  | "views_list"
  | "views_add"
  | "views_update"
  | "views_delete"
  | "charts_list"
  | "charts_add"
  | "charts_update"
  | "charts_delete"
  | "import_submit"
  | "import_query"
  | "records_query_submit"
  | "records_query_query"
  | "files_upload"
  | "images_upload";

/** 只读操作：scope 为 smartsheet.read，受字段黑名单与资源 ACL 约束 */
export const SMARTSHEET_READ_OPERATIONS: readonly SmartSheetOperation[] = [
  "get",
  "views_list",
  "charts_list",
  "import_query",
  "records_query_submit",
  "records_query_query",
];

export function smartSheetScopeOf(operation: SmartSheetOperation): string {
  return SMARTSHEET_READ_OPERATIONS.includes(operation) ? "smartsheet.read" : "smartsheet.write";
}

export type SmartSheetInvokeInput = {
  /** 文档 ID；import_submit / import_query 等文件级操作可为空 */
  docId?: string;
  /** robot-plane 可直接接受文档链接，优先于 docId */
  docUrl?: string;
  /** 官方工具参数（不含 docid，服务端补全） */
  args?: Record<string, unknown>;
};

export interface SmartSheetClient {
  queryRecords(input: SmartSheetQueryInput): Promise<SmartSheetQueryResult>;
  getRecord(input: {
    docId: string;
    sheetTitle: string;
    recordId: string;
    docUrl?: string;
  }): Promise<SmartSheetRecord | null>;
  upsertRecord(input: SmartSheetUpsertInput): Promise<SmartSheetUpsertResult>;
  /** 删除记录（仅用于批量写入失败后的补偿回滚） */
  deleteRecords(input: SmartSheetDeleteInput): Promise<SmartSheetDeleteResult>;
  /** 列出文档下的数据子表（过滤仪表盘等非数据视图） */
  listSheets(docId: string, docUrl?: string): Promise<SmartSheetSheet[]>;
  /** 列出指定子表的字段 */
  listFields(docId: string, sheetTitle: string, docUrl?: string): Promise<SmartSheetField[]>;
  /** 结构编辑 / 视图 / 图表 / 导入 / SQL / 上传等扩展能力 */
  invoke(operation: SmartSheetOperation, input: SmartSheetInvokeInput): Promise<Record<string, unknown>>;
}

/**
 * 默认实现：明确失败，而不是退回「假装成功」或猜测端点。
 * 完成 P0 端点核验后，注入真实 SmartSheetClient 即可启用能力。
 */
export class UnavailableSmartSheetClient implements SmartSheetClient {
  private fail(): never {
    throw new ServiceError(
      "SMARTSHEET_UNAVAILABLE",
      "智能表格端点尚未核验，服务未注入 SmartSheetClient；完成 P0 核验后注入实现即可启用",
    );
  }

  async queryRecords(): Promise<SmartSheetQueryResult> {
    return this.fail();
  }

  async getRecord(): Promise<SmartSheetRecord | null> {
    return this.fail();
  }

  async upsertRecord(): Promise<SmartSheetUpsertResult> {
    return this.fail();
  }

  async deleteRecords(): Promise<SmartSheetDeleteResult> {
    return this.fail();
  }

  async listSheets(): Promise<SmartSheetSheet[]> {
    return this.fail();
  }

  async listFields(): Promise<SmartSheetField[]> {
    return this.fail();
  }

  async invoke(): Promise<Record<string, unknown>> {
    return this.fail();
  }
}

export function createUnavailableSmartSheetClient(): SmartSheetClient {
  return new UnavailableSmartSheetClient();
}

/** 审计与日志里只保留可关联的前后缀，避免完整 docid 落库 */
export function maskIdentifier(value: string): string {
  if (value.length <= 8) return "****";
  return `${value.slice(0, 4)}****${value.slice(-4)}`;
}
