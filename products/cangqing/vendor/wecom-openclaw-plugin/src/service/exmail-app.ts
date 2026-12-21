import { ServiceError } from "./errors.js";

/**
 * 自建应用（app-plane）邮件接口客户端。
 *
 * 官方邮件接口分为三类：
 * - 应用邮箱：`/cgi-bin/exmail/app/*`，应用作为发件人收发邮件；
 * - 邮件群组：`/cgi-bin/exmail/group/*`，应用只能管理自身创建的群组；
 * - 公共邮箱与成员邮箱设置：`/cgi-bin/exmail/publicmail/*`、`/cgi-bin/exmail/useroption/*`、
 *   `/cgi-bin/exmail/account/*`、`/cgi-bin/exmail/mail/*`。
 *
 * 这里只做协议层：拼路径、带 token、按方法传 query/JSON、解析 errcode、
 * token 失效重试一次。参数语义由上层工具按官方字段透传。
 */

const BASE_URL = "https://qyapi.weixin.qq.com";
const DEFAULT_TIMEOUT_MS = 30_000;
const TOKEN_EXPIRED_CODES = new Set([40014, 42001, 42007]);

export type ExmailAppClient = {
  call(
    path: string,
    params: Record<string, unknown>,
    method?: "GET" | "POST",
  ): Promise<Record<string, unknown>>;
};

export type HttpExmailAppOptions = {
  corpId: string;
  appSecret: string;
  /** 复用 WeComClient 的 token 缓存；forceRefresh=true 时强刷 */
  tokenProvider: (forceRefresh?: boolean) => Promise<string>;
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
  baseUrl?: string;
};

export function createHttpExmailAppClient(options: HttpExmailAppOptions): ExmailAppClient {
  if (!options.corpId?.trim() || !options.appSecret?.trim()) {
    throw new Error("自建应用邮件客户端需要 corpId 与 appSecret");
  }
  if (typeof options.tokenProvider !== "function") {
    throw new Error("自建应用邮件客户端需要 tokenProvider");
  }
  return new HttpExmailAppClient(options);
}

class HttpExmailAppClient implements ExmailAppClient {
  private readonly tokenProvider: (forceRefresh?: boolean) => Promise<string>;
  private readonly fetchImpl: typeof fetch;
  private readonly timeoutMs: number;
  private readonly baseUrl: string;

  constructor(options: HttpExmailAppOptions) {
    this.tokenProvider = options.tokenProvider;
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
    const token = await this.tokenProvider(retried);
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
      throw new ServiceError("WECOM_API_ERROR", `请求企微邮件接口失败：${message}`);
    }

    if (response.status === 401 || response.status === 403) {
      throw new ServiceError(
        "FORBIDDEN_SCOPE",
        "企微邮件接口返回 401/403，请检查应用是否已加入「协作-邮件-可调用接口的应用」",
      );
    }
    if (!response.ok) {
      throw new ServiceError("WECOM_API_ERROR", `企微邮件接口返回 HTTP ${response.status}`);
    }

    let payload: Record<string, unknown>;
    try {
      const parsed = (await response.json()) as unknown;
      payload =
        parsed && typeof parsed === "object" && !Array.isArray(parsed)
          ? (parsed as Record<string, unknown>)
          : {};
    } catch {
      throw new ServiceError("WECOM_API_ERROR", "企微邮件接口返回非 JSON 响应");
    }

    const errcode = typeof payload.errcode === "number" ? payload.errcode : 0;
    if (errcode === 0) return payload;

    if (!retried && TOKEN_EXPIRED_CODES.has(errcode)) {
      return this.request(path, params, method, true);
    }
    throw mapExmailError(errcode, typeof payload.errmsg === "string" ? payload.errmsg : undefined);
  }
}

/** 官方错误码 → 服务稳定错误码；未知错误保留原始 errmsg 便于排查 */
export function mapExmailError(errcode: number, errmsg?: string): ServiceError {
  const detail = errmsg?.trim() || `企微邮件接口错误 ${errcode}`;
  if (errcode === 45009) {
    return new ServiceError("RATE_LIMITED", `企微邮件接口限流：${detail}`);
  }
  if (errcode === 48002 || errcode === 640003) {
    return new ServiceError("FORBIDDEN_SCOPE", `应用无邮件接口权限：${detail}`, {
      next_action: "在企业微信管理端「协作-邮件-可调用接口的应用」把本应用加入可调用列表",
    });
  }
  if (errcode === 60020) {
    return new ServiceError(
      "WECOM_API_ERROR",
      `IP 不在企业微信可信 IP 白名单（60020）：${detail}`,
      { next_action: "把服务出口 IP 加入企微可信 IP，或配置固定出口代理" },
    );
  }
  if (errcode === 60111 || errcode === 60121) {
    return new ServiceError("INVALID_REQUEST", `邮件目标不存在或不可用：${detail}`);
  }
  return new ServiceError("WECOM_API_ERROR", detail.slice(0, 256));
}
