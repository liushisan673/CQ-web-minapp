import type {
  DocBlockMethod,
  DocBlockUpdateInput,
  DocBlockUpdateResult,
  DocClient,
  DocCreateInput,
  DocCreateResult,
  DocDatabasesInput,
  DocDatabasesResult,
  DocEditInput,
  DocEditResult,
  DocImportInput,
  DocImportResult,
  DocPage,
  DocPageStructureInput,
  DocPageStructureOperation,
  DocPageStructureResult,
  DocReadInput,
  DocReadResult,
  DocSearchInput,
  DocSearchItem,
  DocSearchResult,
  DocShareInput,
  DocShareResult,
  DocType,
  DocUploadInput,
  DocUploadResult,
} from "./doc.js";
import { ServiceError } from "./errors.js";

/**
 * 基于企微「智能文档机器人」（robot-doc）MCP 后端的文档读取实现。
 *
 * 自建应用的 wedoc 接口只提供新建/管理，不提供正文读取；正文读取走
 * robot-doc 的 `get_doc_content` 工具。协议要点（robot-doc 为无状态
 * Streamable HTTP MCP）：
 * - POST <baseUrl>?apikey=<KEY>，JSON-RPC 2.0
 * - 响应可能是纯 JSON，也可能是 SSE（`data: {...}`）
 * - 业务数据在 result.content[0].text，通常是 JSON 字符串
 * - 长文档首次返回 task_id，需要带 task_id 轮询直到 task_done=true
 *
 * 该实现只在配置了 apikey 时注入；未配置时由 main.ts 注入 unavailable 实现。
 */

const DEFAULT_BASE_URL = "https://qyapi.weixin.qq.com/mcp/v2/bot/doc";
const DEFAULT_TIMEOUT_MS = 30_000;
const DEFAULT_POLL_INTERVAL_MS = 1200;
const DEFAULT_MAX_POLLS = 20;
/** 与 v2 MCP 的 content_type 枚举对齐：markdown */
const CONTENT_TYPE_MARKDOWN = "markdown";
/** 智能文档逐页取正文的页数上限，避免超大文档触发过多 MCP 调用 */
const MAX_SMARTPAGE_DETAIL_PAGES = 20;
const MAX_ERROR_TEXT = 256;

const BLOCK_METHODS: DocBlockMethod[] = [
  "insertBefore",
  "insertAfter",
  "prepend",
  "append",
  "replace",
  "delete",
];

const PAGE_STRUCTURE_LABELS: Record<DocPageStructureOperation, string> = {
  create_page: "新建智能文档页面",
  delete_page: "删除智能文档页面",
  rename_page: "重命名智能文档页面",
  move_page: "移动智能文档页面",
  update_page_layout: "修改智能文档页面布局",
};

const PAGE_LAYOUTS = ["default", "full_width", "paper"] as const;

/** 导入任务完成态：命中其一即视为可解析结果 */
const IMPORT_SUCCESS_STATUS = /^(success|succeed|succeeded|done|finished|completed?|ok)$/i;

export type HttpDocClientOptions = {
  apiKey: string;
  baseUrl?: string;
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
  pollIntervalMs?: number;
  maxPolls?: number;
  sleepImpl?: (ms: number) => Promise<void>;
};

export function createHttpDocClient(options: HttpDocClientOptions): DocClient {
  const apiKey = options.apiKey?.trim();
  if (!apiKey) {
    throw new Error("文档客户端需要 robot-doc apikey，请配置 WECOM_DOC_ROBOT_APIKEY");
  }
  return new HttpDocClient({ ...options, apiKey });
}

type JsonRpcEnvelope = {
  jsonrpc?: string;
  id?: number;
  result?: {
    content?: { type?: string; text?: string }[];
    isError?: boolean;
    [key: string]: unknown;
  };
  error?: { code?: number | string; message?: string; data?: unknown };
};

type DocPayload = Record<string, unknown> | string;

class HttpDocClient implements DocClient {
  private readonly apiKey: string;
  private readonly baseUrl: string;
  private readonly fetchImpl: typeof fetch;
  private readonly timeoutMs: number;
  private readonly pollIntervalMs: number;
  private readonly maxPolls: number;
  private readonly sleep: (ms: number) => Promise<void>;
  private rpcId = 0;

  constructor(options: HttpDocClientOptions & { apiKey: string }) {
    this.apiKey = options.apiKey;
    this.baseUrl = (options.baseUrl ?? DEFAULT_BASE_URL).replace(/\/+$/, "");
    this.fetchImpl = options.fetchImpl ?? fetch;
    this.timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
    this.pollIntervalMs = options.pollIntervalMs ?? DEFAULT_POLL_INTERVAL_MS;
    this.maxPolls = options.maxPolls ?? DEFAULT_MAX_POLLS;
    this.sleep =
      options.sleepImpl ?? ((ms) => new Promise((resolve) => setTimeout(resolve, ms)));
  }

  async readDoc(input: DocReadInput): Promise<DocReadResult> {
    const docId = input.docId.trim();
    if (!docId) {
      throw new ServiceError("INVALID_REQUEST", "doc_id 不能为空");
    }

    // 智能文档（smartpage）不在 doc_contents 支持范围，走独立工具
    if (isSmartpage(docId)) {
      return this.readSmartpage(docId);
    }

    // v2 MCP 为异步任务：先 submit 拿 taskid，再轮询 query 取正文
    const taskId = await this.submitContent(docId);
    for (let poll = 0; ; poll += 1) {
      const payload = await this.queryContent(taskId);
      const errcode = typeof payload.errcode === "number" ? payload.errcode : 0;
      if (errcode !== 0) {
        throw mapUpstreamError(errcode, typeof payload.errmsg === "string" ? payload.errmsg : undefined);
      }
      if (typeof payload.content === "string" && payload.content.length > 0) {
        return toDocResult(docId, payload);
      }
      if (poll >= this.maxPolls) {
        throw new ServiceError("WECOM_API_ERROR", `文档内容生成超时（已轮询 ${poll + 1} 次）`);
      }
      await this.sleep(this.pollIntervalMs);
    }
  }

  private async submitContent(docId: string): Promise<string> {
    const payload = await this.callTool(
      "doc_contents_get_submit",
      { docid: docId, content_type: CONTENT_TYPE_MARKDOWN },
      "提交文档读取任务",
    );
    const taskId = String(payload.taskid ?? payload.task_id ?? "").trim();
    if (!taskId) {
      throw new ServiceError("WECOM_API_ERROR", "robot-doc 未返回 taskid，无法轮询文档内容");
    }
    return taskId;
  }

  private async queryContent(taskId: string): Promise<Record<string, unknown>> {
    return this.callTool("doc_contents_get_query", { taskid: taskId }, "查询文档读取任务");
  }

  /**
   * 智能文档（smartpage）：pages 列表 → 按 page_id 取正文，
   * 正文位于 pages[].content_file_inner（content_type=markdown）。
   * 读取结果必须带 page_id，否则后续 append/overwrite 无法定位页面。
   */
  private async readSmartpage(docId: string): Promise<DocReadResult> {
    const meta = await this.callTool(
      "smartpage_pages_get",
      { docid: docId, content_type: CONTENT_TYPE_MARKDOWN },
      "读取智能文档页面结构",
    );
    const rawPages = Array.isArray(meta.pages) ? (meta.pages as Record<string, unknown>[]) : [];
    if (rawPages.length === 0) {
      throw new ServiceError("INVALID_REQUEST", "智能文档没有可读页面（或无权限）");
    }
    const pages: DocPage[] = rawPages.map(toDocPage).filter((page) => page.pageId);
    let content = rawPages.map(stringifyPageContent).filter(Boolean).join("\n\n");

    // 智能文档首屏常是「标题页」（没有正文），正文在后续页面；
    // 因此按页面顺序逐页取详情，直到拿到正文为止。
    if (!content) {
      for (const page of pages.slice(0, MAX_SMARTPAGE_DETAIL_PAGES)) {
        const pageId = page.pageId;
        if (!pageId) continue;
        const detail = await this.callTool(
          "smartpage_pages_get",
          { docid: docId, page_id: pageId, content_type: CONTENT_TYPE_MARKDOWN },
          "读取智能文档页面正文",
        );
        const detailPages = Array.isArray(detail.pages)
          ? (detail.pages as Record<string, unknown>[])
          : [];
        for (const item of detailPages) {
          const normalized = toDocPage(item);
          if (!normalized.pageId) continue;
          const index = pages.findIndex((entry) => entry.pageId === normalized.pageId);
          if (index >= 0) pages[index] = { ...pages[index], ...normalized };
          else pages.push(normalized);
        }
        content = detailPages.map(stringifyPageContent).filter(Boolean).join("\n\n");
        if (content) break;
      }
    }
    if (!content) {
      throw new ServiceError("WECOM_API_ERROR", "智能文档未返回正文");
    }
    const title = typeof meta.doc_title === "string" ? meta.doc_title : "";
    const url = firstString(meta, ["url", "doc_url"]);
    // page_id 指向有正文的页面，便于后续 append/overwrite 直接复用
    const contentPageId = pages.find((page) => page.content?.trim())?.pageId;
    const pageId = contentPageId ?? pages[0]?.pageId;
    return {
      docId,
      title,
      content,
      contentType: "markdown",
      ...(pageId ? { pageId } : {}),
      ...(pages.length > 0 ? { pages } : {}),
      ...(url ? { url } : {}),
    };
  }

  async createDoc(input: DocCreateInput): Promise<DocCreateResult> {
    const name = input.name.trim();
    if (!name) throw new ServiceError("INVALID_REQUEST", "文档名称不能为空");
    const contentType = input.contentType ?? (input.docType === "smartpage" ? "markdown" : "text");
    const content = input.content ?? "";

    if (input.docType === "smartsheet") {
      const payload = await this.callTool(
        "smartsheet_create",
        {
          name,
          content,
          content_type: contentType,
          ...(input.sheetTitle ? { sheet_title: input.sheetTitle } : {}),
          ...(Array.isArray(input.fields) ? { fields: input.fields } : {}),
        },
        "新建智能表格",
      );
      return toCreateResult(payload, input.docType, name);
    }

    if (input.docType === "smartpage") {
      const payload = await this.callTool("smartpage_create", { name }, "新建智能文档");
      const created = toCreateResult(payload, "smartpage", name);
      if (!content.trim()) return created;
      const pages = created.pages ?? (await this.readSmartpage(created.docId)).pages ?? [];
      const pageId = created.pageId ?? pages[0]?.pageId;
      if (!pageId) {
        throw new ServiceError("WECOM_API_ERROR", "智能文档创建后未返回 page_id，无法写入初始内容");
      }
      await this.callTool(
        "smartpage_pages_append",
        {
          docid: created.docId,
          page_id: pageId,
          content: smartpageContent(content, "markdown"),
          content_type: "markdown",
        },
        "写入智能文档初始内容",
      );
      return { ...created, pageId, ...(pages.length > 0 ? { pages } : {}) };
    }

    const payload = await this.callTool(
      "doc_create",
      {
        doc_name: name,
        doc_type: input.docType,
        content,
        ...(input.contentType ? { content_type: input.contentType } : {}),
        ...(input.sheetTitle ? { sheet_title: input.sheetTitle } : {}),
        ...(Array.isArray(input.fields) ? { fields: input.fields } : {}),
      },
      "新建文档",
    );
    return toCreateResult(payload, input.docType, name);
  }

  async editDoc(input: DocEditInput): Promise<DocEditResult> {
    const docId = input.docId.trim();
    if (!docId) throw new ServiceError("INVALID_REQUEST", "doc_id 不能为空");

    if (input.target === "doc") {
      if (input.operation === "append") {
        await this.callTool("doc_contents_append", { docid: docId, content: input.content ?? "" }, "追加文档内容");
      } else if (input.operation === "overwrite") {
        await this.callTool(
          "doc_contents_overwrite",
          {
            docid: docId,
            content: input.content ?? "",
            ...(input.contentType ? { content_type: input.contentType } : {}),
          },
          "覆盖文档内容",
        );
      } else {
        throw new ServiceError("INVALID_REQUEST", "Word 文档只支持 append / overwrite");
      }
      return { docId, updated: true, operation: input.operation };
    }

    if (input.target === "smartpage") {
      const pageId = input.pageId?.trim();
      if (!pageId) {
        throw new ServiceError("INVALID_REQUEST", "编辑智能文档必须提供 page_id；先调用 bot-smartpage 的 read_pages 获取 pages");
      }
      if (input.operation !== "append" && input.operation !== "overwrite") {
        throw new ServiceError("INVALID_REQUEST", "智能文档只支持 append / overwrite");
      }
      const tool = input.operation === "append" ? "smartpage_pages_append" : "smartpage_pages_overwrite";
      const contentType = input.contentType ?? "markdown";
      await this.callTool(
        tool,
        {
          docid: docId,
          page_id: pageId,
          content: smartpageContent(input.content ?? "", contentType),
          content_type: contentType,
          ...(input.operation === "overwrite" && input.version ? { version: input.version } : {}),
        },
        input.operation === "append" ? "追加智能文档内容" : "覆盖智能文档页面",
      );
      return { docId, pageId, updated: true, operation: input.operation };
    }

    const sheetId = input.sheetId?.trim();
    if (!sheetId) {
      throw new ServiceError("INVALID_REQUEST", "编辑在线表格必须提供 sheet_id");
    }
    if (input.operation === "range_update") {
      if (!input.gridData || typeof input.gridData !== "object") {
        throw new ServiceError("INVALID_REQUEST", "range_update 必须提供 grid_data");
      }
      await this.callTool(
        "sheet_contents_update",
        { docid: docId, sheet_id: sheetId, grid_data: input.gridData },
        "更新在线表格区域",
      );
    } else if (input.operation === "row_append") {
      if (!input.row || typeof input.row !== "object") {
        throw new ServiceError("INVALID_REQUEST", "row_append 必须提供 row");
      }
      await this.callTool(
        "sheet_rows_append",
        { docid: docId, sheet_id: sheetId, row: input.row },
        "追加在线表格行",
      );
    } else {
      throw new ServiceError("INVALID_REQUEST", "在线表格只支持 range_update / row_append");
    }
    return { docId, updated: true, operation: input.operation };
  }

  /**
   * 智能文档导入：smartpage_import_submit 拿 taskid → smartpage_import_query 轮询。
   * 提交接口同步返回 docid 时直接当结果；否则按 maxPolls 轮询直到任务完成。
   */
  async importDoc(input: DocImportInput): Promise<DocImportResult> {
    const name = requireValue(input.name, "智能文档名称");
    const filePath = typeof input.filePath === "string" ? input.filePath.trim() : "";
    const content = input.content ?? "";
    if (!filePath && !content.trim()) {
      throw new ServiceError("INVALID_REQUEST", "content 与 file_path 至少提供一个");
    }
    const submitted = await this.callTool(
      "smartpage_import_submit",
      {
        name,
        content_type: input.contentType ?? CONTENT_TYPE_MARKDOWN,
        ...(filePath ? { file_path: filePath } : { content }),
      },
      "提交智能文档导入任务",
    );
    const taskId = String(submitted.taskid ?? submitted.task_id ?? "").trim();
    if (!taskId) return toImportResult(submitted, name);

    for (let poll = 0; ; poll += 1) {
      const payload = await this.callTool(
        "smartpage_import_query",
        { taskid: taskId },
        "查询智能文档导入任务",
      );
      if (isImportTaskDone(payload)) return toImportResult(payload, name, taskId);
      if (poll >= this.maxPolls) {
        throw new ServiceError("WECOM_API_ERROR", `智能文档导入超时（已轮询 ${poll + 1} 次）`);
      }
      await this.sleep(this.pollIntervalMs);
    }
  }

  /** 页面树结构操作：五种操作互斥，单次只传一种 */
  async updatePages(input: DocPageStructureInput): Promise<DocPageStructureResult> {
    const docId = requireValue(input.docId, "doc_id");
    const candidates: [DocPageStructureOperation, unknown][] = [
      ["create_page", input.createPage],
      ["delete_page", input.deletePage],
      ["rename_page", input.renamePage],
      ["move_page", input.movePage],
      ["update_page_layout", input.updatePageLayout],
    ];
    const picked = candidates.filter(([, value]) => value !== undefined);
    if (picked.length !== 1) {
      throw new ServiceError(
        "INVALID_REQUEST",
        "每次只能传一种页面结构操作（create_page / delete_page / rename_page / move_page / update_page_layout）",
      );
    }
    const [operation, raw] = picked[0]!;
    const payload = await this.callTool(
      "smartpage_pages_update",
      { docid: docId, [operation]: buildPageStructureArgs(operation, raw) },
      PAGE_STRUCTURE_LABELS[operation],
    );
    const pageId = firstString(payload, ["page_id", "pageId"]);
    const pageUrl = firstString(payload, ["page_url", "pageUrl", "url"]);
    const pageTitle = firstString(payload, ["page_title", "pageTitle", "title"]);
    return {
      docId,
      operation,
      ...(pageId ? { pageId } : {}),
      ...(pageUrl ? { pageUrl } : {}),
      ...(pageTitle ? { pageTitle } : {}),
    };
  }

  /** block 级编辑：method 决定必填项，与 smartpage_blocks_update 对齐 */
  async updateBlocks(input: DocBlockUpdateInput): Promise<DocBlockUpdateResult> {
    const docId = requireValue(input.docId, "doc_id");
    const pageId = requireValue(input.pageId, "page_id");
    const method = input.method;
    if (!BLOCK_METHODS.includes(method)) {
      throw new ServiceError("INVALID_REQUEST", `method 必须是 ${BLOCK_METHODS.join(" / ")}`);
    }
    const args: Record<string, unknown> = { docid: docId, page_id: pageId, method };
    if (method === "delete") {
      const blockIds = Array.isArray(input.blockIds)
        ? input.blockIds.map((id) => String(id).trim()).filter(Boolean)
        : [];
      if (blockIds.length === 0) {
        throw new ServiceError("INVALID_REQUEST", "method=delete 必须提供 block_ids");
      }
      args.block_ids = blockIds;
    } else {
      const mdx = typeof input.mdx === "string" ? input.mdx : "";
      if (!mdx.trim()) {
        throw new ServiceError("INVALID_REQUEST", `method=${method} 必须提供 mdx`);
      }
      args.mdx = mdx;
    }
    if (method === "insertBefore" || method === "insertAfter" || method === "replace") {
      args.block_id = requireValue(input.blockId, "block_id");
    }

    const payload = await this.callTool("smartpage_blocks_update", args, "编辑智能文档 block");
    const blockId = firstString(payload, ["block_id", "blockId"]);
    const newBlockId = firstString(payload, ["new_block_id", "newBlockId"]);
    return {
      docId,
      pageId,
      status: firstString(payload, ["status", "state"]) ?? "success",
      ...(blockId ? { blockId } : {}),
      ...(newBlockId ? { newBlockId } : {}),
      ...(stringArray(payload.inserted_block_ids).length > 0
        ? { insertedBlockIds: stringArray(payload.inserted_block_ids) }
        : {}),
      ...(stringArray(payload.deleted_block_ids).length > 0
        ? { deletedBlockIds: stringArray(payload.deleted_block_ids) }
        : {}),
    };
  }

  /** 上传图片 / 文件到文档空间，拿回可直接插入文档的 URL */
  async uploadDocFile(input: DocUploadInput): Promise<DocUploadResult> {
    const docId = requireValue(input.docId, "doc_id");
    const filePath = typeof input.filePath === "string" ? input.filePath.trim() : "";
    const mediaId = typeof input.mediaId === "string" ? input.mediaId.trim() : "";
    if (!filePath && !mediaId) {
      throw new ServiceError("INVALID_REQUEST", "file_path 与 media_id 至少提供一个");
    }
    const label = input.kind === "image" ? "上传图片到文档空间" : "上传文件到文档空间";
    const payload = await this.callTool(
      input.kind === "image" ? "smartpage_images_upload" : "smartpage_files_upload",
      { docid: docId, ...(filePath ? { file_path: filePath } : { media_id: mediaId }) },
      label,
    );
    const url = firstString(payload, ["url", "file_url", "image_url"]);
    if (!url) throw new ServiceError("WECOM_API_ERROR", `${label}：未返回 url`);
    return { docId, url };
  }

  /** 读取智能文档内置数据表（拿到表 ID 后由 smartsheet 能力继续操作） */
  async getDocDatabases(input: DocDatabasesInput): Promise<DocDatabasesResult> {
    const docId = requireValue(input.docId, "doc_id");
    const tableName = typeof input.tableName === "string" ? input.tableName.trim() : "";
    const payload = await this.callTool(
      "smartpage_databases_get",
      { docid: docId, ...(tableName ? { table_name: tableName } : {}) },
      "读取智能文档数据表",
    );
    const info =
      payload.database_info && typeof payload.database_info === "object"
        ? (payload.database_info as Record<string, unknown>)
        : unwrapPayload(payload);
    const databaseId = firstString(info, ["id", "database_id", "databaseId"]);
    const tables = firstArray(info, ["tables"])
      .map((table) => {
        const id = firstString(table, ["id", "table_id", "tableId"]) ?? "";
        const name = firstString(table, ["name", "table_name"]);
        return { id, ...(name ? { name } : {}) };
      })
      .filter((table) => table.id);
    return { docId, ...(databaseId ? { databaseId } : {}), tables };
  }

  /** 其它官方机器人文档工具：参数原样透传，仅做协议层处理 */
  async invoke(toolName: string, args: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.callTool(toolName, args, `调用 ${toolName}`);
  }

  async shareDoc(input: DocShareInput): Promise<DocShareResult> {
    const docId = input.docId.trim();
    if (!docId) throw new ServiceError("INVALID_REQUEST", "doc_id 不能为空");
    const members = input.members.filter((member) => member.userid?.trim());
    if (members.length === 0) {
      throw new ServiceError("INVALID_REQUEST", "members 不能为空");
    }
    await this.callTool(
      "doc_members_update",
      {
        docid: docId,
        add_member_list: {
          items: members.map((member) => ({
            userid: member.userid.trim(),
            user_auth: member.permission ?? "read",
            user_type: member.userType ?? "user",
          })),
        },
      },
      "添加文档协作者",
    );
    return { docId, added: members.length };
  }

  async searchDocs(input: DocSearchInput): Promise<DocSearchResult> {
    const keywords = input.keywords.map((item) => item.trim()).filter(Boolean);
    if (keywords.length === 0) {
      throw new ServiceError("INVALID_REQUEST", "keywords 不能为空");
    }
    const payload = await this.callTool(
      "doc_search",
      {
        keywords,
        ...(input.limit ? { limit: input.limit } : {}),
        ...(input.cursor ? { cursor: input.cursor } : {}),
        ...(input.docTypes ? { doc_types: input.docTypes } : {}),
        ...(input.searchScope ? { search_scope: input.searchScope } : {}),
        ...(input.creators?.length ? { creator_userids: input.creators } : {}),
        ...(input.visitors?.length ? { visitor_userids: input.visitors } : {}),
        ...(input.createdAfter ? { created_after: input.createdAfter } : {}),
        ...(input.createdBefore ? { created_before: input.createdBefore } : {}),
        ...(input.openedAfter ? { opened_after: input.openedAfter } : {}),
        ...(input.openedBefore ? { opened_before: input.openedBefore } : {}),
        ...(input.sortBy ? { sort_by: input.sortBy } : {}),
      },
      "搜索文档",
    );
    const rawItems = firstArray(payload, ["items", "docs", "list", "results", "records"]);
    const items = rawItems
      .map(toDocSearchItem)
      .filter((item): item is NonNullable<typeof item> => Boolean(item));
    const nextCursor = firstString(payload, ["next_cursor", "nextCursor", "cursor", "next"]);
    return { items, ...(nextCursor ? { nextCursor } : {}) };
  }

  private async callTool(
    name: string,
    args: Record<string, unknown>,
    label: string,
  ): Promise<Record<string, unknown>> {
    const result = await this.rpc("tools/call", { name, arguments: args });
    const payload = parseToolPayload(result, label);
    const errcode = typeof payload.errcode === "number" ? payload.errcode : 0;
    if (errcode !== 0) {
      throw mapUpstreamError(errcode, typeof payload.errmsg === "string" ? payload.errmsg : undefined);
    }
    return payload;
  }

  private async rpc(method: string, params: Record<string, unknown>): Promise<NonNullable<JsonRpcEnvelope["result"]>> {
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
        body: JSON.stringify({ jsonrpc: "2.0", id: this.rpcId, method, params }),
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      throw new ServiceError("WECOM_API_ERROR", `请求 robot-doc 失败：${message}`);
    }

    if (response.status === 401 || response.status === 403) {
      throw new ServiceError("FORBIDDEN_RESOURCE", "robot-doc apikey 无效或无文档读取权限");
    }
    if (!response.ok) {
      throw new ServiceError("WECOM_API_ERROR", `robot-doc 返回 HTTP ${response.status}`);
    }

    let envelope: JsonRpcEnvelope;
    try {
      envelope = parseRpcBody(await response.text());
    } catch {
      throw new ServiceError("WECOM_API_ERROR", "robot-doc 返回非 JSON 响应");
    }
    if (envelope.error) {
      throw mapUpstreamError(envelope.error.code, envelope.error.message);
    }
    if (!envelope.result) {
      throw new ServiceError("WECOM_API_ERROR", "robot-doc 响应缺少 result");
    }
    return envelope.result;
  }
}

/** 兼容纯 JSON 与 SSE（data: 行拼接）两种响应帧 */
function parseRpcBody(raw: string): JsonRpcEnvelope {
  const text = raw.trim();
  if (text.startsWith("event:") || text.startsWith("data:") || text.includes("\ndata:")) {
    const chunks: string[] = [];
    for (const line of text.split(/\r?\n/)) {
      const trimmed = line.trim();
      if (trimmed.startsWith("data:")) chunks.push(trimmed.slice("data:".length).trim());
    }
    if (chunks.length > 0) return JSON.parse(chunks.join("")) as JsonRpcEnvelope;
  }
  return JSON.parse(text) as JsonRpcEnvelope;
}

/** 智能文档：纯 ID 形如 a1_xxx，或链接含 /smartpage/ */
function isSmartpage(value: string): boolean {
  return /^a1_[A-Za-z0-9_-]+$/.test(value) || /doc\.weixin\.qq\.com\/smartpage\//i.test(value);
}

/**
 * 智能文档页面内容按格式包装。
 * 实测 smartpage_pages_append/overwrite 的 content 必须是对象：
 * 字符串会返回 10003 "'content' 类型不匹配，应为对象"。
 */
function smartpageContent(content: string, contentType: string): Record<string, string> {
  return contentType === "text" ? { text: content } : { markdown: content };
}

function requireValue(value: unknown, label: string): string {
  const text = typeof value === "string" ? value.trim() : "";
  if (!text) throw new ServiceError("INVALID_REQUEST", `${label} 不能为空`);
  return text;
}

function optionalText(value: unknown): string | undefined {
  const text = typeof value === "string" ? value.trim() : "";
  return text || undefined;
}

function optionalIndex(value: unknown): number | undefined {
  if (value === undefined || value === null || value === "") return undefined;
  const num = Number(value);
  if (!Number.isInteger(num) || num < 0) {
    throw new ServiceError("INVALID_REQUEST", "index 必须是非负整数");
  }
  return num;
}

function stringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.map((item) => String(item).trim()).filter(Boolean);
}

/** 把页面结构操作转成 smartpage_pages_update 的 snake_case 入参 */
function buildPageStructureArgs(
  operation: DocPageStructureOperation,
  raw: unknown,
): Record<string, unknown> {
  const value = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  switch (operation) {
    case "create_page": {
      const parentPageId = optionalText(value.parentPageId);
      const index = optionalIndex(value.index);
      return {
        page_name: requireValue(value.pageName, "create_page.page_name"),
        ...(parentPageId ? { parent_page_id: parentPageId } : {}),
        ...(index !== undefined ? { index } : {}),
      };
    }
    case "delete_page":
      return { page_id: requireValue(value.pageId, "delete_page.page_id") };
    case "rename_page":
      return {
        page_id: requireValue(value.pageId, "rename_page.page_id"),
        new_name: requireValue(value.newName, "rename_page.new_name"),
      };
    case "move_page": {
      const parentPageId = optionalText(value.newParentPageId);
      const index = optionalIndex(value.index);
      return {
        page_id: requireValue(value.pageId, "move_page.page_id"),
        ...(parentPageId ? { new_parent_page_id: parentPageId } : {}),
        ...(index !== undefined ? { index } : {}),
      };
    }
    case "update_page_layout": {
      const layout = String(value.layout ?? "").trim();
      if (!PAGE_LAYOUTS.includes(layout as (typeof PAGE_LAYOUTS)[number])) {
        throw new ServiceError("INVALID_REQUEST", `layout 必须是 ${PAGE_LAYOUTS.join(" / ")}`);
      }
      return {
        page_id: requireValue(value.pageId, "update_page_layout.page_id"),
        layout,
      };
    }
  }
}

/** 导入任务是否已完成：显式完成标记 / 已返回 docid 或 url / 成功态 status */
function isImportTaskDone(payload: Record<string, unknown>): boolean {
  if (payload.task_done === true || payload.done === true || payload.finished === true) return true;
  if (firstString(payload, ["docid", "doc_id", "docId", "url", "doc_url"])) return true;
  const status = firstString(payload, ["status", "state", "task_status"]);
  return status ? IMPORT_SUCCESS_STATUS.test(status) : false;
}

function toImportResult(
  rawPayload: Record<string, unknown>,
  fallbackTitle: string,
  taskId?: string,
): DocImportResult {
  const payload = unwrapPayload(rawPayload);
  const docId = firstString(payload, ["docid", "doc_id", "docId", "id"]);
  if (!docId) {
    throw new ServiceError("WECOM_API_ERROR", "智能文档导入完成但未返回 docid");
  }
  const title = firstString(payload, ["doc_title", "title", "name"]) ?? fallbackTitle;
  const url = firstString(payload, ["url", "doc_url"]);
  return {
    docId,
    title,
    ...(url ? { url } : {}),
    ...(taskId ? { taskId } : {}),
  };
}

function firstString(
  record: Record<string, unknown>,
  keys: string[],
): string | undefined {
  for (const key of keys) {
    const value = record[key];
    if (typeof value === "string" && value.trim()) return value.trim();
    if (typeof value === "number") return String(value);
  }
  return undefined;
}

function firstArray(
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
  return [];
}

function unwrapPayload(payload: Record<string, unknown>): Record<string, unknown> {
  for (const key of ["data", "result", "doc"]) {
    const value = payload[key];
    if (value && typeof value === "object" && !Array.isArray(value)) {
      return { ...payload, ...(value as Record<string, unknown>) };
    }
  }
  return payload;
}

/** 从 smartpage 页面对象中取页面 ID / 标题 / 正文 */
function toDocPage(page: Record<string, unknown>): DocPage {
  const pageId = firstString(page, ["page_id", "pageId", "id"]) ?? "";
  const title = firstString(page, ["page_name", "title", "name"]);
  const content = stringifyPageContent(page) || undefined;
  return {
    pageId,
    ...(title ? { title } : {}),
    ...(content ? { content } : {}),
  };
}

function toCreateResult(
  rawPayload: Record<string, unknown>,
  docType: DocCreateInput["docType"],
  fallbackTitle: string,
): DocCreateResult {
  const payload = unwrapPayload(rawPayload);
  const docId = firstString(payload, ["docid", "doc_id", "docId", "id"]);
  if (!docId) {
    throw new ServiceError("WECOM_API_ERROR", "robot-doc 未返回 docid");
  }
  const title = firstString(payload, ["title", "name", "doc_name"]) ?? fallbackTitle;
  const url = firstString(payload, ["url", "doc_url", "docUrl"]);
  const rawPages = firstArray(payload, ["pages"]);
  const pages = rawPages.map(toDocPage).filter((page) => page.pageId);
  const pageId = firstString(payload, ["page_id", "pageId"]) ?? pages[0]?.pageId;
  return {
    docId,
    title,
    ...(url ? { url } : {}),
    ...(pageId ? { pageId } : {}),
    ...(pages.length > 0 ? { pages } : {}),
  };
}

function toDocSearchItem(raw: Record<string, unknown>): DocSearchItem | null {
  const docId = firstString(raw, ["docid", "doc_id", "docId", "id"]);
  if (!docId) return null;
  const type = (firstString(raw, ["doc_type", "docType", "type"]) ?? "doc") as DocType;
  const title = firstString(raw, ["title", "name", "doc_name"]) ?? "";
  const url = firstString(raw, ["url", "doc_url", "docUrl"]);
  const excerpt = firstString(raw, ["excerpt", "fragment", "hl_fragment", "summary"]);
  return {
    docId,
    type: ["doc", "sheet", "smartsheet", "smartpage"].includes(type) ? type : "doc",
    title,
    ...(url ? { url } : {}),
    ...(excerpt ? { excerpt } : {}),
  };
}

/** 从 smartpage 页面对象中取 markdown 正文 */
function stringifyPageContent(page: Record<string, unknown>): string {
  for (const key of ["content_file_inner", "content", "markdown"]) {
    const value = page[key];
    if (typeof value === "string" && value.trim()) return value;
  }
  return "";
}

function toDocResult(docId: string, payload: Record<string, unknown>): DocReadResult {
  const content = typeof payload.content === "string" ? payload.content : "";
  if (!content) {
    if (typeof payload.file_path === "string" && payload.file_path) {
      throw new ServiceError(
        "WECOM_API_ERROR",
        "文档正文过大，robot-doc 仅返回文件路径；当前服务不支持读取远端文件",
      );
    }
    throw new ServiceError("WECOM_API_ERROR", "robot-doc 未返回文档正文");
  }
  const title = typeof payload.name === "string" ? payload.name : typeof payload.title === "string" ? payload.title : "";
  const updatedAt = toIso(payload.update_time ?? payload.modify_time);
  const url = firstString(payload, ["url", "doc_url", "docUrl"]);
  return {
    docId,
    title,
    content,
    contentType: "markdown",
    ...(updatedAt ? { updatedAt } : {}),
    ...(url ? { url } : {}),
  };
}

function toIso(value: unknown): string | undefined {
  const raw = typeof value === "number" ? String(value) : typeof value === "string" ? value : "";
  if (!/^\d{13}$/.test(raw)) return undefined;
  const date = new Date(Number(raw));
  return Number.isNaN(date.getTime()) ? undefined : date.toISOString();
}

function throwIfErrcode(errcode: unknown, errmsg: unknown): void {
  if (errcode === undefined || errcode === 0 || errcode === "0") return;
  throw mapUpstreamError(errcode, typeof errmsg === "string" ? errmsg : undefined);
}

/**
 * 解析 MCP tools/call 的返回：
 * - result.isError=true 时正文是错误文本
 * - 正常时 content[0].text 是 JSON 字符串；也可能是纯 markdown 正文
 */
function parseToolPayload(
  result: NonNullable<JsonRpcEnvelope["result"]>,
  label: string,
): Record<string, unknown> {
  const text = result.content?.[0]?.text ?? "";
  if (result.isError === true) {
    throwFromErrorText(text);
  }
  if (typeof text !== "string") {
    throw new ServiceError("WECOM_API_ERROR", `${label}：返回结构缺少 content[0].text`);
  }
  const trimmed = text.trim();
  if (!trimmed) return {};
  if (trimmed.startsWith("{")) {
    try {
      const parsed = JSON.parse(trimmed) as unknown;
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        return parsed as Record<string, unknown>;
      }
    } catch {
      // 落到按纯文本处理
    }
  }
  return { content: text };
}

/** isError=true 时正文是错误文本，可能是 JSON，也可能是一句中文说明 */
function throwFromErrorText(text: string): never {
  try {
    const parsed = JSON.parse(text) as { errcode?: unknown; errmsg?: unknown; message?: unknown };
    if (parsed && typeof parsed === "object") {
      throwIfErrcode(parsed.errcode, parsed.errmsg);
      const message = typeof parsed.message === "string" ? parsed.message : undefined;
      if (message) throw new ServiceError("WECOM_API_ERROR", message.slice(0, MAX_ERROR_TEXT));
    }
  } catch (err) {
    if (err instanceof ServiceError) throw err;
  }
  throw new ServiceError("WECOM_API_ERROR", text.trim().slice(0, MAX_ERROR_TEXT) || "robot-doc 工具调用失败");
}

function mapUpstreamError(code: unknown, message?: string): ServiceError {
  const errcode = typeof code === "number" ? code : Number(code);
  const detail = message?.trim() || `robot-doc 错误 ${String(code)}`;
  const safe = detail.slice(0, MAX_ERROR_TEXT);
  if (errcode === 851003 || errcode === 851008 || errcode === 640008) {
    return new ServiceError("FORBIDDEN_RESOURCE", `无文档读取权限：${safe}`);
  }
  if (errcode === 851000 || errcode === 851002 || errcode === 301085 || errcode === 40058) {
    return new ServiceError("INVALID_REQUEST", `文档参数或类型不正确：${safe}`);
  }
  // 10021：传了上游不认识的字段名（v2 参数名以 taskid 为准，不接受 task_id）
  if (errcode === 10021) {
    return new ServiceError("INVALID_REQUEST", `文档接口字段名不被接受：${safe}`);
  }
  // 640027：不是支持异步下载的文档类型（智能表格/PPT 等）
  if (errcode === 640027) {
    return new ServiceError("INVALID_REQUEST", `该文档类型不支持正文读取：${safe}`);
  }
  return new ServiceError("WECOM_API_ERROR", safe);
}
