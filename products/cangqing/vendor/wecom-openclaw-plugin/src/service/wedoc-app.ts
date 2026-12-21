import { ServiceError } from "./errors.js";

/**
 * 自建应用（app-plane）文档接口客户端。
 *
 * 官方文档接口统一为 `POST /cgi-bin/wedoc/*?access_token=...`，
 * 使用自建应用 secret 换取的 access_token（由 WeComClient 统一缓存，
 * 通过 tokenProvider 注入），仅能操作本应用创建的文档。
 *
 * 这里只做协议层：拼路径、带 token、解析 errcode、token 失效重试一次。
 * 参数语义由上层工具按官方字段透传，不在本文件猜测端点。
 */

const BASE_URL = "https://qyapi.weixin.qq.com";
const DEFAULT_TIMEOUT_MS = 30_000;
const TOKEN_EXPIRED_CODES = new Set([40014, 42001, 42007]);

export type WedocAppClient = {
  /** 带 access_token 的普通接口 */
  call(path: string, body: Record<string, unknown>): Promise<Record<string, unknown>>;
  /** 智能表格 Webhook：只有 key，没有 access_token */
  callWebhook(key: string, body: Record<string, unknown>): Promise<Record<string, unknown>>;
};

export type HttpWedocAppOptions = {
  corpId: string;
  appSecret: string;
  /** 复用 WeComClient 的 token 缓存；forceRefresh=true 时强刷 */
  tokenProvider: (forceRefresh?: boolean) => Promise<string>;
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
  baseUrl?: string;
};

export function createHttpWedocAppClient(options: HttpWedocAppOptions): WedocAppClient {
  if (!options.corpId?.trim() || !options.appSecret?.trim()) {
    throw new Error("自建应用文档客户端需要 corpId 与 appSecret");
  }
  if (typeof options.tokenProvider !== "function") {
    throw new Error("自建应用文档客户端需要 tokenProvider");
  }
  return new HttpWedocAppClient(options);
}

class HttpWedocAppClient implements WedocAppClient {
  private readonly tokenProvider: (forceRefresh?: boolean) => Promise<string>;
  private readonly fetchImpl: typeof fetch;
  private readonly timeoutMs: number;
  private readonly baseUrl: string;

  constructor(options: HttpWedocAppOptions) {
    this.tokenProvider = options.tokenProvider;
    this.fetchImpl = options.fetchImpl ?? fetch;
    this.timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
    this.baseUrl = (options.baseUrl ?? BASE_URL).replace(/\/+$/, "");
  }

  async call(path: string, body: Record<string, unknown>): Promise<Record<string, unknown>> {
    const url = new URL(`${this.baseUrl}${path}`);
    return this.request(url, body, true);
  }

  async callWebhook(key: string, body: Record<string, unknown>): Promise<Record<string, unknown>> {
    const url = new URL(`${this.baseUrl}/cgi-bin/wedoc/smartsheet/webhook`);
    url.searchParams.set("key", key);
    return this.request(url, body, false);
  }

  private async request(
    url: URL,
    body: Record<string, unknown>,
    withToken: boolean,
    retried = false,
  ): Promise<Record<string, unknown>> {
    if (withToken) {
      const token = await this.tokenProvider(retried);
      url.searchParams.set("access_token", token);
    }

    let response: Response;
    try {
      response = await this.fetchImpl(url.toString(), {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      throw new ServiceError("WECOM_API_ERROR", `请求企微文档接口失败：${message}`);
    }

    if (response.status === 401 || response.status === 403) {
      throw new ServiceError("FORBIDDEN_RESOURCE", "企微文档接口返回 401/403，请检查应用文档权限");
    }
    if (!response.ok) {
      throw new ServiceError("WECOM_API_ERROR", `企微文档接口返回 HTTP ${response.status}`);
    }

    let payload: Record<string, unknown>;
    try {
      const parsed = (await response.json()) as unknown;
      payload =
        parsed && typeof parsed === "object" && !Array.isArray(parsed)
          ? (parsed as Record<string, unknown>)
          : {};
    } catch {
      throw new ServiceError("WECOM_API_ERROR", "企微文档接口返回非 JSON 响应");
    }

    const errcode = typeof payload.errcode === "number" ? payload.errcode : 0;
    if (errcode === 0) return payload;

    if (withToken && !retried && TOKEN_EXPIRED_CODES.has(errcode)) {
      return this.request(url, body, withToken, true);
    }
    throw mapWedocError(errcode, typeof payload.errmsg === "string" ? payload.errmsg : undefined);
  }
}

/** 官方错误码 → 服务稳定错误码；未知错误保留原始 errmsg 便于排查 */
export function mapWedocError(errcode: number, errmsg?: string): ServiceError {
  const detail = errmsg?.trim() || `企微文档接口错误 ${errcode}`;
  if (errcode === 48002 || errcode === 640017) {
    return new ServiceError(
      "FORBIDDEN_SCOPE",
      `应用无文档接口权限：${detail}`,
      { next_action: "在企业微信管理端「协作-文档-API」把本应用加入可调用应用列表" },
    );
  }
  if (errcode === 640008 || errcode === 851003) {
    return new ServiceError("FORBIDDEN_RESOURCE", `无文档操作权限：${detail}`, {
      next_action: "确认文档由本应用创建，或让文档管理员把应用创建者加入文档",
    });
  }
  if (errcode === 301085 || errcode === 2022001 || errcode === 640012 || errcode === 640013) {
    return new ServiceError("INVALID_REQUEST", `文档参数或类型不正确：${detail}`);
  }
  if (errcode === 60020) {
    return new ServiceError("WECOM_API_ERROR", `企业可信 IP 未配置：${detail}`);
  }
  return new ServiceError("WECOM_API_ERROR", detail.slice(0, 256));
}
