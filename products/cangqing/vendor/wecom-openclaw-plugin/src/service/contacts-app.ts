import { ServiceError } from "./errors.js";

/**
 * 自建应用（app-plane）通讯录管理接口客户端。
 *
 * 官方通讯录接口按业务类组织：成员 `/cgi-bin/user/*`、部门 `/cgi-bin/department/*`、
 * 标签 `/cgi-bin/tag/*`、异步批量 `/cgi-bin/batch/*`、异步导出 `/cgi-bin/export/*`，
 * 另有邀请成员 `/cgi-bin/batch/invite` 与加入企业二维码 `/cgi-bin/corp/get_join_qrcode`。
 *
 * 凭据：优先使用「通讯录同步」secret（WECOM_CONTACTS_SECRET，可读可编辑）；
 * 未配置时回落到应用 secret —— 此时自建应用只能读取可见范围内的通讯录，写接口会被官方拒绝。
 * 通讯录 secret 与应用 secret 不是同一个 access_token，因此本客户端自行取 token 并缓存。
 */

const BASE_URL = "https://qyapi.weixin.qq.com";
const DEFAULT_TIMEOUT_MS = 20_000;
const TOKEN_EXPIRED_CODES = new Set([40014, 42001, 42007]);
const MAX_ERROR_TEXT = 256;
/** 提前 5 分钟刷新 token，避免临界过期 */
const TOKEN_REFRESH_BUFFER_MS = 5 * 60 * 1000;

export type ContactsAppClient = {
  call(
    path: string,
    params: Record<string, unknown>,
    method?: "GET" | "POST",
  ): Promise<Record<string, unknown>>;
};

export type HttpContactsAppOptions = {
  corpId: string;
  /** 通讯录同步 secret；未配置时传应用 secret（仅可读可见范围） */
  secret: string;
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
  baseUrl?: string;
};

export function createHttpContactsAppClient(options: HttpContactsAppOptions): ContactsAppClient {
  if (!options.corpId?.trim() || !options.secret?.trim()) {
    throw new Error("自建应用通讯录客户端需要 corpId 与 secret");
  }
  return new HttpContactsAppClient(options);
}

class HttpContactsAppClient implements ContactsAppClient {
  private readonly corpId: string;
  private readonly secret: string;
  private readonly fetchImpl: typeof fetch;
  private readonly timeoutMs: number;
  private readonly baseUrl: string;
  private token: { value: string; expiresAt: number } | null = null;
  private tokenInflight: Promise<string> | null = null;

  constructor(options: HttpContactsAppOptions) {
    this.corpId = options.corpId;
    this.secret = options.secret;
    this.fetchImpl = options.fetchImpl ?? fetch;
    this.timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
    this.baseUrl = (options.baseUrl ?? BASE_URL).replace(/\/+$/, "");
  }

  async call(
    path: string,
    params: Record<string, unknown>,
    method: "GET" | "POST" = "POST",
  ): Promise<Record<string, unknown>> {
    return this.request(path, params, method, false);
  }

  private async request(
    path: string,
    params: Record<string, unknown>,
    method: "GET" | "POST",
    retried: boolean,
  ): Promise<Record<string, unknown>> {
    const token = await this.getToken(retried);
    const url = new URL(`${this.baseUrl}${path}`);
    url.searchParams.set("access_token", token);

    let response: Response;
    try {
      if (method === "GET") {
        for (const [key, value] of Object.entries(params)) {
          if (value === undefined || value === null) continue;
          url.searchParams.set(key, String(value));
        }
        response = await this.fetchImpl(url.toString(), {
          method: "GET",
          signal: AbortSignal.timeout(this.timeoutMs),
        });
      } else {
        response = await this.fetchImpl(url.toString(), {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify(params),
          signal: AbortSignal.timeout(this.timeoutMs),
        });
      }
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      throw new ServiceError("WECOM_API_ERROR", `请求企微通讯录接口失败：${message}`);
    }

    if (response.status === 401 || response.status === 403) {
      throw new ServiceError(
        "FORBIDDEN_SCOPE",
        "企微通讯录接口返回 401/403，请检查通讯录同步 secret 与可信 IP 配置",
      );
    }
    if (!response.ok) {
      throw new ServiceError("WECOM_API_ERROR", `企微通讯录接口返回 HTTP ${response.status}`);
    }

    let payload: Record<string, unknown>;
    try {
      const parsed = (await response.json()) as unknown;
      payload =
        parsed && typeof parsed === "object" && !Array.isArray(parsed)
          ? (parsed as Record<string, unknown>)
          : {};
    } catch {
      throw new ServiceError("WECOM_API_ERROR", "企微通讯录接口返回非 JSON 响应");
    }

    const errcode = typeof payload.errcode === "number" ? payload.errcode : 0;
    if (errcode === 0) return payload;

    if (!retried && TOKEN_EXPIRED_CODES.has(errcode)) {
      this.token = null;
      return this.request(path, params, method, true);
    }
    throw mapContactsError(errcode, typeof payload.errmsg === "string" ? payload.errmsg : undefined);
  }

  private async getToken(forceRefresh: boolean): Promise<string> {
    if (forceRefresh) this.token = null;
    const cached = this.token;
    if (cached && cached.expiresAt > Date.now()) return cached.value;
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
    )}&corpsecret=${encodeURIComponent(this.secret)}`;
    let response: Response;
    try {
      response = await this.fetchImpl(url, { signal: AbortSignal.timeout(this.timeoutMs) });
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      throw new ServiceError("WECOM_TOKEN_FAILED", `获取通讯录 access_token 失败：${message}`);
    }
    if (!response.ok) {
      throw new ServiceError(
        "WECOM_TOKEN_FAILED",
        `获取通讯录 access_token 返回 HTTP ${response.status}`,
      );
    }
    const json = (await response.json()) as {
      errcode?: number;
      errmsg?: string;
      access_token?: string;
      expires_in?: number;
    };
    if (json.errcode !== 0 || !json.access_token) {
      throw new ServiceError(
        "WECOM_TOKEN_FAILED",
        `获取通讯录 access_token 失败：${json.errcode ?? ""} ${json.errmsg ?? ""}`.trim(),
      );
    }
    const expiresIn = Number(json.expires_in ?? 7200) * 1000;
    this.token = {
      value: json.access_token,
      expiresAt: Date.now() + Math.max(expiresIn - TOKEN_REFRESH_BUFFER_MS, 60_000),
    };
    return json.access_token;
  }
}

/** 官方错误码 → 服务稳定错误码；未知错误保留原始 errmsg 便于排查 */
export function mapContactsError(errcode: number, errmsg?: string): ServiceError {
  const detail = (errmsg?.trim() || `企微通讯录接口错误 ${errcode}`).slice(0, MAX_ERROR_TEXT);
  if (errcode === 45009) {
    return new ServiceError("RATE_LIMITED", `企微通讯录接口限流：${detail}`);
  }
  if (errcode === 48002) {
    return new ServiceError("FORBIDDEN_SCOPE", `应用无通讯录接口权限：${detail}`, {
      next_action: "在管理端为应用开通通讯录权限；写接口需配置 WECOM_CONTACTS_SECRET（通讯录同步 secret）",
    });
  }
  if (errcode === 60011) {
    return new ServiceError("FORBIDDEN_SCOPE", `成员或部门不在应用可见范围内：${detail}`, {
      next_action: "调整应用可见范围，或改用通讯录同步 secret（WECOM_CONTACTS_SECRET）",
    });
  }
  if (errcode === 60020) {
    return new ServiceError(
      "WECOM_API_ERROR",
      `IP 不在企业微信可信 IP 白名单（60020）：${detail}`,
      { next_action: "把服务出口 IP 加入企微可信 IP，或配置固定出口代理" },
    );
  }
  if (errcode === 40003 || errcode === 60111 || errcode === 40058 || errcode === 40056) {
    return new ServiceError("INVALID_REQUEST", `通讯录参数或 userid 无效：${detail}`);
  }
  return new ServiceError("WECOM_API_ERROR", detail);
}
