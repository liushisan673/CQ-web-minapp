import { ServiceError } from "./errors.js";

/**
 * 自建应用（app-plane）会议接口客户端。
 *
 * 官方「预约会议基础管理」开放五个接口，均为 `POST /cgi-bin/meeting/*`：
 * - create：创建预约会议；
 * - update：修改预约会议；
 * - cancel：取消预约会议；
 * - get_info：获取会议详情；
 * - get_user_meetingid：获取成员在指定时间内的会议 ID 列表。
 *
 * 权限约束：应用只能操作本应用创建的会议，且需在企业微信管理端
 * 「协作-会议-API」把应用加入「可调用接口的应用」。
 * 这里只做协议层：拼路径、带 access_token、POST JSON、解析 errcode、
 * token 失效重试一次；参数语义由上层工具按官方字段透传。
 */

const BASE_URL = "https://qyapi.weixin.qq.com";
const DEFAULT_TIMEOUT_MS = 30_000;
const TOKEN_EXPIRED_CODES = new Set([40014, 42001, 42007]);
const MAX_ERROR_TEXT = 256;

export type MeetingAppClient = {
  call(path: string, body: Record<string, unknown>): Promise<Record<string, unknown>>;
};

export type HttpMeetingAppOptions = {
  corpId: string;
  appSecret: string;
  /** 复用 WeComClient 的 token 缓存；forceRefresh=true 时强刷 */
  tokenProvider: (forceRefresh?: boolean) => Promise<string>;
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
  baseUrl?: string;
};

export function createHttpMeetingAppClient(options: HttpMeetingAppOptions): MeetingAppClient {
  if (!options.corpId?.trim() || !options.appSecret?.trim()) {
    throw new Error("自建应用会议客户端需要 corpId 与 appSecret");
  }
  if (typeof options.tokenProvider !== "function") {
    throw new Error("自建应用会议客户端需要 tokenProvider");
  }
  return new HttpMeetingAppClient(options);
}

class HttpMeetingAppClient implements MeetingAppClient {
  private readonly tokenProvider: (forceRefresh?: boolean) => Promise<string>;
  private readonly fetchImpl: typeof fetch;
  private readonly timeoutMs: number;
  private readonly baseUrl: string;

  constructor(options: HttpMeetingAppOptions) {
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
      throw new ServiceError("WECOM_API_ERROR", `请求企微会议接口失败：${message}`);
    }

    if (response.status === 401 || response.status === 403) {
      throw new ServiceError(
        "FORBIDDEN_SCOPE",
        "企微会议接口返回 401/403，请检查应用是否已加入「协作-会议-API-可调用接口的应用」",
      );
    }
    if (!response.ok) {
      throw new ServiceError("WECOM_API_ERROR", `企微会议接口返回 HTTP ${response.status}`);
    }

    let payload: Record<string, unknown>;
    try {
      const parsed = (await response.json()) as unknown;
      payload =
        parsed && typeof parsed === "object" && !Array.isArray(parsed)
          ? (parsed as Record<string, unknown>)
          : {};
    } catch {
      throw new ServiceError("WECOM_API_ERROR", "企微会议接口返回非 JSON 响应");
    }

    const errcode = typeof payload.errcode === "number" ? payload.errcode : 0;
    if (errcode === 0) return payload;

    if (!retried && TOKEN_EXPIRED_CODES.has(errcode)) {
      return this.request(path, body, true);
    }
    throw mapMeetingError(errcode, typeof payload.errmsg === "string" ? payload.errmsg : undefined);
  }
}

/** 官方错误码 → 服务稳定错误码；未知错误保留原始 errmsg 便于排查 */
export function mapMeetingError(errcode: number, errmsg?: string): ServiceError {
  const detail = (errmsg?.trim() || `企微会议接口错误 ${errcode}`).slice(0, MAX_ERROR_TEXT);
  if (errcode === 45009) {
    return new ServiceError("RATE_LIMITED", `企微会议接口限流：${detail}`);
  }
  if (errcode === 48002) {
    return new ServiceError("FORBIDDEN_SCOPE", `应用无会议接口权限：${detail}`, {
      next_action:
        "在企业微信管理端「协作-会议-API」把本应用加入「可调用接口的应用」；应用只能操作本应用创建的会议",
    });
  }
  if (errcode === 60020) {
    return new ServiceError("WECOM_API_ERROR", `IP 不在企业微信可信 IP 白名单（60020）：${detail}`, {
      next_action: "把服务出口 IP 加入企微可信 IP，或配置固定出口代理",
    });
  }
  if (errcode === 40003 || errcode === 40058) {
    return new ServiceError("INVALID_REQUEST", `会议成员或参数无效：${detail}`);
  }
  if (errcode === 90602) {
    return new ServiceError("MEETING_ID_INVALID", `无效会议 ID（90602）：${detail}`, {
      next_action:
        "确认 meetingid 来自本应用的会议创建结果；不要传 9 位会议号，也不要用日程里的 meeting_id；" +
        "应用只能操作本应用创建的会议，可用 wecom-resource.resolve（type=meeting）按会议名称从创建台账取回正确 ID",
    });
  }
  return new ServiceError("WECOM_API_ERROR", detail);
}
