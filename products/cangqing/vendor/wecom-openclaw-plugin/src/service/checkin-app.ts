import { ServiceError } from "./errors.js";

/**
 * 自建应用（app-plane）打卡接口客户端。
 *
 * 官方「打卡」对自建应用开放以下服务端接口，均为 `POST /cgi-bin/*`：
 * - 打卡规则：获取企业规则 / 获取员工规则 / 创建 / 修改 / 清空数组字段 / 删除；
 * - 打卡数据：获取打卡记录 / 日报 / 月报 / 设备原始打卡数据；
 * - 排班：获取排班信息 / 设置排班；
 * - 写入：补卡 / 添加打卡记录 / 录入人脸。
 *
 * 权限约束：应用需在企业微信管理端「打卡 - 可调用接口的应用」中。
 * 这里只做协议层：拼路径、带 access_token、POST JSON、解析 errcode、
 * token 失效重试一次；参数语义由上层工具按官方字段透传。
 */

const BASE_URL = "https://qyapi.weixin.qq.com";
const DEFAULT_TIMEOUT_MS = 30_000;
const TOKEN_EXPIRED_CODES = new Set([40014, 42001, 42007]);
const MAX_ERROR_TEXT = 256;

export type CheckinAppClient = {
  call(path: string, body: Record<string, unknown>): Promise<Record<string, unknown>>;
};

export type HttpCheckinAppOptions = {
  corpId: string;
  appSecret: string;
  /** 复用 WeComClient 的 token 缓存；forceRefresh=true 时强刷 */
  tokenProvider: (forceRefresh?: boolean) => Promise<string>;
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
  baseUrl?: string;
};

export function createHttpCheckinAppClient(options: HttpCheckinAppOptions): CheckinAppClient {
  if (!options.corpId?.trim() || !options.appSecret?.trim()) {
    throw new Error("自建应用打卡客户端需要 corpId 与 appSecret");
  }
  if (typeof options.tokenProvider !== "function") {
    throw new Error("自建应用打卡客户端需要 tokenProvider");
  }
  return new HttpCheckinAppClient(options);
}

class HttpCheckinAppClient implements CheckinAppClient {
  private readonly tokenProvider: (forceRefresh?: boolean) => Promise<string>;
  private readonly fetchImpl: typeof fetch;
  private readonly timeoutMs: number;
  private readonly baseUrl: string;

  constructor(options: HttpCheckinAppOptions) {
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
      throw new ServiceError("WECOM_API_ERROR", `请求企微打卡接口失败：${message}`);
    }

    if (response.status === 401 || response.status === 403) {
      throw new ServiceError(
        "FORBIDDEN_SCOPE",
        "企微打卡接口返回 401/403，请检查应用是否已加入「打卡-可调用接口的应用」",
      );
    }
    if (!response.ok) {
      throw new ServiceError("WECOM_API_ERROR", `企微打卡接口返回 HTTP ${response.status}`);
    }

    let payload: Record<string, unknown>;
    try {
      const parsed = (await response.json()) as unknown;
      payload =
        parsed && typeof parsed === "object" && !Array.isArray(parsed)
          ? (parsed as Record<string, unknown>)
          : {};
    } catch {
      throw new ServiceError("WECOM_API_ERROR", "企微打卡接口返回非 JSON 响应");
    }

    const errcode = typeof payload.errcode === "number" ? payload.errcode : 0;
    if (errcode === 0) return payload;

    if (!retried && TOKEN_EXPIRED_CODES.has(errcode)) {
      return this.request(path, body, true);
    }
    throw mapCheckinError(errcode, typeof payload.errmsg === "string" ? payload.errmsg : undefined);
  }
}

/** 官方错误码 → 服务稳定错误码；未知错误保留原始 errmsg 便于排查 */
export function mapCheckinError(errcode: number, errmsg?: string): ServiceError {
  const detail = (errmsg?.trim() || `企微打卡接口错误 ${errcode}`).slice(0, MAX_ERROR_TEXT);
  if (errcode === 45009) {
    return new ServiceError("RATE_LIMITED", `企微打卡接口限流：${detail}`);
  }
  if (errcode === 48002) {
    return new ServiceError("FORBIDDEN_SCOPE", `应用无打卡接口权限：${detail}`, {
      next_action:
        "在企业微信管理端「应用管理-打卡-API」把本应用加入「打卡-可调用接口的应用」",
    });
  }
  if (errcode === 60020) {
    return new ServiceError("WECOM_API_ERROR", `IP 不在企业微信可信 IP 白名单（60020）：${detail}`, {
      next_action: "把服务出口 IP 加入企微可信 IP，或配置固定出口代理",
    });
  }
  if (errcode === 301071) {
    return new ServiceError("WECOM_API_ERROR", `企业内存在相似人脸，已按覆盖逻辑录入：${detail}`, {
      next_action: "如非本人，请到管理后台核对后再重新录入",
    });
  }
  if (
    errcode === 301021 ||
    errcode === 301025 ||
    errcode === 301069 ||
    errcode === 301072 ||
    errcode === 301075 ||
    errcode === 40003
  ) {
    return new ServiceError("INVALID_REQUEST", `打卡参数或成员无效：${detail}`);
  }
  return new ServiceError("WECOM_API_ERROR", detail);
}
