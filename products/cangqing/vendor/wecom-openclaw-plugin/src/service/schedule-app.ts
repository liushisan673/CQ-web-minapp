import { ServiceError } from "./errors.js";

/**
 * 自建应用（app-plane）日程接口客户端。
 *
 * 官方日程接口分为两组：
 * - 日历：`/cgi-bin/oa/calendar/*`，应用创建/更新/查询/删除自己创建的日历；
 * - 日程：`/cgi-bin/oa/schedule/*`，应用在日历中创建、更新、取消日程与增减参与者。
 *
 * 这里只做协议层：拼路径、带 access_token、POST JSON、解析 errcode、
 * token 失效重试一次。参数语义由上层工具按官方字段透传。
 */

const BASE_URL = "https://qyapi.weixin.qq.com";
const DEFAULT_TIMEOUT_MS = 30_000;
const TOKEN_EXPIRED_CODES = new Set([40014, 42001, 42007]);
const MAX_ERROR_TEXT = 256;

export type ScheduleAppClient = {
  call(
    path: string,
    params: Record<string, unknown>,
    method?: "GET" | "POST",
  ): Promise<Record<string, unknown>>;
};

export type HttpScheduleAppOptions = {
  corpId: string;
  appSecret: string;
  /** 复用 WeComClient 的 token 缓存；forceRefresh=true 时强刷 */
  tokenProvider: (forceRefresh?: boolean) => Promise<string>;
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
  baseUrl?: string;
};

export function createHttpScheduleAppClient(options: HttpScheduleAppOptions): ScheduleAppClient {
  if (!options.corpId?.trim() || !options.appSecret?.trim()) {
    throw new Error("自建应用日程客户端需要 corpId 与 appSecret");
  }
  if (typeof options.tokenProvider !== "function") {
    throw new Error("自建应用日程客户端需要 tokenProvider");
  }
  return new HttpScheduleAppClient(options);
}

class HttpScheduleAppClient implements ScheduleAppClient {
  private readonly tokenProvider: (forceRefresh?: boolean) => Promise<string>;
  private readonly fetchImpl: typeof fetch;
  private readonly timeoutMs: number;
  private readonly baseUrl: string;

  constructor(options: HttpScheduleAppOptions) {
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
      throw new ServiceError("WECOM_API_ERROR", `请求企微日程接口失败：${message}`);
    }

    if (response.status === 401 || response.status === 403) {
      throw new ServiceError(
        "FORBIDDEN_SCOPE",
        "企微日程接口返回 401/403，请检查应用是否已加入「协作-日程-可调用接口的应用」",
      );
    }
    if (!response.ok) {
      throw new ServiceError("WECOM_API_ERROR", `企微日程接口返回 HTTP ${response.status}`);
    }

    let payload: Record<string, unknown>;
    try {
      const parsed = (await response.json()) as unknown;
      payload =
        parsed && typeof parsed === "object" && !Array.isArray(parsed)
          ? (parsed as Record<string, unknown>)
          : {};
    } catch {
      throw new ServiceError("WECOM_API_ERROR", "企微日程接口返回非 JSON 响应");
    }

    const errcode = typeof payload.errcode === "number" ? payload.errcode : 0;
    if (errcode === 0) return payload;

    if (!retried && TOKEN_EXPIRED_CODES.has(errcode)) {
      return this.request(path, params, method, true);
    }
    throw mapScheduleError(errcode, typeof payload.errmsg === "string" ? payload.errmsg : undefined);
  }
}

/** 官方错误码 → 服务稳定错误码；未知错误保留原始 errmsg 便于排查 */
export function mapScheduleError(errcode: number, errmsg?: string): ServiceError {
  const detail = (errmsg?.trim() || `企微日程接口错误 ${errcode}`).slice(0, MAX_ERROR_TEXT);
  if (errcode === 45009) {
    return new ServiceError("RATE_LIMITED", `企微日程接口限流：${detail}`);
  }
  if (errcode === 48002) {
    return new ServiceError("FORBIDDEN_SCOPE", `应用无日程接口权限：${detail}`, {
      next_action: "在企业微信管理端「协作-日程」配置「可调用接口的应用」把本应用加入可调用列表",
    });
  }
  if (errcode === 60020) {
    return new ServiceError("WECOM_API_ERROR", `IP 不在企业微信可信 IP 白名单（60020）：${detail}`, {
      next_action: "把服务出口 IP 加入企微可信 IP，或配置固定出口代理",
    });
  }
  if (errcode === 90482) {
    return new ServiceError("INVALID_REQUEST", `op_start_time 未匹配重复日程的任一周期：${detail}`);
  }
  if (errcode === 90484) {
    return new ServiceError("INVALID_REQUEST", `仅修改/仅取消此日程时不能指定重复日程：${detail}`);
  }
  if (errcode === 90485) {
    return new ServiceError("INVALID_REQUEST", `非重复日程不支持 op_mode=1/2：${detail}`);
  }
  if (errcode === 40003 || errcode === 301085) {
    return new ServiceError("INVALID_REQUEST", `日程成员或参数无效：${detail}`);
  }
  return new ServiceError("WECOM_API_ERROR", detail);
}
