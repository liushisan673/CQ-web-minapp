import { ServiceError } from "./errors.js";

/**
 * 企微在线文档链接解析。
 *
 * 用户通常只能提供浏览器地址栏里的链接，而不是 docid。企微文档链接的稳定形态是
 *   https://doc.weixin.qq.com/<type>/<docid>?scode=...
 * 其中 type 为 doc / sheet / smartsheet / smartpage（智能文档也可能在 page.weixin.qq.com）。
 *
 * 这里只做本地字符串解析，不请求链接，也不跟随跳转；解析失败直接返回明确错误，
 * 避免把整条 URL 当成 docid 传给上游接口。
 */

export type DocLinkType = "doc" | "sheet" | "smartsheet" | "smartpage";

export type ParsedDocReference = {
  docId: string;
  /** 输入是链接时给出链接类型；直接传 docid 时为空 */
  type?: DocLinkType;
  fromLink: boolean;
};

const DOC_HOSTS = new Set(["doc.weixin.qq.com", "page.weixin.qq.com"]);
const DOC_TYPES = new Set<DocLinkType>(["doc", "sheet", "smartsheet", "smartpage"]);
const DOC_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_-]{0,255}$/;

/**
 * 解析 doc_id / doc_url 二选一的输入。
 * 传入链接时返回解析出的 docid；传入纯 docid 时原样返回。
 */
export function resolveDocReferenceInput(input: {
  docId?: unknown;
  docUrl?: unknown;
}): ParsedDocReference {
  const rawDocId = String(input.docId ?? "").trim();
  const rawUrl = String(input.docUrl ?? "").trim();
  if (rawDocId && rawUrl) {
    throw new ServiceError("INVALID_REQUEST", "doc_id 与 doc_url 只能二选一");
  }
  const value = rawUrl || rawDocId;
  if (!value) {
    throw new ServiceError("INVALID_REQUEST", "doc_id 或 doc_url 必填");
  }
  return resolveDocReference(value);
}

/** 接受完整链接、缺省协议的链接，或纯 docid */
export function resolveDocReference(raw: string): ParsedDocReference {
  const value = raw.trim();
  if (!value) {
    throw new ServiceError("INVALID_REQUEST", "doc_id 不能为空");
  }
  if (/^https?:\/\//i.test(value)) {
    return parseDocUrl(value);
  }
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(value)) {
    throw new ServiceError("INVALID_REQUEST", "文档链接只支持 http / https");
  }
  // 复制地址栏时可能丢掉协议：doc.weixin.qq.com/doc/w3_xxx
  if (/^[A-Za-z0-9.-]+\.[A-Za-z]{2,}\//.test(value)) {
    return parseDocUrl(`https://${value}`);
  }
  if (!DOC_ID_PATTERN.test(value)) {
    throw new ServiceError("INVALID_REQUEST", "doc_id 格式非法：应为字母数字或 _- 组成");
  }
  return { docId: value, fromLink: false };
}

function parseDocUrl(raw: string): ParsedDocReference {
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    throw new ServiceError("INVALID_REQUEST", "文档链接格式非法");
  }
  const host = url.hostname.toLowerCase();
  if (!DOC_HOSTS.has(host)) {
    throw new ServiceError(
      "INVALID_REQUEST",
      "仅支持 doc.weixin.qq.com / page.weixin.qq.com 的在线文档链接",
    );
  }
  const segments = url.pathname.split("/").filter(Boolean).map((item) => {
    try {
      return decodeURIComponent(item);
    } catch {
      throw new ServiceError("INVALID_REQUEST", "文档链接包含非法编码");
    }
  });
  if (segments.length < 2) {
    throw new ServiceError("INVALID_REQUEST", "文档链接缺少 docid");
  }
  const type = segments[0]!.toLowerCase();
  if (!DOC_TYPES.has(type as DocLinkType)) {
    throw new ServiceError("INVALID_REQUEST", `不支持的文档链接类型：${type}`);
  }
  // 发布态智能文档链接形如 /smartpage/p/b1_xxx，真正的 docid 在第三段
  const docId =
    type === "smartpage" && segments[1] === "p" && segments[2] ? segments[2] : segments[1]!;
  if (!DOC_ID_PATTERN.test(docId)) {
    throw new ServiceError("INVALID_REQUEST", "文档链接中的 docid 格式非法");
  }
  return { docId, type: type as DocLinkType, fromLink: true };
}
