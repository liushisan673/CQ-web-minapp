import type {
  DirectoryClient,
  DirectoryDepartment,
  DirectoryTag,
  DirectoryUser,
  DirectoryUserDetail,
} from "./directory.js";
import { maskEmail, maskMobile } from "./directory.js";
import { ServiceError } from "./errors.js";

/**
 * 企业微信通讯录只读客户端。
 *
 * 使用自建应用 corpId + appSecret 的 access_token（由 WeComClient 统一缓存，
 * 通过 tokenProvider 注入，避免重复维护 token）。只读接口：
 * - GET /cgi-bin/department/list
 * - GET /cgi-bin/user/simplelist?department_id=…
 * - GET /cgi-bin/user/get?userid=…
 * - GET /cgi-bin/tag/list
 *
 * 企微没有“全局成员搜索”接口，因此按部门枚举 simplelist 建立本地索引，
 * 索引按 WECOM_DIRECTORY_CACHE_TTL_SECONDS 缓存（默认 300 秒）。
 */

const BASE_URL = "https://qyapi.weixin.qq.com";
const DEFAULT_TIMEOUT_MS = 10_000;
const DEFAULT_CACHE_TTL_MS = 300_000;
const MAX_SEARCH_LIMIT = 50;

export type HttpDirectoryClientOptions = {
  corpId: string;
  appSecret: string;
  /** 复用 WeComClient 的 token 缓存；forceRefresh=true 时强刷 */
  tokenProvider: (forceRefresh?: boolean) => Promise<string>;
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
  cacheTtlMs?: number;
  nowImpl?: () => number;
};

export function createHttpDirectoryClient(options: HttpDirectoryClientOptions): DirectoryClient {
  if (!options.corpId?.trim() || !options.appSecret?.trim()) {
    throw new Error("通讯录客户端需要 corpId 与 appSecret");
  }
  return new HttpDirectoryClient(options);
}

class HttpDirectoryClient implements DirectoryClient {
  private readonly tokenProvider: (forceRefresh?: boolean) => Promise<string>;
  private readonly fetchImpl: typeof fetch;
  private readonly timeoutMs: number;
  private readonly cacheTtlMs: number;
  private readonly now: () => number;
  private userIndex?: { at: number; users: DirectoryUser[] };
  private userIndexInflight?: Promise<DirectoryUser[]>;
  private departmentCache?: { at: number; items: DirectoryDepartment[] };

  constructor(options: HttpDirectoryClientOptions) {
    this.tokenProvider = options.tokenProvider;
    this.fetchImpl = options.fetchImpl ?? fetch;
    this.timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
    this.cacheTtlMs = options.cacheTtlMs ?? DEFAULT_CACHE_TTL_MS;
    this.now = options.nowImpl ?? (() => Date.now());
  }

  async searchUsers(query: string, limit: number, departmentId?: number): Promise<DirectoryUser[]> {
    const normalized = String(query ?? "").trim();
    const size = Math.min(Math.max(Math.trunc(limit) || 20, 1), MAX_SEARCH_LIMIT);
    const users = departmentId
      ? await this.fetchSimpleList(departmentId, true)
      : await this.getUserIndex();
    return rankUsers(users, normalized).slice(0, size);
  }

  async getUser(userid: string): Promise<DirectoryUserDetail> {
    const id = String(userid ?? "").trim();
    if (!id) throw new ServiceError("INVALID_REQUEST", "userid 不能为空");
    const payload = await this.get("/cgi-bin/user/get", { userid: id });
    const department = Array.isArray(payload.department)
      ? payload.department.map((item) => Number(item)).filter((item) => Number.isFinite(item))
      : [];
    return {
      userid: String(payload.userid ?? id),
      name: String(payload.name ?? ""),
      department_ids: department,
      ...(payload.mobile ? { mobile: maskMobile(String(payload.mobile)) } : {}),
      ...(payload.email ? { email: maskEmail(String(payload.email)) } : {}),
      ...(payload.position ? { position: String(payload.position) } : {}),
      ...(payload.status !== undefined ? { status: Number(payload.status) } : {}),
      ...(payload.alias ? { alias: String(payload.alias) } : {}),
    };
  }

  async listDepartments(): Promise<DirectoryDepartment[]> {
    const now = this.now();
    if (this.departmentCache && now - this.departmentCache.at < this.cacheTtlMs) {
      return this.departmentCache.items;
    }
    const payload = await this.get("/cgi-bin/department/list", {});
    const list = Array.isArray(payload.department) ? (payload.department as Record<string, unknown>[]) : [];
    const items = list.map((item) => ({
      id: Number(item.id ?? 0),
      name: String(item.name ?? ""),
      parent_id: Number(item.parentid ?? 0),
      ...(item.order !== undefined ? { order: Number(item.order) } : {}),
    }));
    this.departmentCache = { at: now, items };
    return items;
  }

  async listTags(): Promise<DirectoryTag[]> {
    const payload = await this.get("/cgi-bin/tag/list", {});
    const list = Array.isArray(payload.taglist) ? (payload.taglist as Record<string, unknown>[]) : [];
    return list.map((item) => ({ id: Number(item.tagid ?? 0), name: String(item.tagname ?? "") }));
  }

  private async getUserIndex(): Promise<DirectoryUser[]> {
    const now = this.now();
    if (this.userIndex && now - this.userIndex.at < this.cacheTtlMs) {
      return this.userIndex.users;
    }
    if (this.userIndexInflight) return this.userIndexInflight;

    this.userIndexInflight = (async () => {
      const departments = await this.listDepartments();
      const ids = departments.map((item) => item.id).filter((id) => id > 0);
      const targets = ids.length > 0 ? ids : [1];
      const byUserId = new Map<string, DirectoryUser>();
      for (const departmentId of targets) {
        const users = await this.fetchSimpleList(departmentId, false);
        for (const user of users) {
          const existing = byUserId.get(user.userid);
          if (existing) {
            existing.department_ids = Array.from(
              new Set([...existing.department_ids, ...user.department_ids]),
            );
          } else {
            byUserId.set(user.userid, { ...user, department_ids: [...user.department_ids] });
          }
        }
      }
      const users = Array.from(byUserId.values());
      this.userIndex = { at: this.now(), users };
      return users;
    })().finally(() => {
      this.userIndexInflight = undefined;
    });

    return this.userIndexInflight;
  }

  private async fetchSimpleList(departmentId: number, fetchChild: boolean): Promise<DirectoryUser[]> {
    const payload = await this.get("/cgi-bin/user/simplelist", {
      department_id: departmentId,
      fetch_child: fetchChild ? 1 : 0,
    });
    const list = Array.isArray(payload.userlist) ? (payload.userlist as Record<string, unknown>[]) : [];
    return list.map((item) => ({
      userid: String(item.userid ?? ""),
      name: String(item.name ?? ""),
      department_ids: Array.isArray(item.department)
        ? item.department.map((id) => Number(id)).filter((id) => Number.isFinite(id))
        : [],
    })).filter((item) => item.userid);
  }

  private async get(
    path: string,
    params: Record<string, string | number>,
    retry = true,
  ): Promise<Record<string, unknown>> {
    const token = await this.tokenProvider(false);
    const qs = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) qs.set(key, String(value));
    qs.set("access_token", token);
    const url = `${BASE_URL}${path}?${qs.toString()}`;

    let response: Response;
    try {
      response = await this.fetchImpl(url, { signal: AbortSignal.timeout(this.timeoutMs) });
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      throw new ServiceError("WECOM_API_ERROR", `请求通讯录接口失败：${message}`);
    }
    if (!response.ok) {
      throw new ServiceError("WECOM_API_ERROR", `通讯录接口返回 HTTP ${response.status}`);
    }
    let payload: Record<string, unknown>;
    try {
      payload = (await response.json()) as Record<string, unknown>;
    } catch {
      throw new ServiceError("WECOM_API_ERROR", "通讯录接口返回非 JSON 响应");
    }
    const errcode = Number(payload.errcode ?? 0);
    if ((errcode === 40014 || errcode === 42001) && retry) {
      await this.tokenProvider(true).catch(() => "");
      return this.get(path, params, false);
    }
    if (errcode !== 0) {
      throw mapDirectoryError(errcode, String(payload.errmsg ?? ""));
    }
    return payload;
  }
}

function rankUsers(users: DirectoryUser[], query: string): DirectoryUser[] {
  if (!query) return users.slice().sort((a, b) => a.name.localeCompare(b.name, "zh-CN"));
  const needle = query.toLowerCase();
  const scored = users
    .map((user) => {
      const name = user.name.toLowerCase();
      const userid = user.userid.toLowerCase();
      let score = 0;
      if (name === needle) score = 4;
      else if (name.startsWith(needle)) score = 3;
      else if (name.includes(needle)) score = 2;
      else if (userid === needle) score = 3;
      else if (userid.includes(needle)) score = 1;
      return { user, score };
    })
    .filter((item) => item.score > 0);
  scored.sort((a, b) => b.score - a.score || a.user.name.localeCompare(b.user.name, "zh-CN"));
  return scored.map((item) => item.user);
}

function mapDirectoryError(errcode: number, errmsg: string): ServiceError {
  const suffix = `${errcode} ${errmsg}`.trim();
  if (errcode === 60011 || errcode === 48002) {
    return new ServiceError(
      "FORBIDDEN_SCOPE",
      `应用缺少通讯录读取权限（${suffix}）；请在企微后台为应用开通通讯录权限`,
    );
  }
  if (errcode === 60020) {
    return new ServiceError(
      "WECOM_API_ERROR",
      "IP 不在企业微信可信 IP 白名单（60020）；请把服务出口 IP 加入企微可信 IP",
    );
  }
  if (errcode === 40003 || errcode === 60111) {
    return new ServiceError("INVALID_REQUEST", `userid 不存在或不可见（${suffix}）`);
  }
  if (errcode === 45009) {
    return new ServiceError("RATE_LIMITED", `通讯录接口限流（${suffix}）`);
  }
  if (errcode === 40014 || errcode === 42001) {
    return new ServiceError("WECOM_TOKEN_FAILED", `通讯录 access_token 失效（${suffix}）`);
  }
  return new ServiceError("WECOM_API_ERROR", `通讯录接口失败：${suffix}`);
}
