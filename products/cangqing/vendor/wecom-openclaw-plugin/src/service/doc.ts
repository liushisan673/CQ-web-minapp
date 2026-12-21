import { ServiceError } from "./errors.js";

/**
 * 文档读取能力的最小客户端契约。
 *
 * 与智能表格同一原则：官方端点尚未核验，这里只固定「能力语义」，
 * 不猜测 HTTP 路径、鉴权位置或字段名。真实实现通过 ToolDeps.doc 注入。
 */

export type DocReadInput = {
  docId: string;
};

export type DocPage = {
  pageId: string;
  title?: string;
  content?: string;
};

export type DocReadResult = {
  docId: string;
  title: string;
  content: string;
  contentType?: string;
  updatedAt?: string;
  /** 智能文档的主页 ID；编辑 smartpage 时必填 */
  pageId?: string;
  /** 智能文档的页面列表（只带 ID/标题/正文摘要） */
  pages?: DocPage[];
  /** 创建/解析时可返回的文档链接 */
  url?: string;
};

export type DocType = "doc" | "sheet" | "smartsheet" | "smartpage";

export type DocCreateInput = {
  docType: DocType;
  name: string;
  content?: string;
  contentType?: "text" | "markdown";
  sheetTitle?: string;
  fields?: unknown[];
};

export type DocCreateResult = {
  docId: string;
  title: string;
  url?: string;
  pageId?: string;
  pages?: DocPage[];
};

export type DocEditTarget = "doc" | "smartpage" | "sheet";

export type DocEditInput = {
  docId: string;
  target: DocEditTarget;
  operation: "append" | "overwrite" | "range_update" | "row_append";
  content?: string;
  contentType?: "text" | "markdown";
  pageId?: string;
  sheetId?: string;
  gridData?: Record<string, unknown>;
  row?: Record<string, unknown>;
  version?: number;
};

export type DocEditResult = {
  docId: string;
  updated: boolean;
  pageId?: string;
  operation: DocEditInput["operation"];
};

/** 页面结构操作：五选一，与 smartpage_pages_update 的入参一一对应 */
export type DocPageStructureInput = {
  docId: string;
  createPage?: { pageName: string; parentPageId?: string; index?: number };
  deletePage?: { pageId: string };
  renamePage?: { pageId: string; newName: string };
  movePage?: { pageId: string; newParentPageId?: string; index?: number };
  updatePageLayout?: { pageId: string; layout: DocPageLayout };
};

export type DocPageLayout = "default" | "full_width" | "paper";

export type DocPageStructureOperation =
  | "create_page"
  | "delete_page"
  | "rename_page"
  | "move_page"
  | "update_page_layout";

export type DocPageStructureResult = {
  docId: string;
  operation: DocPageStructureOperation;
  pageId?: string;
  pageUrl?: string;
  pageTitle?: string;
};

/** block 级编辑：单次只允许一种 method */
export type DocBlockMethod =
  | "insertBefore"
  | "insertAfter"
  | "prepend"
  | "append"
  | "replace"
  | "delete";

export type DocBlockUpdateInput = {
  docId: string;
  pageId: string;
  method: DocBlockMethod;
  /** insertBefore/insertAfter/prepend/append/replace 必填 */
  mdx?: string;
  /** insertBefore/insertAfter/replace 必填 */
  blockId?: string;
  /** delete 必填，支持 1~N 个 */
  blockIds?: string[];
};

export type DocBlockUpdateResult = {
  docId: string;
  pageId: string;
  status: string;
  blockId?: string;
  insertedBlockIds?: string[];
  deletedBlockIds?: string[];
  newBlockId?: string;
};

/** 通过 Markdown / MDX 文件一次性导入并创建智能文档（异步任务） */
export type DocImportInput = {
  name: string;
  /** 与 filePath 至少提供一个 */
  content?: string;
  /** 服务端本地可读文件路径；调用方无法提供本地文件时用 content */
  filePath?: string;
  contentType?: "markdown";
};

export type DocImportResult = {
  docId: string;
  title: string;
  url?: string;
  taskId?: string;
};

export type DocUploadKind = "file" | "image";

export type DocUploadInput = {
  docId: string;
  kind: DocUploadKind;
  /** 与 mediaId 二选一，优先 */
  filePath?: string;
  mediaId?: string;
};

export type DocUploadResult = {
  docId: string;
  url: string;
};

export type DocDatabaseTable = {
  id: string;
  name?: string;
};

export type DocDatabasesInput = {
  docId: string;
  /** 指定子表名称时只返回该子表 */
  tableName?: string;
};

export type DocDatabasesResult = {
  docId: string;
  databaseId?: string;
  tables: DocDatabaseTable[];
};

export type DocShareMember = {
  userid: string;
  permission?: string;
  userType?: string;
};

export type DocShareInput = {
  docId: string;
  members: DocShareMember[];
};

export type DocShareResult = {
  docId: string;
  added: number;
};

export type DocSearchSortBy = "best_match" | "create_time" | "modify_time";

export type DocSearchInput = {
  keywords: string[];
  limit?: number;
  cursor?: string;
  docTypes?: string[];
  searchScope?: "title" | "title_content" | "content";
  /** 创建者 userid 列表（robot-doc creator_userids） */
  creators?: string[];
  /** 浏览者 / 成员 userid 列表（robot-doc visitor_userids） */
  visitors?: string[];
  /** 创建时间下界，格式 YYYY-MM-DD HH:mm:ss */
  createdAfter?: string;
  /** 创建时间上界，格式 YYYY-MM-DD HH:mm:ss */
  createdBefore?: string;
  /** 最近打开时间下界，格式 YYYY-MM-DD HH:mm:ss */
  openedAfter?: string;
  /** 最近打开时间上界，格式 YYYY-MM-DD HH:mm:ss */
  openedBefore?: string;
  /** 结果排序方式 */
  sortBy?: DocSearchSortBy;
};

export type DocSearchItem = {
  docId: string;
  type: DocType;
  title: string;
  url?: string;
  excerpt?: string;
};

export type DocSearchResult = {
  items: DocSearchItem[];
  nextCursor?: string;
};

export interface DocClient {
  readDoc(input: DocReadInput): Promise<DocReadResult>;
  /** 以下写能力可选：未注入时工具返回 DOC_UNAVAILABLE */
  createDoc?(input: DocCreateInput): Promise<DocCreateResult>;
  editDoc?(input: DocEditInput): Promise<DocEditResult>;
  shareDoc?(input: DocShareInput): Promise<DocShareResult>;
  searchDocs?(input: DocSearchInput): Promise<DocSearchResult>;
  /** 智能文档：Markdown 导入创建（异步任务内部轮询） */
  importDoc?(input: DocImportInput): Promise<DocImportResult>;
  /** 智能文档：页面树结构操作 */
  updatePages?(input: DocPageStructureInput): Promise<DocPageStructureResult>;
  /** 智能文档：block 级编辑 */
  updateBlocks?(input: DocBlockUpdateInput): Promise<DocBlockUpdateResult>;
  /** 智能文档：上传图片 / 文件到文档空间 */
  uploadDocFile?(input: DocUploadInput): Promise<DocUploadResult>;
  /** 智能文档：读取内置数据表信息 */
  getDocDatabases?(input: DocDatabasesInput): Promise<DocDatabasesResult>;
  /**
   * 直接调用智能机器人的其它文档工具。
   * 用于尚未单独建模的官方 MCP 工具（表格导入、表格范围读取、文档重命名等），
   * 参数按官方工具 schema 原样透传。
   */
  invoke?(toolName: string, args: Record<string, unknown>): Promise<Record<string, unknown>>;
}

/** 默认实现：明确失败，不退回「假装成功」或猜测端点 */
export class UnavailableDocClient implements DocClient {
  async readDoc(): Promise<DocReadResult> {
    throw new ServiceError(
      "DOC_UNAVAILABLE",
      "文档端点尚未核验，服务未注入 DocClient；完成 P0 核验后注入实现即可启用",
    );
  }
}

export function createUnavailableDocClient(): DocClient {
  return new UnavailableDocClient();
}

const PHONE_PATTERN = /(?<!\d)(1[3-9]\d{9})(?!\d)/g;

const LOCAL_CHAR = /[A-Za-z0-9._%+-]/;
const DOMAIN_CHAR = /[A-Za-z0-9.-]/;

export type RedactionCount = {
  phone: number;
  email: number;
  /** 命中可配置敏感词黑名单的次数 */
  terms: number;
};

/**
 * 按可配置敏感词黑名单替换正文。
 * 长词优先替换，避免短词先命中后把长词切碎；命中统一替换为 `[REDACTED]`。
 */
export function redactTerms(text: string, terms: string[]): { text: string; matches: number } {
  const list = [...new Set(terms.map((term) => term.trim()).filter(Boolean))].sort(
    (a, b) => b.length - a.length,
  );
  if (list.length === 0 || !text) return { text, matches: 0 };
  let out = text;
  let matches = 0;
  for (const term of list) {
    const parts = out.split(term);
    if (parts.length > 1) {
      matches += parts.length - 1;
      out = parts.join("[REDACTED]");
    }
  }
  return { text: out, matches };
}

/**
 * 线性扫描替换邮箱，避免正则在大段正文上回溯成 O(n²)。
 * 只有「本地部分 + @ + 含点域名 + 2 位以上字母后缀」才视为邮箱。
 */
function maskEmails(text: string, onMatch: () => void): string {
  if (!text.includes("@")) return text;
  let out = "";
  let index = 0;
  while (index < text.length) {
    const at = text.indexOf("@", index);
    if (at === -1) {
      out += text.slice(index);
      break;
    }
    let start = at;
    while (start > index && LOCAL_CHAR.test(text[start - 1]!)) start -= 1;
    let end = at + 1;
    while (end < text.length && DOMAIN_CHAR.test(text[end]!)) end += 1;
    const domain = text.slice(at + 1, end);
    const lastDot = domain.lastIndexOf(".");
    const tld = lastDot >= 0 ? domain.slice(lastDot + 1) : "";
    const validLocal = start < at;
    const validDomain = lastDot > 0;
    const validTld = /^[A-Za-z]{2,}$/.test(tld);
    if (validLocal && validDomain && validTld) {
      onMatch();
      out += `${text.slice(index, start)}${text[start]}***${text.slice(at, end)}`;
      index = end;
    } else {
      out += text.slice(index, at + 1);
      index = at + 1;
    }
  }
  return out;
}

/** 文档正文里的手机号与邮箱在服务端裁剪后再返回，审计只记录次数 */
export function maskSensitiveText(text: string): { text: string; redactions: RedactionCount } {
  let phone = 0;
  let email = 0;
  const withoutPhone = text.replace(PHONE_PATTERN, (match) => {
    phone += 1;
    return `${match.slice(0, 3)}****${match.slice(-4)}`;
  });
  const masked = maskEmails(withoutPhone, () => {
    email += 1;
  });
  return { text: masked, redactions: { phone, email, terms: 0 } };
}

/** 按 UTF-8 字节截断，保证多字节字符不被切开 */
export function truncateByBytes(text: string, maxBytes: number): { text: string; truncated: boolean } {
  if (Buffer.byteLength(text, "utf8") <= maxBytes) {
    return { text, truncated: false };
  }
  let result = "";
  let bytes = 0;
  for (const char of Array.from(text)) {
    const charBytes = Buffer.byteLength(char, "utf8");
    if (bytes + charBytes > maxBytes) break;
    result += char;
    bytes += charBytes;
  }
  return { text: result, truncated: true };
}
