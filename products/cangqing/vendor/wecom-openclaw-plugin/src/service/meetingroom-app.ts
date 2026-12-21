import { ServiceError } from "./errors.js";

/**
 * 自建应用（app-plane）会议室接口客户端。
 *
 * 官方「会议室」分为两组，共十个接口，均为 `POST /cgi-bin/oa/meetingroom/*`：
 * - 会议室管理：add / list / edit / del；
 * - 会议室预定：get_booking_info / book / book_by_schedule / book_by_meeting /
 *   cancel_book / bookinfo/get。
 *
 * 权限约束：需在企业微信管理端「应用管理-会议室-可调用接口的应用」把本应用
 * 加入可调用列表；代开发与第三方应用暂不支持。
 * 这里只做协议层：拼路径、带 access_token、POST JSON、解析 errcode、
 * token 失效重试一次；参数语义由上层工具按官方字段透传。
 */

const BASE_URL = "https://qyapi.weixin.qq.com";
const DEFAULT_TIMEOUT_MS = 30_000;
const TOKEN_EXPIRED_CODES = new Set([40014, 42001, 42007]);
const MAX_ERROR_TEXT = 256;

export type MeetingRoomAppClient = {
  call(path: string, body: Record<string, unknown>): Promise<Record<string, unknown>>;
};

export type HttpMeetingRoomAppOptions = {
  corpId: string;
  appSecret: string;
  /** 复用 WeComClient 的 token 缓存；forceRefresh=true 时强刷 */
  tokenProvider: (forceRefresh?: boolean) => Promise<string>;
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
  baseUrl?: string;
};

export function createHttpMeetingRoomAppClient(
  options: HttpMeetingRoomAppOptions,
): MeetingRoomAppClient {
  if (!options.corpId?.trim() || !options.appSecret?.trim()) {
    throw new Error("自建应用会议室客户端需要 corpId 与 appSecret");
  }
  if (typeof options.tokenProvider !== "function") {
    throw new Error("自建应用会议室客户端需要 tokenProvider");
  }
  return new HttpMeetingRoomAppClient(options);
}

class HttpMeetingRoomAppClient implements MeetingRoomAppClient {
  private readonly tokenProvider: (forceRefresh?: boolean) => Promise<string>;
  private readonly fetchImpl: typeof fetch;
  private readonly timeoutMs: number;
  private readonly baseUrl: string;

  constructor(options: HttpMeetingRoomAppOptions) {
    this.tokenProvider = options.tokenProvider;
    this.fetchImpl = options.fetchImpl ?? fetch;
    this.timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
    this.baseUrl = (options.baseUrl ?? BASE_URL).replace(/\/+$/, "");
  }

  async call(path: string, body: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request(path, body, false);
  }

  private async request(
    path: string,
    body: Record<string, unknown>,
    retried: boolean,
  ): Promise<Record<string, unknown>> {
    const token = await this.tokenProvider(retried);
    const url = new URL(`${this.baseUrl}${path}`);
    url.searchParams.set("access_token", token);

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
      throw new ServiceError("WECOM_API_ERROR", `请求企微会议室接口失败：${message}`);
    }

    if (response.status === 401 || response.status === 403) {
      throw new ServiceError(
        "FORBIDDEN_SCOPE",
        "企微会议室接口返回 401/403，请检查应用是否已加入「应用管理-会议室-可调用接口的应用」",
      );
    }
    if (!response.ok) {
      throw new ServiceError("WECOM_API_ERROR", `企微会议室接口返回 HTTP ${response.status}`);
    }

    let payload: Record<string, unknown>;
    try {
      const parsed = (await response.json()) as unknown;
      payload =
        parsed && typeof parsed === "object" && !Array.isArray(parsed)
          ? (parsed as Record<string, unknown>)
          : {};
    } catch {
      throw new ServiceError("WECOM_API_ERROR", "企微会议室接口返回非 JSON 响应");
    }

    const errcode = typeof payload.errcode === "number" ? payload.errcode : 0;
    if (errcode === 0) return payload;

    if (!retried && TOKEN_EXPIRED_CODES.has(errcode)) {
      return this.request(path, body, true);
    }
    throw mapMeetingRoomError(errcode, typeof payload.errmsg === "string" ? payload.errmsg : undefined);
  }
}

/** 官方错误码 → 服务稳定错误码；未知错误保留原始 errmsg 便于排查 */
export function mapMeetingRoomError(errcode: number, errmsg?: string): ServiceError {
  const detail = (errmsg?.trim() || `企微会议室接口错误 ${errcode}`).slice(0, MAX_ERROR_TEXT);
  if (errcode === 45009) {
    return new ServiceError("RATE_LIMITED", `企微会议室接口限流：${detail}`);
  }
  if (errcode === 48002) {
    return new ServiceError("FORBIDDEN_SCOPE", `应用无会议室接口权限：${detail}`, {
      next_action:
        "在企业微信管理端「应用管理-会议室-可调用接口的应用」把本应用加入可调用列表（代开发/第三方应用暂不支持）",
    });
  }
  if (errcode === 60020) {
    return new ServiceError("WECOM_API_ERROR", `IP 不在企业微信可信 IP 白名单（60020）：${detail}`, {
      next_action: "把服务出口 IP 加入企微可信 IP，或配置固定出口代理",
    });
  }
  if (errcode === 40003 || errcode === 40058) {
    return new ServiceError("INVALID_REQUEST", `会议室成员或参数无效：${detail}`);
  }
  return new ServiceError("WECOM_API_ERROR", detail);
}
