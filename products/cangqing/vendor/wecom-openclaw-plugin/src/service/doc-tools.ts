import type { AuthContext } from "./auth.js";
import type { DocClient, DocReadResult, DocSearchInput, DocType } from "./doc.js";
import { maskSensitiveText, redactTerms, truncateByBytes } from "./doc.js";
import { resolveDocReferenceInput } from "./doc-link.js";
import { ServiceError } from "./errors.js";
import type { ServiceConfig } from "./config.js";
import { recordCreatedResourcesSafe } from "./resource-ledger.js";
import type { SmartSheetClient, SmartSheetOperation } from "./smartsheet.js";
import { maskIdentifier, smartSheetScopeOf } from "./smartsheet.js";
import type { Store } from "./store.js";
import { requireResourceAcl, requireScopeWithAudit } from "./tool-guards.js";
import type { WedocAppClient } from "./wedoc-app.js";

/**
 * 文档能力的五个聚合 MCP 工具：文档 / 表格 / 智能文档 / 智能表格 / 权限。
 *
 * 每个工具用 `action` 区分具体接口，参数放在 `payload` 中按官方字段透传；
 * 服务端只做目标解析、权限校验、审计与必要的必填校验，不再为每个接口
 * 单独暴露一个 MCP 工具。
 */

export type DocToolDeps = {
  config: ServiceConfig;
  store: Store;
  /** 自建应用文档客户端；未配置时 app 动作返回 DOC_UNAVAILABLE */
  wedocApp?: WedocAppClient;
  /** robot-doc 客户端：补齐自建应用没有的搜索 / Markdown 导入等能力 */
  doc?: DocClient;
  /** robot-plane 智能表格客户端：SQL 查询等高级能力 */
  robotSmartSheet?: SmartSheetClient;
};

/** 由 tools.ts 注入的既有内核，避免 doc-tools 反向依赖 tools.ts */
export type DocToolBridges = {
  querySmartSheet: (
    input: Record<string, unknown>,
    ctx: { auth: AuthContext },
  ) => Promise<unknown>;
  upsertSmartSheet: (
    input: Record<string, unknown>,
    ctx: { auth: AuthContext },
  ) => Promise<unknown>;
  describeSmartSheet: (
    input: Record<string, unknown>,
    ctx: { auth: AuthContext },
  ) => Promise<unknown>;
  batchUpsertSmartSheet: (
    input: Record<string, unknown>,
    ctx: { auth: AuthContext },
  ) => Promise<unknown>;
};

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: { auth: AuthContext }) => Promise<unknown>;
};

type ActionSpec = {
  /** 自建应用接口路径；为空表示只能走 robot */
  path?: string;
  scope: string;
  needsDocId?: boolean;
  required?: string[];
  /** 智能表格 Webhook：没有 access_token，只有 key */
  webhook?: boolean;
  robot?: (
    deps: DocToolDeps,
    payload: Record<string, unknown>,
    docId: string,
    docUrl?: string,
  ) => Promise<unknown>;
};

/** 直接透传官方机器人 MCP 工具；docid 由服务端解析后覆盖，避免调用方改目标 */
function robotInvoke(toolName: string, opts: { withDocId?: boolean } = {}): ActionSpec["robot"] {
  return async (deps, payload, docId) => {
    const client = requireDocClient(deps);
    if (!client.invoke) throw robotUnavailable("invoke");
    return client.invoke(toolName, {
      ...payload,
      ...(opts.withDocId !== false && docId ? { docid: docId } : {}),
    });
  };
}

const DOC_ACTIONS: Record<string, ActionSpec> = {
  create: {
    path: "/cgi-bin/wedoc/create_doc",
    scope: "doc.write",
    required: ["doc_type", "doc_name"],
    robot: (deps, payload) =>
      requireDocClient(deps).createDoc?.({
        docType: robotDocType(payload.doc_type),
        name: String(payload.doc_name),
        ...(payload.content !== undefined ? { content: String(payload.content) } : {}),
        ...(payload.content_type !== undefined
          ? { contentType: payload.content_type as never }
          : {}),
      }) ?? Promise.reject(robotUnavailable("createDoc")),
  },
  get_base_info: { path: "/cgi-bin/wedoc/get_doc_base_info", scope: "doc.read", needsDocId: true },
  rename: {
    path: "/cgi-bin/wedoc/rename_doc",
    scope: "doc.write",
    needsDocId: true,
    required: ["new_name"],
    robot: robotInvoke("doc_names_update"),
  },
  delete: { path: "/cgi-bin/wedoc/del_doc", scope: "doc.write", needsDocId: true },
  share: { path: "/cgi-bin/wedoc/doc_share", scope: "doc.read", needsDocId: true },
  read: { path: "/cgi-bin/wedoc/document/get", scope: "doc.read", needsDocId: true },
  update: {
    path: "/cgi-bin/wedoc/document/batch_update",
    scope: "doc.write",
    needsDocId: true,
    required: ["requests"],
  },
  upload_image: {
    path: "/cgi-bin/wedoc/image_upload",
    scope: "doc.write",
    needsDocId: true,
    required: ["base64_content"],
  },
  upload_file: {
    path: "/cgi-bin/wedoc/file_upload",
    scope: "doc.write",
    needsDocId: true,
    required: ["file_name", "file_base64_content"],
  },
  upload_file_init: {
    path: "/cgi-bin/wedoc/file_upload_init",
    scope: "doc.write",
    needsDocId: true,
    required: ["file_name", "size", "block_sha"],
  },
  upload_file_part: {
    path: "/cgi-bin/wedoc/file_upload_part",
    scope: "doc.write",
    required: ["upload_key", "index", "file_base64_content"],
  },
  form_create: {
    path: "/cgi-bin/wedoc/create_form",
    scope: "doc.write",
    required: ["form_info"],
  },
  form_update: {
    path: "/cgi-bin/wedoc/modify_form",
    scope: "doc.write",
    required: ["formid", "oper", "form_info"],
  },
  form_get: { path: "/cgi-bin/wedoc/get_form_info", scope: "doc.read", required: ["formid"] },
  form_statistic: {
    path: "/cgi-bin/wedoc/get_form_statistic",
    scope: "doc.read",
    required: ["repeated_id", "req_type"],
  },
  form_answer: {
    path: "/cgi-bin/wedoc/get_form_answer",
    scope: "doc.read",
    required: ["repeated_id", "answer_ids"],
  },
  import_submit: {
    scope: "doc.write",
    robot: robotInvoke("doc_import_submit", { withDocId: false }),
  },
  import_query: {
    scope: "doc.write",
    required: ["taskid"],
    robot: robotInvoke("doc_import_query", { withDocId: false }),
  },
  rules_update: {
    scope: "doc.write",
    needsDocId: true,
    robot: robotInvoke("doc_rules_update"),
  },
  media_upload: {
    scope: "doc.write",
    robot: robotInvoke("media_upload", { withDocId: false }),
  },
  media_download: {
    scope: "doc.read",
    robot: robotInvoke("media_download", { withDocId: false }),
  },
  read_markdown: {
    scope: "doc.read",
    needsDocId: true,
    robot: async (deps, _payload, docId) =>
      sanitizeDocResult(deps, await requireDocClient(deps).readDoc({ docId })),
  },
  search: {
    scope: "doc.read",
    required: ["keywords"],
    robot: (deps, payload) =>
      requireDocClient(deps).searchDocs?.(toSearchInput(payload)) ??
      Promise.reject(robotUnavailable("searchDocs")),
  },
  create_with_content: {
    scope: "doc.write",
    required: ["doc_type", "name"],
    robot: (deps, payload) =>
      requireDocClient(deps).createDoc?.({
        docType: robotDocType(payload.doc_type),
        name: String(payload.name),
        ...(payload.content !== undefined ? { content: String(payload.content) } : {}),
        ...(payload.content_type !== undefined
          ? { contentType: payload.content_type as never }
          : {}),
      }) ?? Promise.reject(robotUnavailable("createDoc")),
  },
  append_markdown: {
    scope: "doc.write",
    needsDocId: true,
    required: ["content"],
    robot: (deps, payload, docId) =>
      requireDocClient(deps).editDoc?.({
        docId,
        target: "doc",
        operation: "append",
        content: String(payload.content),
      }) ?? Promise.reject(robotUnavailable("editDoc")),
  },
  overwrite_markdown: {
    scope: "doc.write",
    needsDocId: true,
    required: ["content"],
    robot: (deps, payload, docId) =>
      requireDocClient(deps).editDoc?.({
        docId,
        target: "doc",
        operation: "overwrite",
        content: String(payload.content),
        ...(payload.content_type !== undefined
          ? { contentType: payload.content_type as never }
          : {}),
      }) ?? Promise.reject(robotUnavailable("editDoc")),
  },
  add_members: {
    scope: "doc.write",
    needsDocId: true,
    required: ["members"],
    robot: (deps, payload, docId) =>
      requireDocClient(deps).shareDoc?.({
        docId,
        members: payload.members as never,
      }) ?? Promise.reject(robotUnavailable("shareDoc")),
  },
};

const SHEET_ACTIONS: Record<string, ActionSpec> = {
  get_properties: {
    path: "/cgi-bin/wedoc/spreadsheet/get_sheet_properties",
    scope: "doc.read",
    needsDocId: true,
  },
  get_range: {
    path: "/cgi-bin/wedoc/spreadsheet/get_sheet_range_data",
    scope: "doc.read",
    needsDocId: true,
    required: ["sheet_id", "range"],
  },
  update: {
    path: "/cgi-bin/wedoc/spreadsheet/batch_update",
    scope: "doc.write",
    needsDocId: true,
    required: ["requests"],
  },
  read_markdown: {
    scope: "doc.read",
    needsDocId: true,
    robot: async (deps, _payload, docId) =>
      sanitizeDocResult(deps, await requireDocClient(deps).readDoc({ docId })),
  },
  update_range: {
    scope: "doc.write",
    needsDocId: true,
    required: ["sheet_id", "grid_data"],
    robot: (deps, payload, docId) =>
      requireDocClient(deps).editDoc?.({
        docId,
        target: "sheet",
        operation: "range_update",
        sheetId: String(payload.sheet_id),
        gridData: payload.grid_data as Record<string, unknown>,
      }) ?? Promise.reject(robotUnavailable("editDoc")),
  },
  append_row: {
    scope: "doc.write",
    needsDocId: true,
    required: ["sheet_id", "row"],
    robot: (deps, payload, docId) =>
      requireDocClient(deps).editDoc?.({
        docId,
        target: "sheet",
        operation: "row_append",
        sheetId: String(payload.sheet_id),
        row: payload.row as Record<string, unknown>,
      }) ?? Promise.reject(robotUnavailable("editDoc")),
  },
  create: {
    scope: "doc.write",
    required: ["name"],
    robot: robotInvoke("sheet_create", { withDocId: false }),
  },
  get: {
    scope: "doc.read",
    needsDocId: true,
    robot: robotInvoke("sheet_get"),
  },
  import_submit: {
    scope: "doc.write",
    robot: robotInvoke("sheet_import_submit", { withDocId: false }),
  },
  import_query: {
    scope: "doc.write",
    required: ["taskid"],
    robot: robotInvoke("sheet_import_query", { withDocId: false }),
  },
  read_range_submit: {
    scope: "doc.read",
    needsDocId: true,
    required: ["sheet_id", "range"],
    robot: robotInvoke("sheet_ranges_get_submit"),
  },
  read_range_query: {
    scope: "doc.read",
    required: ["taskid"],
    robot: robotInvoke("sheet_ranges_get_query", { withDocId: false }),
  },
  add_subsheet: {
    scope: "doc.write",
    needsDocId: true,
    required: ["title"],
    robot: robotInvoke("sheet_subsheets_add"),
  },
  delete_subsheet: {
    scope: "doc.write",
    needsDocId: true,
    required: ["sheet_id"],
    robot: robotInvoke("sheet_subsheets_delete"),
  },
};

const SMARTPAGE_ACTIONS: Record<string, ActionSpec> = {
  create: {
    scope: "doc.write",
    required: ["name"],
    robot: (deps, payload) =>
      requireDocClient(deps).createDoc?.({
        docType: "smartpage",
        name: String(payload.name),
        ...(payload.content !== undefined ? { content: String(payload.content) } : {}),
        ...(payload.content_type !== undefined
          ? { contentType: payload.content_type as never }
          : {}),
      }) ?? Promise.reject(robotUnavailable("createDoc")),
  },
  get_page_hierarchy: {
    path: "/cgi-bin/wedoc/smartdoc/get_page_hierarchy",
    scope: "doc.read",
    needsDocId: true,
  },
  add_page: {
    path: "/cgi-bin/wedoc/smartdoc/add_page",
    scope: "doc.write",
    needsDocId: true,
    required: ["info"],
    robot: (deps, payload, docId) => {
      const info = asRecord(payload.info);
      return (
        requireDocClient(deps).updatePages?.({
          docId,
          createPage: {
            pageName: String(info.title ?? info.page_name ?? "未命名页面"),
            ...(info.parent_id !== undefined ? { parentPageId: String(info.parent_id) } : {}),
            ...(info.index !== undefined ? { index: Number(info.index) } : {}),
          },
        }) ?? Promise.reject(robotUnavailable("updatePages"))
      );
    },
  },
  update_page: {
    path: "/cgi-bin/wedoc/smartdoc/update_page",
    scope: "doc.write",
    needsDocId: true,
    required: ["info"],
  },
  delete_page: {
    path: "/cgi-bin/wedoc/smartdoc/delete_page",
    scope: "doc.write",
    needsDocId: true,
    required: ["page_id"],
    robot: (deps, payload, docId) =>
      requireDocClient(deps).updatePages?.({
        docId,
        deletePage: { pageId: String(payload.page_id) },
      }) ?? Promise.reject(robotUnavailable("updatePages")),
  },
  add_blocks: {
    path: "/cgi-bin/wedoc/smartdoc/add_blocks",
    scope: "doc.write",
    needsDocId: true,
    required: ["page_id", "blocks"],
  },
  update_blocks: {
    path: "/cgi-bin/wedoc/smartdoc/update_blocks",
    scope: "doc.write",
    needsDocId: true,
    required: ["page_id", "blocks"],
  },
  delete_blocks: {
    path: "/cgi-bin/wedoc/smartdoc/delete_blocks",
    scope: "doc.write",
    needsDocId: true,
    required: ["page_id", "ids"],
  },
  list_blocks: {
    path: "/cgi-bin/wedoc/smartdoc/get_block_list",
    scope: "doc.read",
    needsDocId: true,
    required: ["page_id"],
  },
  read_blocks: {
    scope: "doc.read",
    needsDocId: true,
    required: ["page_id"],
    robot: robotInvoke("smartpage_pages_get"),
  },
  export: {
    path: "/cgi-bin/wedoc/smartdoc/export_task",
    scope: "doc.read",
    needsDocId: true,
    required: ["content_type"],
  },
  get_export_result: {
    path: "/cgi-bin/wedoc/smartdoc/get_export_result",
    scope: "doc.read",
    required: ["task_id"],
  },
  get_smartsheet: {
    path: "/cgi-bin/wedoc/smartdoc/get_smartsheet_info",
    scope: "doc.read",
    needsDocId: true,
  },
  add_smartsheet: {
    path: "/cgi-bin/wedoc/smartdoc/add_smartsheet",
    scope: "doc.write",
    needsDocId: true,
    required: ["info"],
  },
  update_smartsheet: {
    path: "/cgi-bin/wedoc/smartdoc/update_smartsheet",
    scope: "doc.write",
    needsDocId: true,
    required: ["info"],
  },
  delete_smartsheet: {
    path: "/cgi-bin/wedoc/smartdoc/delete_smartsheet",
    scope: "doc.write",
    needsDocId: true,
    required: ["block_id"],
  },
  publish: {
    path: "/cgi-bin/wedoc/smartdoc/publish",
    scope: "doc.write",
    needsDocId: true,
  },
  cancel_publish: {
    path: "/cgi-bin/wedoc/smartdoc/cancel_publish",
    scope: "doc.write",
    needsDocId: true,
  },
  publish_setting: {
    path: "/cgi-bin/wedoc/smartdoc/publish_setting",
    scope: "doc.write",
    needsDocId: true,
  },
  import_submit: {
    scope: "doc.write",
    robot: robotInvoke("smartpage_import_submit", { withDocId: false }),
  },
  import_query: {
    scope: "doc.write",
    required: ["taskid"],
    robot: robotInvoke("smartpage_import_query", { withDocId: false }),
  },
  import: {
    scope: "doc.write",
    required: ["name"],
    robot: (deps, payload) =>
      requireDocClient(deps).importDoc?.({
        name: String(payload.name),
        ...(payload.content !== undefined ? { content: String(payload.content) } : {}),
        ...(payload.file_path !== undefined ? { filePath: String(payload.file_path) } : {}),
        ...(payload.content_type !== undefined
          ? { contentType: payload.content_type as never }
          : {}),
      }) ?? Promise.reject(robotUnavailable("importDoc")),
  },
  read_pages: {
    scope: "doc.read",
    needsDocId: true,
    robot: async (deps, _payload, docId) =>
      sanitizeDocResult(deps, await requireDocClient(deps).readDoc({ docId })),
  },
  append_markdown: {
    scope: "doc.write",
    needsDocId: true,
    required: ["page_id", "content"],
    robot: (deps, payload, docId) =>
      requireDocClient(deps).editDoc?.({
        docId,
        target: "smartpage",
        operation: "append",
        pageId: String(payload.page_id),
        content: String(payload.content),
        ...(payload.content_type !== undefined
          ? { contentType: payload.content_type as never }
          : {}),
      }) ?? Promise.reject(robotUnavailable("editDoc")),
  },
  overwrite_markdown: {
    scope: "doc.write",
    needsDocId: true,
    required: ["page_id", "content"],
    robot: (deps, payload, docId) =>
      requireDocClient(deps).editDoc?.({
        docId,
        target: "smartpage",
        operation: "overwrite",
        pageId: String(payload.page_id),
        content: String(payload.content),
        ...(payload.content_type !== undefined
          ? { contentType: payload.content_type as never }
          : {}),
      }) ?? Promise.reject(robotUnavailable("editDoc")),
  },
  update_pages: {
    scope: "doc.write",
    needsDocId: true,
    robot: (deps, payload, docId) =>
      requireDocClient(deps).updatePages?.({
        docId,
        ...payload,
      } as never) ?? Promise.reject(robotUnavailable("updatePages")),
  },
  update_blocks_mdx: {
    scope: "doc.write",
    needsDocId: true,
    required: ["page_id", "method"],
    robot: (deps, payload, docId) =>
      requireDocClient(deps).updateBlocks?.({
        docId,
        ...payload,
      } as never) ?? Promise.reject(robotUnavailable("updateBlocks")),
  },
  upload: {
    scope: "doc.write",
    needsDocId: true,
    robot: (deps, payload, docId) =>
      requireDocClient(deps).uploadDocFile?.({
        docId,
        kind: (payload.kind as never) ?? "file",
        ...(payload.file_path !== undefined ? { filePath: String(payload.file_path) } : {}),
        ...(payload.media_id !== undefined ? { mediaId: String(payload.media_id) } : {}),
      }) ?? Promise.reject(robotUnavailable("uploadDocFile")),
  },
  databases: {
    scope: "doc.read",
    needsDocId: true,
    robot: (deps, payload, docId) =>
      requireDocClient(deps).getDocDatabases?.({
        docId,
        ...(payload.table_name !== undefined ? { tableName: String(payload.table_name) } : {}),
      }) ?? Promise.reject(robotUnavailable("getDocDatabases")),
  },
};

const SMARTSHEET_ACTIONS: Record<string, ActionSpec> = {
  create: {
    scope: "smartsheet.write",
    required: ["name"],
    robot: (deps, payload) =>
      requireDocClient(deps).createDoc?.({
        docType: "smartsheet",
        name: String(payload.name),
        ...(payload.content !== undefined ? { content: String(payload.content) } : {}),
        ...(payload.sheet_title !== undefined ? { sheetTitle: String(payload.sheet_title) } : {}),
        ...(Array.isArray(payload.fields) ? { fields: payload.fields } : {}),
      }) ?? Promise.reject(robotUnavailable("createDoc")),
  },
  get: {
    scope: "smartsheet.read",
    needsDocId: true,
    robot: robotSheetOperation("get"),
  },
  get_sheets: { path: "/cgi-bin/wedoc/smartsheet/get_sheet", scope: "smartsheet.read", needsDocId: true },
  add_sheet: {
    path: "/cgi-bin/wedoc/smartsheet/add_sheet",
    scope: "smartsheet.write",
    needsDocId: true,
    required: ["properties"],
  },
  update_sheet: {
    path: "/cgi-bin/wedoc/smartsheet/update_sheet",
    scope: "smartsheet.write",
    needsDocId: true,
    required: ["properties"],
  },
  delete_sheet: {
    path: "/cgi-bin/wedoc/smartsheet/delete_sheet",
    scope: "smartsheet.write",
    needsDocId: true,
  },
  get_views: {
    path: "/cgi-bin/wedoc/smartsheet/get_views",
    scope: "smartsheet.read",
    needsDocId: true,
  },
  add_view: {
    path: "/cgi-bin/wedoc/smartsheet/add_view",
    scope: "smartsheet.write",
    needsDocId: true,
    required: ["view_title", "view_type"],
  },
  update_view: {
    path: "/cgi-bin/wedoc/smartsheet/update_view",
    scope: "smartsheet.write",
    needsDocId: true,
    required: ["view_id"],
  },
  delete_views: {
    path: "/cgi-bin/wedoc/smartsheet/delete_views",
    scope: "smartsheet.write",
    needsDocId: true,
    required: ["view_ids"],
  },
  get_fields: {
    path: "/cgi-bin/wedoc/smartsheet/get_fields",
    scope: "smartsheet.read",
    needsDocId: true,
  },
  add_fields: {
    path: "/cgi-bin/wedoc/smartsheet/add_fields",
    scope: "smartsheet.write",
    needsDocId: true,
    required: ["fields"],
  },
  update_fields: {
    path: "/cgi-bin/wedoc/smartsheet/update_fields",
    scope: "smartsheet.write",
    needsDocId: true,
    required: ["fields"],
  },
  delete_fields: {
    path: "/cgi-bin/wedoc/smartsheet/delete_fields",
    scope: "smartsheet.write",
    needsDocId: true,
    required: ["field_ids"],
  },
  get_records: {
    path: "/cgi-bin/wedoc/smartsheet/get_records",
    scope: "smartsheet.read",
    needsDocId: true,
  },
  add_records: {
    path: "/cgi-bin/wedoc/smartsheet/add_records",
    scope: "smartsheet.write",
    needsDocId: true,
    required: ["records"],
  },
  update_records: {
    path: "/cgi-bin/wedoc/smartsheet/update_records",
    scope: "smartsheet.write",
    needsDocId: true,
    required: ["records"],
  },
  delete_records: {
    path: "/cgi-bin/wedoc/smartsheet/delete_records",
    scope: "smartsheet.write",
    needsDocId: true,
    required: ["record_ids"],
  },
  webhook_add: {
    webhook: true,
    scope: "smartsheet.write",
    required: ["webhook_key", "add_records"],
  },
  webhook_update: {
    webhook: true,
    scope: "smartsheet.write",
    required: ["webhook_key", "update_records"],
  },
  import_submit: {
    scope: "smartsheet.write",
    robot: robotSheetOperation("import_submit"),
  },
  import_query: {
    scope: "smartsheet.write",
    robot: robotSheetOperation("import_query"),
  },
  records_query_submit: {
    scope: "smartsheet.read",
    needsDocId: true,
    robot: robotSheetOperation("records_query_submit"),
  },
  records_query_query: {
    scope: "smartsheet.read",
    robot: robotSheetOperation("records_query_query"),
  },
  charts_list: {
    scope: "smartsheet.read",
    needsDocId: true,
    robot: robotSheetOperation("charts_list"),
  },
  charts_add: {
    scope: "smartsheet.write",
    needsDocId: true,
    robot: robotSheetOperation("charts_add"),
  },
  charts_update: {
    scope: "smartsheet.write",
    needsDocId: true,
    robot: robotSheetOperation("charts_update"),
  },
  charts_delete: {
    scope: "smartsheet.write",
    needsDocId: true,
    robot: robotSheetOperation("charts_delete"),
  },
  upload_file: {
    scope: "smartsheet.write",
    needsDocId: true,
    robot: robotSheetOperation("files_upload"),
  },
  upload_image: {
    scope: "smartsheet.write",
    needsDocId: true,
    robot: robotSheetOperation("images_upload"),
  },
  query_records: { scope: "smartsheet.read", needsDocId: true },
  upsert_record: { scope: "smartsheet.write", needsDocId: true, required: ["sheet_title", "values"] },
  describe: { scope: "smartsheet.read", needsDocId: true },
  batch_upsert: {
    scope: "smartsheet.write",
    needsDocId: true,
    required: ["sheet_title", "items"],
  },
  // import_submit / import_query / records_query_query 等文件级操作不需要 docid
  op: { scope: "smartsheet.write", required: ["operation"] },
};

/** robot-doc 智能表格工具名与统一 action 的对应关系（官方《API模式机器人文档使用说明》） */
const ROBOT_SMARTSHEET_OPERATION: Record<string, SmartSheetOperation> = {
  add_sheet: "sheets_add",
  update_sheet: "sheets_update",
  delete_sheet: "sheets_delete",
  get_views: "views_list",
  add_view: "views_add",
  update_view: "views_update",
  delete_views: "views_delete",
  add_fields: "fields_add",
  update_fields: "fields_update",
  delete_fields: "fields_delete",
  add_records: "records_add",
  update_records: "records_update",
  delete_records: "records_delete",
};

const BRIDGE_SMARTSHEET_ACTIONS = new Set([
  "query_records",
  "upsert_record",
  "describe",
  "batch_upsert",
]);

/** 官方机器人智能表格工具（操作名与 robot-smartsheet-http 的 OPERATION_TOOLS 一致） */
function robotSheetOperation(operation: SmartSheetOperation): ActionSpec["robot"] {
  return async (deps, payload, docId, docUrl) => {
    const client = deps.robotSmartSheet;
    if (!client) {
      throw new ServiceError(
        "SMARTSHEET_UNAVAILABLE",
        "robot 平面智能表格需要 WECOM_DOC_ROBOT_APIKEY",
      );
    }
    return client.invoke(operation, {
      ...(docId ? { docId } : {}),
      ...(docUrl ? { docUrl } : {}),
      args: { ...payload },
    });
  };
}

function buildRobotSheetArgs(
  action: string,
  payload: Record<string, unknown>,
): Record<string, unknown> {
  if (action === "add_view") {
    return {
      sheet_title: payload.sheet_title,
      views: payload.views ?? [
        { title: payload.view_title, type: payload.view_type, ...(payload.property ? { property: payload.property } : {}) },
      ],
    };
  }
  if (action === "update_view") {
    return {
      sheet_title: payload.sheet_title,
      views: payload.views ?? [
        {
          id: payload.view_id,
          ...(payload.view_title ? { title: payload.view_title } : {}),
          ...(payload.property ? { property: payload.property } : {}),
        },
      ],
    };
  }
  if (action === "delete_views") {
    const ids = Array.isArray(payload.view_ids) ? payload.view_ids : [];
    return { sheet_title: payload.sheet_title, views: ids.map((id) => ({ id })) };
  }
  if (action === "delete_fields") {
    const ids = Array.isArray(payload.field_ids) ? payload.field_ids : [];
    return { sheet_title: payload.sheet_title, fields: ids.map((id) => ({ field_id: id })) };
  }
  if (action === "delete_records") {
    const ids = Array.isArray(payload.record_ids) ? payload.record_ids : [];
    return {
      sheet_title: payload.sheet_title,
      records: ids.map((id) => ({ record_id: id })),
    };
  }
  if (action === "add_sheet" || action === "update_sheet") {
    const properties = asRecord(payload.properties);
    const sheetTitle = properties.title ?? payload.sheet_title;
    return {
      ...(sheetTitle ? { sheet_title: sheetTitle } : {}),
      ...(payload.new_sheet_title ? { new_sheet_title: payload.new_sheet_title } : {}),
      ...(payload.fields ? { fields: payload.fields } : {}),
    };
  }
  return { ...payload };
}

function attachRobotSmartSheetActions(): void {
  const invoke = (action: string): ActionSpec["robot"] => async (deps, payload, docId, docUrl) => {
    const client = deps.robotSmartSheet;
    if (!client) {
      throw new ServiceError(
        "SMARTSHEET_UNAVAILABLE",
        "robot 平面智能表格需要 WECOM_DOC_ROBOT_APIKEY",
      );
    }
    const operation = ROBOT_SMARTSHEET_OPERATION[action];
    if (!operation) {
      throw new ServiceError("DOC_UNAVAILABLE", `robot 暂不支持 action=${action}`);
    }
    return client.invoke(operation, {
      ...(docId ? { docId } : {}),
      ...(docUrl ? { docUrl } : {}),
      args: buildRobotSheetArgs(action, payload),
    });
  };

  const handlers: Record<string, ActionSpec["robot"]> = {
    get_sheets: async (deps, _payload, docId, docUrl) => {
      const client = deps.robotSmartSheet;
      if (!client) {
        throw new ServiceError("SMARTSHEET_UNAVAILABLE", "robot 平面智能表格需要 WECOM_DOC_ROBOT_APIKEY");
      }
      return client.listSheets(docId, docUrl);
    },
    get_fields: async (deps, payload, docId, docUrl) => {
      const client = deps.robotSmartSheet;
      if (!client) {
        throw new ServiceError("SMARTSHEET_UNAVAILABLE", "robot 平面智能表格需要 WECOM_DOC_ROBOT_APIKEY");
      }
      return client.listFields(docId, String(payload.sheet_title ?? ""), docUrl);
    },
    get_records: async (deps, payload, docId, docUrl) => {
      const client = deps.robotSmartSheet;
      if (!client) {
        throw new ServiceError("SMARTSHEET_UNAVAILABLE", "robot 平面智能表格需要 WECOM_DOC_ROBOT_APIKEY");
      }
      return client.queryRecords({
        docId,
        ...(docUrl ? { docUrl } : {}),
        sheetTitle: String(payload.sheet_title ?? ""),
        limit: payload.limit !== undefined ? Number(payload.limit) : 100,
        ...(payload.cursor !== undefined ? { cursor: String(payload.cursor) } : {}),
        ...(payload.filter !== undefined ? { filter: payload.filter as Record<string, unknown> } : {}),
        ...(Array.isArray(payload.sort) ? { sort: payload.sort } : {}),
      });
    },
  };

  for (const action of Object.keys(SMARTSHEET_ACTIONS)) {
    if (action in handlers) continue;
    if (ROBOT_SMARTSHEET_OPERATION[action]) {
      handlers[action] = invoke(action);
    }
  }
  for (const [action, handler] of Object.entries(handlers)) {
    const spec = SMARTSHEET_ACTIONS[action];
    if (spec && handler) spec.robot = handler;
  }
}

attachRobotSmartSheetActions();

const PERMISSION_ACTIONS: Record<string, ActionSpec> = {
  get_auth: { path: "/cgi-bin/wedoc/doc_get_auth", scope: "doc.read", needsDocId: true },
  update_join_rule: {
    path: "/cgi-bin/wedoc/mod_doc_join_rule",
    scope: "doc.write",
    needsDocId: true,
  },
  update_members: {
    path: "/cgi-bin/wedoc/mod_doc_member",
    scope: "doc.write",
    needsDocId: true,
  },
  update_safety: {
    path: "/cgi-bin/wedoc/mod_doc_safty_setting",
    scope: "doc.write",
    needsDocId: true,
  },
  smartsheet_get_priv: {
    path: "/cgi-bin/wedoc/smartsheet/content_priv/get_sheet_priv",
    scope: "smartsheet.read",
    needsDocId: true,
    required: ["type"],
  },
  smartsheet_update_priv: {
    path: "/cgi-bin/wedoc/smartsheet/content_priv/update_sheet_priv",
    scope: "smartsheet.write",
    needsDocId: true,
    required: ["type", "priv_list"],
  },
  smartsheet_create_rule: {
    path: "/cgi-bin/wedoc/smartsheet/content_priv/create_rule",
    scope: "smartsheet.write",
    needsDocId: true,
    required: ["name"],
  },
  smartsheet_mod_rule_member: {
    path: "/cgi-bin/wedoc/smartsheet/content_priv/mod_rule_member",
    scope: "smartsheet.write",
    needsDocId: true,
    required: ["rule_id"],
  },
  smartsheet_delete_rule: {
    path: "/cgi-bin/wedoc/smartsheet/content_priv/delete_rule",
    scope: "smartsheet.write",
    needsDocId: true,
    required: ["rule_id_list"],
  },
};

const ACTION_HINTS: Record<string, string> = {
  "DOC:create":
    "doc_type(3文档/4表格/10智能表格/11智能文档)、doc_name、admin_users?、spaceid?、fatherid?；plane=robot 时只支持 3/10 且需 content?",
  get_base_info: "doc_id",
  rename: "doc_id、new_name",
  delete: "doc_id",
  share: "doc_id 或 formid",
  read: "doc_id（返回 document 节点树与 version）",
  update: "doc_id、version?、requests[]（官方 batch_update 结构）",
  upload_image: "doc_id、base64_content",
  upload_file: "doc_id、file_name、file_base64_content",
  upload_file_init: "doc_id、file_name、size、block_sha[]",
  upload_file_part: "upload_key、index、file_base64_content",
  form_create: "form_info（含 form_title/form_question）、spaceid?、fatherid?",
  form_update: "formid、oper(1问题/2设置)、form_info",
  form_get: "formid",
  form_statistic: "repeated_id、req_type(1/2/3)、start_time?、end_time?、limit?、cursor?",
  form_answer: "repeated_id、answer_ids[]",
  read_markdown: "doc_id（robot-doc 返回 Markdown 正文）",
  search: "keywords[]、doc_types?、search_scope?、creator_userids?、visitor_userids?、limit?",
  create_with_content: "doc_type、name、content?、file_path?",
  append_markdown: "doc_id、content",
  overwrite_markdown: "doc_id、content、content_type?",
  add_members: "doc_id、members[{userid,permission}]",
  "DOC:import_submit": "file_name、media_id 或 file_path、passwd?（异步导入为在线文档）",
  "DOC:import_query": "taskid",
  rules_update:
    "doc_id、enable_member_join_admin_check、corp_internal_join_auth?、corp_external_join_auth?（robot）",
  media_upload: "按官方 media_upload 参数上传，返回 media_id",
  media_download: "media_id",
  get_properties: "doc_id",
  get_range: "doc_id、sheet_id、range(A1:B2)（app 平面同步读取）",
  update_range: "doc_id、sheet_id、grid_data（robot 平面写区域）",
  append_row: "doc_id、sheet_id、row（robot 平面追加行）",
  "SHEET:create": "name（robot 新建在线表格）",
  "SHEET:get": "doc_id（返回工作表列表 sheet_id/标题/行列数）",
  "SHEET:import_submit": "name、media_id、passwd?（异步导入为在线表格）",
  "SHEET:import_query": "taskid",
  read_range_submit: "doc_id、sheet_id、range(A1:B2)（异步读取）",
  read_range_query: "taskid",
  add_subsheet: "doc_id、title、index?",
  delete_subsheet: "doc_id、sheet_id",
  "SMARTPAGE:create": "name、content?（robot 平面新建智能文档）",
  "SMARTPAGE:import_submit": "name、content? 或 file_path?（异步 Markdown 导入）",
  "SMARTPAGE:import_query": "taskid",
  get_page_hierarchy: "doc_id",
  add_page: "doc_id、info{title,parent_id?,after_id?,layout_mode?}；robot 只取 title/parent_id/index",
  update_page: "doc_id、info{page_id,title?,layout_mode?,after_id?,parent_id?}",
  delete_page: "doc_id、page_id（子页面级联删除）",
  add_blocks: "doc_id、page_id、blocks[]",
  update_blocks: "doc_id、page_id、blocks[]（每项需 id）",
  delete_blocks: "doc_id、page_id、ids[]",
  list_blocks: "doc_id、page_id、ids?、start?、limit?",
  read_blocks: "doc_id、page_id（robot 以 content_type=block 读取；可传 content_type）",
  export: "doc_id、content_type=1、page_id?",
  get_export_result: "task_id",
  get_smartsheet: "doc_id（返回内置数据表 ss_docid）",
  add_smartsheet: "doc_id、info{title?,after_id?}",
  update_smartsheet: "doc_id、info{block_id,title?,after_id?}",
  delete_smartsheet: "doc_id、block_id",
  publish: "doc_id、publish_range(1/3/4)、auth_list?",
  cancel_publish: "doc_id",
  publish_setting: "doc_id、publish_range?、auth_list?",
  import: "name、content?、file_path?（robot-doc Markdown 导入）",
  read_pages: "doc_id（返回 pages[].page_id 与正文）",
  update_pages: "doc_id、create_page/delete_page/rename_page/move_page/update_page_layout 五选一",
  update_blocks_mdx: "doc_id、page_id、method、mdx?、block_id?、block_ids?",
  upload: "doc_id、kind(file/image)、file_path? 或 media_id?",
  databases: "doc_id、table_name?",
  "SMARTSHEET:create": "name、content?、sheet_title?、fields[]（robot 新建智能表格）",
  "SMARTSHEET:get": "doc_id（返回基本信息与子表预览）",
  get_sheets: "doc_id、sheet_id?、need_all_type_sheet?（robot 只返回子表列表）",
  add_sheet: "doc_id、properties{title,index?}；robot 可用 sheet_title/fields",
  update_sheet: "doc_id、properties{sheet_id,title}；robot 用 sheet_title+new_sheet_title",
  delete_sheet: "doc_id、sheet_id(app) 或 sheet_title(robot)",
  get_views: "doc_id、sheet_id(app)/sheet_title(robot)、view_ids?、offset?、limit?",
  add_view: "doc_id、sheet_id(app)/sheet_title(robot)、view_title、view_type、property_*?",
  update_view: "doc_id、sheet_id(app)/sheet_title(robot)、view_id、view_title?、property?",
  delete_views: "doc_id、sheet_id(app)/sheet_title(robot)、view_ids[]",
  get_fields: "doc_id、sheet_id(app)/sheet_title(robot)、view_id?、field_ids?、field_titles?、offset?、limit?",
  add_fields: "doc_id、sheet_id(app)/sheet_title(robot)、fields[]",
  update_fields: "doc_id、sheet_id(app)/sheet_title(robot)、fields[]（每项含 field_id）",
  delete_fields: "doc_id、sheet_id(app)/sheet_title(robot)、field_ids[]",
  get_records: "doc_id、sheet_id(app)/sheet_title(robot)、view_id?、record_ids?、sort?、filter_spec?、offset?、limit?",
  add_records: "doc_id、sheet_id(app)/sheet_title(robot)、key_type?、records[{values}]",
  update_records: "doc_id、sheet_id(app)/sheet_title(robot)、key_type?、records[{record_id,values}]",
  delete_records: "doc_id、sheet_id(app)/sheet_title(robot)、record_ids[]",
  webhook_add: "webhook_key、add_records[]",
  webhook_update: "webhook_key、update_records[{record_id,values}]",
  "SMARTSHEET:import_submit": "name、media_id、passwd?（异步导入为智能表格）",
  "SMARTSHEET:import_query": "taskid",
  records_query_submit: "doc_id、sql（异步 SQL 查询）",
  records_query_query: "taskid",
  charts_list: "doc_id、sheet_title（仪表盘子表）",
  charts_add: "doc_id、sheet_title、charts[]",
  charts_update: "doc_id、sheet_title、charts[]",
  charts_delete: "doc_id、sheet_title、charts[]",
  "SMARTSHEET:upload_file": "doc_id、file_name、file_path? 或 media_id?",
  "SMARTSHEET:upload_image": "doc_id、file_name、file_path? 或 media_id?",
  query_records: "doc_id、sheet_title、field_titles?、filter?、sort?、limit?、cursor?",
  upsert_record: "doc_id、sheet_title、record_id?、values",
  describe: "doc_id、sheet_title?（不传返回子表列表）",
  batch_upsert: "doc_id、sheet_title、items[]（L2 人工确认）",
  op: "doc_id、operation、args（robot-plane 高级操作）",
  get_auth: "doc_id",
  update_join_rule: "doc_id、enable_corp_internal?、corp_internal_auth?、enable_corp_external?、corp_external_auth?、ban_share_external?、co_auth_list?",
  update_members: "doc_id、update_file_member_list?、del_file_member_list?",
  update_safety: "doc_id、enable_readonly_copy?、watermark{margin_type,show_visitor_name,show_text,text}",
  smartsheet_get_priv: "doc_id、type(1全员/2额外)、rule_id_list?",
  smartsheet_update_priv: "doc_id、type、rule_id?、name?、priv_list[]",
  smartsheet_create_rule: "doc_id、name",
  smartsheet_mod_rule_member: "doc_id、rule_id、add_member_range?、del_member_range?",
  smartsheet_delete_rule: "doc_id、rule_id_list[]",
};

function pickActions(
  source: Record<string, ActionSpec>,
  predicate: (action: string, spec: ActionSpec) => boolean,
  exclude: string[] = [],
): Record<string, ActionSpec> {
  const blocked = new Set(exclude);
  return Object.fromEntries(
    Object.entries(source).filter(
      ([action, spec]) => !blocked.has(action) && predicate(action, spec),
    ),
  );
}

const isBridgeAction = (action: string): boolean => BRIDGE_SMARTSHEET_ACTIONS.has(action);

const APP_DOC_ACTIONS = pickActions(DOC_ACTIONS, (_action, spec) => Boolean(spec.path));
const BOT_DOC_ACTIONS = pickActions(
  DOC_ACTIONS,
  (_action, spec) => Boolean(spec.robot),
  ["add_members", "rules_update"],
);
const APP_SHEET_ACTIONS = pickActions(SHEET_ACTIONS, (_action, spec) => Boolean(spec.path));
const BOT_SHEET_ACTIONS = pickActions(SHEET_ACTIONS, (_action, spec) => Boolean(spec.robot));
const APP_SMARTPAGE_ACTIONS = pickActions(
  SMARTPAGE_ACTIONS,
  (_action, spec) => Boolean(spec.path),
);
const BOT_SMARTPAGE_ACTIONS = pickActions(
  SMARTPAGE_ACTIONS,
  (_action, spec) => Boolean(spec.robot),
);
const APP_SMARTSHEET_ACTIONS: Record<string, ActionSpec> = {
  ...pickActions(SMARTSHEET_ACTIONS, (_action, spec) => Boolean(spec.path)),
  ...pickActions(SMARTSHEET_ACTIONS, (action) => isBridgeAction(action)),
  ...pickActions(
    SMARTSHEET_ACTIONS,
    (action) => action === "webhook_add" || action === "webhook_update",
  ),
};
const BOT_SMARTSHEET_ACTIONS: Record<string, ActionSpec> = {
  ...pickActions(SMARTSHEET_ACTIONS, (_action, spec) => Boolean(spec.robot)),
  ...pickActions(SMARTSHEET_ACTIONS, (action) => isBridgeAction(action)),
  op: SMARTSHEET_ACTIONS.op!,
};
const BOT_PERMISSION_ACTIONS: Record<string, ActionSpec> = {
  add_members: DOC_ACTIONS.add_members!,
  rules_update: DOC_ACTIONS.rules_update!,
};

type CategoryTool = {
  name: string;
  category: string;
  plane: "app" | "robot";
  description: string;
  actions: Record<string, ActionSpec>;
};

const CATEGORY_TOOLS: CategoryTool[] = [
  {
    name: "app-doc",
    category: "DOC",
    plane: "app",
    description:
      "企业微信自建应用「文档」接口：新建、基础信息、正文读写、上传、重命名/删除/分享、收集表。用 action 选择接口，参数放 payload。",
    actions: APP_DOC_ACTIONS,
  },
  {
    name: "app-sheet",
    category: "SHEET",
    plane: "app",
    description:
      "企业微信自建应用「表格」接口：工作表属性、区域数据读取、批量编辑。用 action 选择接口，参数放 payload。",
    actions: APP_SHEET_ACTIONS,
  },
  {
    name: "app-smartpage",
    category: "SMARTPAGE",
    plane: "app",
    description:
      "企业微信自建应用「智能文档」接口：页面树、内容块、内置数据表、发布与导出。用 action 选择接口，参数放 payload。",
    actions: APP_SMARTPAGE_ACTIONS,
  },
  {
    name: "app-smartsheet",
    category: "SMARTSHEET",
    plane: "app",
    description:
      "企业微信自建应用「智能表格」接口：子表/字段/记录/视图读写与 Webhook 写入。子表用 sheet_id 定位。用 action 选择接口，参数放 payload。",
    actions: APP_SMARTSHEET_ACTIONS,
  },
  {
    name: "app-permission",
    category: "DOC_PERMISSION",
    plane: "app",
    description:
      "企业微信自建应用「文档权限」接口：权限查询、成员/加入规则/安全设置，以及智能表格内容权限。用 action 选择接口，参数放 payload。",
    actions: PERMISSION_ACTIONS,
  },
  {
    name: "bot-doc",
    category: "DOC",
    plane: "robot",
    description:
      "企业微信智能机器人「文档」工具（robot-doc MCP）：新建/导入、搜索、正文读写、媒体上传下载。用 action 选择工具，参数放 payload。",
    actions: BOT_DOC_ACTIONS,
  },
  {
    name: "bot-sheet",
    category: "SHEET",
    plane: "robot",
    description:
      "企业微信智能机器人「表格」工具（robot-doc MCP）：新建/导入、表格信息、范围读取、写区域、追加行、子表增删。用 action 选择工具，参数放 payload。",
    actions: BOT_SHEET_ACTIONS,
  },
  {
    name: "bot-smartpage",
    category: "SMARTPAGE",
    plane: "robot",
    description:
      "企业微信智能机器人「智能文档」工具（robot-doc MCP）：新建/导入、页面与内容块读写、附件上传、内置数据表。用 action 选择工具，参数放 payload。",
    actions: BOT_SMARTPAGE_ACTIONS,
  },
  {
    name: "bot-smartsheet",
    category: "SMARTSHEET",
    plane: "robot",
    description:
      "企业微信智能机器人「智能表格」工具（robot-doc MCP）：子表/字段/记录/视图/图表、导入、SQL 查询与上传。子表用 sheet_title 定位。用 action 选择工具，参数放 payload。",
    actions: BOT_SMARTSHEET_ACTIONS,
  },
  {
    name: "bot-permission",
    category: "DOC_PERMISSION",
    plane: "robot",
    description:
      "企业微信智能机器人「文档权限」工具：添加/更新文档协作成员、设置文档加入规则。用 action 选择工具，参数放 payload。",
    actions: BOT_PERMISSION_ACTIONS,
  },
];

export function createDocCategoryTools(
  deps: DocToolDeps,
  bridges: DocToolBridges,
): ToolDefinition[] {
  return CATEGORY_TOOLS.map((tool) => ({
    name: tool.name,
    description: buildDescription(tool.description, tool.actions, tool.category, tool.plane),
    // 按动作细粒度校验 scope，工具本身对任意已认证调用方可见
    inputSchema: {
      type: "object",
      additionalProperties: false,
      properties: {
        action: {
          type: "string",
          enum: Object.keys(tool.actions),
          description: "要执行的接口动作",
        },
        doc_id: { type: "string", description: "文档 ID（与 doc_url 二选一）" },
        docid: { type: "string", description: "doc_id 的别名" },
        doc_url: { type: "string", description: "企微文档链接（doc/sheet/smartpage）" },
        webhook_key: { type: "string", description: "智能表格 Webhook 完整 key" },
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
      const spec = tool.actions[action];
      if (!spec) {
        throw new ServiceError(
          "INVALID_REQUEST",
          `不支持的 action：${action || "(空)"}；可选：${Object.keys(tool.actions).join(" / ")}`,
        );
      }

      const payload = { ...asRecord(args.payload) };
      delete payload.doc_id;
      delete payload.docid;
      delete payload.doc_url;

      const target = resolveTarget(args);
      const docId = target.docId ?? "";
      if (spec.needsDocId && !docId) {
        throw new ServiceError("INVALID_REQUEST", "doc_id 或 doc_url 必填");
      }
      const plane = tool.plane;
      validateRequired(action, spec, payload, args);
      validatePlaneRequired(tool.category, action, plane, payload);
      const scope = resolveScope(tool.category, action, spec, payload);
      requireScopeWithAudit(
        deps.store,
        ctx.auth,
        scope,
        auditAction(plane, tool.category, action),
        resourceOf(docId),
      );
      if (docId) {
        requireResourceAcl(
          deps.store,
          ctx.auth,
          scope,
          docId,
          auditAction(plane, tool.category, action),
          resourceOf(docId),
        );
      }

      const started = Date.now();
      try {
        const result = await runAction(tool.category, action, spec, deps, bridges, {
          payload,
          args,
          docId,
          docUrl: target.docUrl,
          auth: ctx.auth,
          plane,
        });
        recordCreatedResourcesSafe(deps.store, ctx.auth, {
          action,
          payload,
          result,
          plane: plane === "app" ? "app" : "bot",
          category: tool.category,
          corpId: deps.config.corpId,
        });
        deps.store.recordAudit({
          requestId: ctx.auth.requestId,
          caller: ctx.auth.callerId,
          action: auditAction(plane, tool.category, action),
          resource: resourceOf(docId),
          decision: "ALLOW",
          result: "SUCCESS",
          latencyMs: Date.now() - started,
          detail: {
            plane,
            ...(docId ? { docid_masked: maskIdentifier(docId) } : {}),
          },
        });
        return {
          action,
          plane,
          ...(docId ? { doc_id: docId } : {}),
          data: result,
        };
      } catch (err) {
        const error = err instanceof ServiceError ? err : null;
        deps.store.recordAudit({
          requestId: ctx.auth.requestId,
          caller: ctx.auth.callerId,
          action: auditAction(plane, tool.category, action),
          resource: resourceOf(docId),
          decision: "ALLOW",
          result: "FAILURE",
          ...(error ? { errorCode: error.code } : {}),
          latencyMs: Date.now() - started,
        });
        throw err;
      }
    },
  }));
}

function buildDescription(
  base: string,
  actions: Record<string, ActionSpec>,
  category: string,
  plane: "app" | "robot",
): string {
  const lines = Object.entries(actions).map(([action]) => {
    const hint = ACTION_HINTS[`${category}:${action}`] ?? ACTION_HINTS[action] ?? "";
    return `- ${action} [${plane}]${hint ? `：${hint}` : ""}`;
  });
  return `${base}\n\n可选 action：\n${lines.join("\n")}`;
}

function resolveTarget(args: Record<string, unknown>): { docId?: string; docUrl?: string } {
  const docId = args.doc_id ?? args.docid;
  const docUrl = args.doc_url;
  if (docId === undefined && docUrl === undefined) return {};
  const ref = resolveDocReferenceInput({ docId, docUrl });
  return {
    docId: ref.docId,
    ...(typeof docUrl === "string" && docUrl.trim() ? { docUrl: docUrl.trim() } : {}),
  };
}

function validateRequired(
  action: string,
  spec: ActionSpec,
  payload: Record<string, unknown>,
  args: Record<string, unknown>,
): void {
  for (const key of spec.required ?? []) {
    const value = key === "webhook_key" ? args.webhook_key : payload[key];
    if (value === undefined || value === null || value === "") {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 缺少必填参数：${key}`);
    }
  }
  if (action === "webhook_add" || action === "webhook_update") {
    const key = String(args.webhook_key ?? "").trim();
    if (!key) throw new ServiceError("INVALID_REQUEST", "webhook_key 不能为空");
  }
}

/** 自建应用智能表格用 sheet_id 定位子表 */
const APP_NEEDS_SHEET_ID = new Set([
  "get_views",
  "add_view",
  "update_view",
  "delete_views",
  "get_fields",
  "add_fields",
  "update_fields",
  "delete_fields",
  "get_records",
  "add_records",
  "update_records",
  "delete_records",
  "delete_sheet",
]);

/** 智能机器人智能表格用 sheet_title 定位子表 */
const ROBOT_NEEDS_SHEET_TITLE = new Set([
  "get_views",
  "add_view",
  "update_view",
  "delete_views",
  "get_fields",
  "add_fields",
  "update_fields",
  "delete_fields",
  "get_records",
  "add_records",
  "update_records",
  "delete_records",
  "delete_sheet",
  "update_sheet",
]);

function validatePlaneRequired(
  category: string,
  action: string,
  plane: "app" | "robot",
  payload: Record<string, unknown>,
): void {
  if (category !== "SMARTSHEET") return;
  if (plane === "app" && APP_NEEDS_SHEET_ID.has(action) && !payload.sheet_id) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 在 app 平面需要 sheet_id`);
  }
  if (plane === "robot" && ROBOT_NEEDS_SHEET_TITLE.has(action) && !payload.sheet_title) {
    throw new ServiceError("INVALID_REQUEST", `action=${action} 在 robot 平面需要 sheet_title`);
  }
}

function robotDocType(value: unknown): DocType {
  const code = Number(value);
  if (code === 3) return "doc";
  if (code === 4) return "sheet";
  if (code === 10) return "smartsheet";
  if (code === 11) return "smartpage";
  throw new ServiceError("INVALID_REQUEST", "doc_type 必须是 3/4/10/11");
}

async function runAction(
  category: string,
  action: string,
  spec: ActionSpec,
  deps: DocToolDeps,
  bridges: DocToolBridges,
  input: {
    payload: Record<string, unknown>;
    args: Record<string, unknown>;
    docId: string;
    docUrl?: string;
    auth: AuthContext;
    plane: "app" | "robot";
  },
): Promise<unknown> {
  const { payload, args, docId, docUrl, auth, plane } = input;

  // 智能表格 Webhook：不需要 access_token，也没有 docid
  if (spec.webhook) {
    const client = deps.wedocApp;
    if (!client) {
      throw new ServiceError(
        "DOC_UNAVAILABLE",
        "自建应用文档客户端未配置（需要 WECOM_CORP_ID + WECOM_APP_SECRET）",
      );
    }
    const body = { ...payload };
    delete body.webhook_key;
    return client.callWebhook(String(args.webhook_key ?? "").trim(), body);
  }

  // 智能表格桥接动作自行按资源平面选择客户端，优先处理
  if (category === "SMARTSHEET" && BRIDGE_SMARTSHEET_ACTIONS.has(action)) {
    return runSmartSheetBridge(action, bridges, payload, docId, docUrl, auth);
  }

  if (category === "SMARTSHEET" && action === "op") {
    const client = deps.robotSmartSheet;
    if (!client) {
      throw new ServiceError(
        "SMARTSHEET_UNAVAILABLE",
        "op 需要 robot-plane 智能表格客户端；请配置 WECOM_DOC_ROBOT_APIKEY",
      );
    }
    const operation = String(payload.operation ?? "") as SmartSheetOperation;
    const { operation: _operation, args: nested, ...rest } = payload;
    return client.invoke(operation, {
      ...(docId ? { docId } : {}),
      ...(docUrl ? { docUrl } : {}),
      args: { ...rest, ...asRecord(nested) },
    });
  }

  if (plane === "robot") {
    if (spec.robot) return spec.robot(deps, payload, docId, docUrl);
    throw new ServiceError(
      "DOC_UNAVAILABLE",
      `action=${action} 暂未提供 robot 平面实现；可改用 plane=app 或 op`,
    );
  }

  if (!spec.path) {
    throw new ServiceError(
      "DOC_UNAVAILABLE",
      `action=${action} 仅支持 robot 平面；请传 plane=robot 或配置 WECOM_DOC_ROBOT_APIKEY`,
    );
  }

  const client = deps.wedocApp;
  if (!client) {
    throw new ServiceError(
      "DOC_UNAVAILABLE",
      "自建应用文档客户端未配置（需要 WECOM_CORP_ID + WECOM_APP_SECRET）",
    );
  }

  const body: Record<string, unknown> = { ...payload };
  if (spec.needsDocId) body.docid = docId;
  return client.call(spec.path, body);
}

async function runSmartSheetBridge(
  action: string,
  bridges: DocToolBridges,
  payload: Record<string, unknown>,
  docId: string,
  docUrl: string | undefined,
  auth: AuthContext,
): Promise<unknown> {
  const base = {
    docId,
    ...(docUrl ? { docUrl } : {}),
    ...(payload.sheet_title !== undefined ? { sheetTitle: payload.sheet_title } : {}),
    ...(payload.field_titles !== undefined ? { fieldTitles: payload.field_titles } : {}),
    ...(payload.filter !== undefined ? { filter: payload.filter } : {}),
    ...(payload.sort !== undefined ? { sort: payload.sort } : {}),
    ...(payload.limit !== undefined ? { limit: payload.limit } : {}),
    ...(payload.cursor !== undefined ? { cursor: payload.cursor } : {}),
    ...(payload.record_id !== undefined ? { recordId: payload.record_id } : {}),
    ...(payload.values !== undefined ? { values: payload.values } : {}),
    ...(payload.items !== undefined ? { items: payload.items } : {}),
    ...(payload.idempotency_key !== undefined
      ? { idempotencyKey: payload.idempotency_key }
      : {}),
  };
  if (action === "query_records") return bridges.querySmartSheet(base, { auth });
  if (action === "upsert_record") return bridges.upsertSmartSheet(base, { auth });
  if (action === "describe") return bridges.describeSmartSheet(base, { auth });
  if (action === "batch_upsert") return bridges.batchUpsertSmartSheet(base, { auth });
  if (action === "op") {
    // op 由 runAction 的 robot 分支处理不到这里；保留兜底
    throw new ServiceError("INVALID_REQUEST", "op 需要 robot-plane 智能表格客户端");
  }
  throw new ServiceError("DOC_UNAVAILABLE", `action=${action} 未配置实现`);
}

function resolveScope(
  category: string,
  action: string,
  spec: ActionSpec,
  payload: Record<string, unknown>,
): string {
  if (category === "SMARTSHEET" && action === "op") {
    return smartSheetScopeOf(String(payload.operation ?? "") as SmartSheetOperation);
  }
  return spec.scope;
}

function auditAction(plane: "app" | "robot", category: string, action: string): string {
  return `${plane}_${category}_${action}`.toUpperCase().slice(0, 64);
}

function resourceOf(docId: string): string {
  return docId ? `doc:${maskIdentifier(docId)}` : "doc:unknown";
}

/** robot-doc 正文返回前统一脱敏、黑名单替换与字节截断（与 REST /v1/docs/read 口径一致） */
function sanitizeDocResult(deps: DocToolDeps, result: DocReadResult): DocReadResult {
  const sanitize = (text: string): string => {
    const masked = maskSensitiveText(text);
    const redacted = redactTerms(masked.text, deps.config.docRedactTerms ?? []);
    return truncateByBytes(redacted.text, 256 * 1024).text;
  };
  return {
    ...result,
    content: sanitize(result.content ?? ""),
    ...(result.pages
      ? {
          pages: result.pages.map((page) => ({
            ...page,
            ...(page.content !== undefined ? { content: sanitize(page.content) } : {}),
          })),
        }
      : {}),
  };
}

function requireDocClient(deps: DocToolDeps): DocClient {
  if (!deps.doc) {
    throw new ServiceError(
      "DOC_UNAVAILABLE",
      "该 action 需要智能机器人文档客户端；请配置 WECOM_DOC_ROBOT_APIKEY",
    );
  }
  return deps.doc;
}

function robotUnavailable(method: string): ServiceError {
  return new ServiceError(
    "DOC_UNAVAILABLE",
    `当前文档客户端未实现 ${method}；请配置 WECOM_DOC_ROBOT_APIKEY`,
  );
}

function toSearchInput(payload: Record<string, unknown>): DocSearchInput {
  const keywords = Array.isArray(payload.keywords)
    ? payload.keywords.map((item) => String(item))
    : [String(payload.keywords ?? "")];
  return {
    keywords: keywords.filter(Boolean),
    ...(payload.limit !== undefined ? { limit: Number(payload.limit) } : {}),
    ...(payload.cursor !== undefined ? { cursor: String(payload.cursor) } : {}),
    ...(payload.doc_types !== undefined ? { docTypes: payload.doc_types as string[] } : {}),
    ...(payload.search_scope !== undefined
      ? { searchScope: payload.search_scope as DocSearchInput["searchScope"] }
      : {}),
    ...(payload.creator_userids !== undefined
      ? { creators: payload.creator_userids as string[] }
      : {}),
    ...(payload.visitor_userids !== undefined
      ? { visitors: payload.visitor_userids as string[] }
      : {}),
    ...(payload.created_after !== undefined
      ? { createdAfter: String(payload.created_after) }
      : {}),
    ...(payload.created_before !== undefined
      ? { createdBefore: String(payload.created_before) }
      : {}),
    ...(payload.opened_after !== undefined
      ? { openedAfter: String(payload.opened_after) }
      : {}),
    ...(payload.opened_before !== undefined
      ? { openedBefore: String(payload.opened_before) }
      : {}),
    ...(payload.sort_by !== undefined
      ? { sortBy: payload.sort_by as DocSearchInput["sortBy"] }
      : {}),
  };
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

/** 供测试与外部引用：每个工具的动作清单 */
export function listDocToolActions(): Record<string, string[]> {
  return Object.fromEntries(
    CATEGORY_TOOLS.map((tool) => [tool.name, Object.keys(tool.actions)]),
  );
}

/** 计算动作 scope：智能表格 op 按具体操作判断读写 */
export function scopeOfAction(toolName: string, action: string): string | undefined {
  const tool = CATEGORY_TOOLS.find((item) => item.name === toolName);
  return tool?.actions[action]?.scope;
}

export type { SmartSheetOperation };
