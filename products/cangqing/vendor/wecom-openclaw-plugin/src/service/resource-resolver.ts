import type { DocClient, DocSearchItem } from "./doc.js";
import { resolveDocReferenceInput, type DocLinkType } from "./doc-link.js";
import { ServiceError } from "./errors.js";
import type {
  AppResourcePlane,
  AppResourceRow,
  AppResourceType,
  ConversationAliasType,
  ResourcePlane,
  ResourceRefRow,
  ResourceType,
  Store,
} from "./store.js";

/**
 * 资源解析层。
 *
 * 外部平台通常只知道「文档链接 / 标题 / 群名」，而官方接口需要 docid、page_id、
 * chatid 等内部标识。这里把多种输入归一化成稳定的 resource_key，并带上身份平面，
 * 避免把 app-plane 的 docid 直接传给 robot-plane。
 *
 * 注意：本模块不做 ACL 判断；调用方必须在返回结果后按 resource_acl 过滤。
 */

export type ResolveInput = {
  docId?: unknown;
  docUrl?: unknown;
  keyword?: unknown;
  title?: unknown;
  aliasType?: unknown;
  aliasName?: unknown;
  type?: unknown;
  plane?: unknown;
  limit?: unknown;
};

export type ResolvedResource = {
  resource_key: string;
  plane: ResourcePlane;
  type: ResourceType;
  external_id: string;
  /** 父级句柄：日程/会议所属日历等，来自创建台账 */
  parent_id?: string;
  page_id?: string;
  url?: string;
  title?: string;
  source: "link" | "doc_id" | "local" | "doc_search" | "alias" | "ledger";
};

export type ResolveDeps = {
  store: Store;
  doc?: DocClient;
  corpId?: string;
  /** 当前调用方：台账只解析自己创建过的资源，避免跨调用方泄漏标题 */
  callerId?: string;
};

const RESOURCE_TYPES: ResourceType[] = [
  "doc",
  "sheet",
  "smartpage",
  "smartsheet",
  "calendar",
  "schedule",
  "meeting",
  "chat",
  "user",
  "kf",
];
/** 可从远程文档检索增强的类型；日历/日程/会议只来自创建台账 */
const DOC_SEARCH_TYPES: ResourceType[] = ["doc", "sheet", "smartpage", "smartsheet"];
const RESOURCE_PLANES: ResourcePlane[] = ["app", "robot", "bot", "kf", "directory"];
const ALIAS_TYPES: ConversationAliasType[] = ["chat", "user", "kf"];

function normalizeLimit(value: unknown): number {
  if (value === undefined || value === null) return 20;
  const limit = Number(value);
  if (!Number.isInteger(limit) || limit < 1 || limit > 100) {
    throw new ServiceError("INVALID_REQUEST", "limit 必须是 1-100 的整数");
  }
  return limit;
}

function normalizeResourceType(value: unknown): ResourceType | undefined {
  const text = String(value ?? "").trim();
  if (!text) return undefined;
  if (!RESOURCE_TYPES.includes(text as ResourceType)) {
    throw new ServiceError("INVALID_REQUEST", `不支持的资源类型：${text}`);
  }
  return text as ResourceType;
}

function normalizePlane(value: unknown): ResourcePlane | undefined {
  const text = String(value ?? "").trim();
  if (!text) return undefined;
  if (!RESOURCE_PLANES.includes(text as ResourcePlane)) {
    throw new ServiceError("INVALID_REQUEST", `不支持的资源平面：${text}`);
  }
  return text as ResourcePlane;
}

function normalizeAliasType(value: unknown): ConversationAliasType | undefined {
  const text = String(value ?? "").trim();
  if (!text) return undefined;
  if (!ALIAS_TYPES.includes(text as ConversationAliasType)) {
    throw new ServiceError("INVALID_REQUEST", `不支持的别名类型：${text}`);
  }
  return text as ConversationAliasType;
}

/** 智能文档 a1_、智能表格 s3_，其余按普通文档处理 */
export function inferResourceTypeFromId(docId: string): ResourceType {
  if (/^a1_/i.test(docId)) return "smartpage";
  if (/^s3_/i.test(docId)) return "smartsheet";
  return "doc";
}

function typeFromLink(type: DocLinkType | undefined): ResourceType | undefined {
  if (type === "doc") return "doc";
  if (type === "sheet") return "sheet";
  if (type === "smartsheet") return "smartsheet";
  if (type === "smartpage") return "smartpage";
  return undefined;
}

function defaultPlaneForType(type: ResourceType): ResourcePlane {
  if (type === "smartsheet") return "app";
  if (type === "calendar" || type === "schedule" || type === "meeting") return "app";
  if (type === "chat") return "bot";
  if (type === "user") return "directory";
  if (type === "kf") return "kf";
  return "robot";
}

export function resourceKeyOf(
  plane: ResourcePlane,
  type: ResourceType,
  externalId: string,
): string {
  return `${plane}:${type}:${externalId}`;
}

function fromRow(row: ResourceRefRow): ResolvedResource {
  return {
    resource_key: row.resource_key,
    plane: row.plane,
    type: row.resource_type,
    external_id: row.external_id,
    ...(row.page_id ? { page_id: row.page_id } : {}),
    ...(row.url ? { url: row.url } : {}),
    ...(row.title ? { title: row.title } : {}),
    source: "local",
  };
}

function fromSearchItem(item: DocSearchItem): ResolvedResource {
  const resource_key = resourceKeyOf(defaultPlaneForType(item.type), item.type, item.docId);
  return {
    resource_key,
    plane: defaultPlaneForType(item.type),
    type: item.type,
    external_id: item.docId,
    ...(item.url ? { url: item.url } : {}),
    ...(item.title ? { title: item.title } : {}),
    source: "doc_search",
  };
}

/**
 * 台账参与解析的类型：文档类 + 日历/日程/会议。
 * 官方没有「列出我所有日历」接口，创建后只能靠本地台账把名称换回 ID。
 */
const LEDGER_RESOLVABLE_TYPES: AppResourceType[] = [
  "doc",
  "sheet",
  "smartpage",
  "smartsheet",
  "calendar",
  "schedule",
  "meeting",
];

/** 台账 plane（app/bot）→ 解析层 plane（app/robot/bot） */
function ledgerPlaneOf(plane: AppResourcePlane): ResourcePlane {
  return plane === "app" ? "app" : "robot";
}

function fromLedgerRow(row: AppResourceRow): ResolvedResource {
  const plane = ledgerPlaneOf(row.plane);
  // 调用方只传入 LEDGER_RESOLVABLE_TYPES 内的行，这里收窄到解析层支持的类型
  const type = row.resource_type as ResourceType;
  return {
    resource_key: resourceKeyOf(plane, type, row.external_id),
    plane,
    type,
    external_id: row.external_id,
    ...(row.parent_id ? { parent_id: row.parent_id } : {}),
    ...(row.url ? { url: row.url } : {}),
    ...(row.title ? { title: row.title } : {}),
    source: "ledger",
  };
}

/** kf / directory 平面没有台账，直接跳过；app → app，bot / robot → bot */
function ledgerPlaneFilter(plane?: ResourcePlane): { supported: boolean; plane?: AppResourcePlane } {
  if (!plane) return { supported: true };
  if (plane === "app") return { supported: true, plane: "app" };
  if (plane === "robot" || plane === "bot") return { supported: true, plane: "bot" };
  return { supported: false };
}

/**
 * 解析资源引用。
 *
 * 优先级：
 * 1. 显式 doc_id / doc_url：链接直接按链接类型解析；裸 docid 先查本地引用确定平面。
 * 2. 显式别名（群名/姓名/客服名）：查 conversation_alias。
 * 3. 关键字/标题：先查本地 resource_ref，再尝试 robot-doc doc_search 增强。
 */
export async function resolveResources(
  deps: ResolveDeps,
  input: ResolveInput,
): Promise<ResolvedResource[]> {
  const limit = normalizeLimit(input.limit);
  const explicitType = normalizeResourceType(input.type);
  const explicitPlane = normalizePlane(input.plane);

  const rawDocId = String(input.docId ?? "").trim();
  const rawDocUrl = String(input.docUrl ?? "").trim();
  if (rawDocId || rawDocUrl) {
    const reference = resolveDocReferenceInput({
      docId: rawDocId || undefined,
      docUrl: rawDocUrl || undefined,
    });
    const type =
      explicitType ??
      typeFromLink(reference.type) ??
      inferResourceTypeFromId(reference.docId);
    const localMatches = deps.store.findResourceRefs({
      externalId: reference.docId,
      limit: 10,
    });
    const exactLocal = localMatches.find((row) => row.resource_type === type);
    // 裸 docid 命不中 resource_ref 时，再看台账（记录过创建来源平面）
    const ledgerRow = deps.store.findAppResources({
      externalId: reference.docId,
      ...(deps.callerId ? { caller: deps.callerId } : {}),
      limit: 1,
    }).items[0];
    const ledgerPlane =
      ledgerRow && LEDGER_RESOLVABLE_TYPES.includes(ledgerRow.resource_type)
        ? ledgerPlaneOf(ledgerRow.plane)
        : undefined;
    // 链接优先按 robot-plane 处理：robot-doc 的文档/表格工具直接接受 URL；
    // 只有本地索引 / 台账明确记录过平面时才沿用历史平面。
    const plane =
      explicitPlane ??
      exactLocal?.plane ??
      ledgerPlane ??
      (reference.fromLink ? "robot" : defaultPlaneForType(type));
    const url = reference.fromLink
      ? rawDocUrl || rawDocId
      : exactLocal?.url ?? ledgerRow?.url ?? undefined;
    const title = exactLocal?.title ?? ledgerRow?.title ?? undefined;

    // 链接可以安全落库（URL 自带平面语义）；裸 docid 只有命中本地记录时才有可信平面
    if (reference.fromLink || explicitPlane || exactLocal) {
      deps.store.upsertResourceRef({
        plane,
        resourceType: type,
        externalId: reference.docId,
        url: url ?? null,
        title: title ?? null,
        source: reference.fromLink ? "link" : "resolve",
      });
    }

    return [
      {
        resource_key: resourceKeyOf(plane, type, reference.docId),
        plane,
        type,
        external_id: reference.docId,
        ...(url ? { url } : {}),
        ...(title ? { title } : {}),
        source: reference.fromLink ? "link" : "doc_id",
      },
    ];
  }

  const aliasType = normalizeAliasType(input.aliasType);
  const aliasName = String(input.aliasName ?? input.keyword ?? input.title ?? "").trim();
  if (aliasType || (explicitType && ["chat", "user", "kf"].includes(explicitType))) {
    const type = (explicitType ?? aliasType ?? "chat") as ConversationAliasType;
    if (!aliasName) {
      throw new ServiceError("INVALID_REQUEST", "alias_name 不能为空");
    }
    const exact = deps.store.getConversationAlias({
      aliasType: type,
      displayName: aliasName,
      corpId: deps.corpId,
    });
    const rows = exact
      ? [exact]
      : deps.store
          .listConversationAliases({ aliasType: type, limit: 200 })
          .filter(
            (row) =>
              row.display_name.includes(aliasName) || row.external_id === aliasName,
          )
          .slice(0, limit);
    return rows.map((row) => ({
      resource_key: resourceKeyOf(defaultPlaneForType(type), type, row.external_id),
      plane: defaultPlaneForType(type),
      type,
      external_id: row.external_id,
      title: row.display_name,
      source: "alias" as const,
    }));
  }

  const keyword = String(input.keyword ?? input.title ?? "").trim();
  if (!keyword) {
    throw new ServiceError("INVALID_REQUEST", "doc_id / doc_url / keyword / alias_name 至少提供一个");
  }

  const results: ResolvedResource[] = deps.store
    .findResourceRefs({
      ...(explicitPlane ? { plane: explicitPlane } : {}),
      ...(explicitType ? { resourceType: explicitType } : {}),
      keyword,
      limit,
    })
    .map(fromRow);

  // 第二路：创建台账（用户只说资源名时的主路径，也是日历/日程/会议唯一的按名定位方式）
  const ledgerPlane = ledgerPlaneFilter(explicitPlane);
  const ledgerTypeOk =
    !explicitType || LEDGER_RESOLVABLE_TYPES.includes(explicitType as AppResourceType);
  if (ledgerPlane.supported && ledgerTypeOk && results.length < limit) {
    const ledgerRows = deps.store.findAppResources({
      ...(ledgerPlane.plane ? { plane: ledgerPlane.plane } : {}),
      ...(explicitType ? { resourceType: explicitType as AppResourceType } : {}),
      ...(deps.callerId ? { caller: deps.callerId } : {}),
      keyword,
      limit: limit - results.length,
    }).items;
    for (const row of ledgerRows) {
      if (!LEDGER_RESOLVABLE_TYPES.includes(row.resource_type)) continue;
      if (results.some((item) => item.external_id === row.external_id)) continue;
      results.push(fromLedgerRow(row));
      if (results.length >= limit) break;
    }
  }

  if (
    deps.doc?.searchDocs &&
    results.length < limit &&
    (!explicitType || DOC_SEARCH_TYPES.includes(explicitType))
  ) {
    try {
      const searched = await deps.doc.searchDocs({
        keywords: [keyword],
        limit: limit - results.length,
      });
      for (const item of searched.items) {
        if (results.some((row) => row.external_id === item.docId)) continue;
        const candidate = fromSearchItem(item);
        if (explicitPlane && candidate.plane !== explicitPlane) continue;
        if (explicitType && candidate.type !== explicitType) continue;
        results.push(candidate);
        if (results.length >= limit) break;
      }
    } catch {
      // doc_search 受机器人授权/索引范围限制；失败时保留本地索引结果
    }
  }

  return results;
}
