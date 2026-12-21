import { ServiceError } from "./errors.js";
import type {
  KfAccount,
  KfClient,
  KfInboundMessage,
  KfMediaType,
  KfMediaDownload,
  KfSendMediaInput,
  KfSendResult,
  KfSendTextInput,
  KfServiceStateValue,
  KfState,
  KfStateInput,
  KfSyncInput,
  KfSyncResult,
  KfTransferInput,
} from "./kf.js";

/**
 * 微信客服 HTTP 实现（官方 kf 接口）。
 *
 * - access_token 用「微信客服」secret 获取，与应用 secret 不是同一个凭据
 * - 发消息：POST /cgi-bin/kf/send_msg
 * - 查询会话状态：POST /cgi-bin/kf/service_state/get
 * - 转人工/变更接待：POST /cgi-bin/kf/service_state/trans
 *
 * 端点来自官方 kf 接口文档；未做真实账号联调时只保证协议与错误映射正确。
 */

const DEFAULT_BASE_URL = "https://qyapi.weixin.qq.com";
const TOKEN_EARLY_REFRESH_MS = 60_000;
const REQUEST_TIMEOUT_MS = 15_000;
const TEXT_MAX_BYTES = 2048;
const KF_MEDIA_TYPES: KfMediaType[] = ["image", "voice", "video", "file"];
const TOKEN_INVALID_CODES = new Set([40014, 42001]);

type ApiResponse = { errcode: number; errmsg?: string; [key: string]: unknown };

export type HttpKfClientOptions = {
  corpId: string;
  secret: string;
  baseUrl?: string;
  fetchImpl?: typeof fetch;
  now?: () => number;
  timeoutMs?: number;
};

export function createHttpKfClient(options: HttpKfClientOptions): KfClient {
  if (!options.corpId?.trim() || !options.secret?.trim()) {
    throw new Error("微信客服客户端需要 WECOM_CORP_ID 与 WECOM_KF_SECRET");
  }
  return new HttpKfClient(options);
}

class HttpKfClient implements KfClient {
  private readonly baseUrl: string;
  private readonly fetchImpl: typeof fetch;
  private readonly now: () => number;
  private readonly timeoutMs: number;
  private readonly corpId: string;
  private readonly secret: string;
  private token: { value: string; expiresAt: number } | null = null;
  private tokenInflight: Promise<string> | null = null;

  constructor(options: HttpKfClientOptions) {
    this.baseUrl = (options.baseUrl ?? DEFAULT_BASE_URL).replace(/\/+$/, "");
    this.fetchImpl = options.fetchImpl ?? fetch;
    this.now = options.now ?? Date.now;
    this.timeoutMs = options.timeoutMs ?? REQUEST_TIMEOUT_MS;
    this.corpId = options.corpId;
    this.secret = options.secret;
  }

  async getServiceState(input: KfStateInput): Promise<KfState> {
    const json = await this.call("/cgi-bin/kf/service_state/get", {
      open_kfid: input.openKfId,
      external_userid: input.externalUserId,
    });
    return toState(json);
  }

  async listAccounts(input: { offset?: number; limit?: number } = {}): Promise<KfAccount[]> {
    const json = await this.call(
      "/cgi-bin/kf/account/list",
      { offset: input.offset ?? 0, limit: input.limit ?? 100 },
      "GET",
    );
    const list = Array.isArray(json.account_list) ? json.account_list : [];
    return list
      .map((item) => {
        const record = (item ?? {}) as Record<string, unknown>;
        const openKfId = String(record.open_kfid ?? record.open_kf_id ?? "").trim();
        if (!openKfId) return null;
        const name = String(record.name ?? "").trim();
        const avatar = String(record.avatar ?? "").trim();
        return {
          openKfId,
          ...(name ? { name } : {}),
          ...(avatar ? { avatar } : {}),
        } satisfies KfAccount;
      })
      .filter((item): item is KfAccount => Boolean(item));
  }

  async sendText(input: KfSendTextInput): Promise<KfSendResult> {
    if (!input.text.trim()) {
      throw new ServiceError("INVALID_REQUEST", "客服消息内容不能为空");
    }
    if (Buffer.byteLength(input.text, "utf8") > TEXT_MAX_BYTES) {
      throw new ServiceError("INVALID_REQUEST", `客服文本超过 ${TEXT_MAX_BYTES} 字节，请先分片`);
    }
    const json = await this.call("/cgi-bin/kf/send_msg", {
      touser: input.externalUserId,
      open_kfid: input.openKfId,
      msgtype: "text",
      text: { content: input.text },
    });
    return typeof json.msgid === "string" ? { msgId: json.msgid } : {};
  }

  async sendMedia(input: KfSendMediaInput): Promise<KfSendResult> {
    const mediaId = input.mediaId.trim();
    if (!mediaId) {
      throw new ServiceError("INVALID_REQUEST", "media_id 不能为空");
    }
    if (!KF_MEDIA_TYPES.includes(input.mediaType)) {
      throw new ServiceError("INVALID_REQUEST", "media_type 必须是 image/voice/video/file");
    }
    const body: Record<string, unknown> = {
      touser: input.externalUserId,
      open_kfid: input.openKfId,
      msgtype: input.mediaType,
    };
    if (input.mediaType === "video") {
      body.video = {
        media_id: mediaId,
        ...(input.title ? { title: input.title } : {}),
        ...(input.description ? { description: input.description } : {}),
      };
    } else {
      body[input.mediaType] = { media_id: mediaId };
    }
    const json = await this.call("/cgi-bin/kf/send_msg", body);
    return typeof json.msgid === "string" ? { msgId: json.msgid } : {};
  }

  async transfer(input: KfTransferInput): Promise<KfState> {
    assertState(input.serviceState);
    if (input.serviceState === 3 && !input.servicerUserId) {
      throw new ServiceError("INVALID_REQUEST", "转人工（service_state=3）必须指定 servicer_userid");
    }
    const json = await this.call("/cgi-bin/kf/service_state/trans", {
      open_kfid: input.openKfId,
      external_userid: input.externalUserId,
      service_state: input.serviceState,
      ...(input.servicerUserId ? { servicer_userid: input.servicerUserId } : {}),
    });
    return toState(json);
  }

  async syncMessages(input: KfSyncInput): Promise<KfSyncResult> {
    const limit = Math.min(Math.max(Math.trunc(input.limit ?? 1000), 1), 1000);
    const json = await this.call("/cgi-bin/kf/sync_msg", {
      ...(input.cursor ? { cursor: input.cursor } : {}),
      ...(input.token ? { token: input.token } : {}),
      limit,
    });
    const list = Array.isArray(json.msg_list) ? json.msg_list : [];
    const messages: KfInboundMessage[] = [];
    for (const raw of list) {
      const message = toInboundMessage(raw);
      if (message) messages.push(message);
    }
    return {
      messages,
      nextCursor:
        typeof json.next_cursor === "string" ? json.next_cursor : (input.cursor ?? ""),
      hasMore: json.has_more === true,
    };
  }

  /** 客服媒体下载：GET /cgi-bin/kf/media/get，成功返回二进制，失败返回 JSON errcode */
  async downloadMedia(input: { mediaId: string }): Promise<KfMediaDownload> {
    const mediaId = input.mediaId.trim();
    if (!mediaId) {
      throw new ServiceError("INVALID_REQUEST", "media_id 不能为空");
    }
    for (let attempt = 0; attempt < 2; attempt += 1) {
      const token = await this.getToken();
      const url = `${this.baseUrl}/cgi-bin/kf/media/get?access_token=${encodeURIComponent(
        token,
      )}&media_id=${encodeURIComponent(mediaId)}`;
      let response: Response;
      try {
        response = await this.fetchImpl(url, { signal: AbortSignal.timeout(this.timeoutMs) });
      } catch (err) {
        throw new ServiceError(
          "WECOM_API_ERROR",
          `下载客服媒体失败：${err instanceof Error ? err.message : String(err)}`,
        );
      }
      if (!response.ok) {
        throw new ServiceError("WECOM_API_ERROR", `客服媒体接口返回 HTTP ${response.status}`);
      }
      const contentType = response.headers.get("content-type") ?? "";
      if (!contentType.includes("application/json")) {
        const buffer = Buffer.from(await response.arrayBuffer());
        return {
          buffer,
          ...(contentType ? { contentType: contentType.split(";")[0]!.trim() } : {}),
          ...(response.headers.get("content-disposition")?.match(/filename="?([^";]+)"?/)?.[1]
            ? { filename: response.headers.get("content-disposition")!.match(/filename="?([^";]+)"?/)![1] }
            : {}),
        };
      }
      const json = (await response.json()) as ApiResponse;
      if (json.errcode === 0) {
        throw new ServiceError("WECOM_API_ERROR", "客服媒体接口返回 JSON 但缺少二进制内容");
      }
      if (TOKEN_INVALID_CODES.has(json.errcode) && attempt === 0) {
        this.token = null;
        continue;
      }
      throw mapApiError(json.errcode, json.errmsg);
    }
    throw new ServiceError("WECOM_API_ERROR", "客服媒体下载失败");
  }

  /** 通用调用：GET 走 query，POST 走 JSON body；token 失效自动重试一次 */
  async call(
    path: string,
    body: Record<string, unknown> = {},
    method: "GET" | "POST" = "POST",
  ): Promise<Record<string, unknown>> {
    return this.request(path, body, method, false);
  }

  private async request(
    path: string,
    body: Record<string, unknown>,
    method: "GET" | "POST",
    retried: boolean,
  ): Promise<ApiResponse> {
    const token = await this.getToken();
    const url = new URL(`${this.baseUrl}${path}`);
    url.searchParams.set("access_token", token);
    if (method === "GET") {
      for (const [key, value] of Object.entries(body)) {
        if (value === undefined || value === null) continue;
        url.searchParams.set(key, String(value));
      }
    }

    let response: Response;
    try {
      response = await this.fetchImpl(url.toString(), {
        method,
        ...(method === "POST"
          ? {
              headers: { "content-type": "application/json" },
              body: JSON.stringify(body),
            }
          : {}),
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch (err) {
      throw new ServiceError(
        "WECOM_API_ERROR",
        `请求微信客服接口失败：${err instanceof Error ? err.message : String(err)}`,
      );
    }
    if (!response.ok) {
      throw new ServiceError("WECOM_API_ERROR", `微信客服接口返回 HTTP ${response.status}`);
    }

    let json: ApiResponse;
    try {
      json = (await response.json()) as ApiResponse;
    } catch {
      throw new ServiceError("WECOM_API_ERROR", "微信客服接口返回非 JSON 响应");
    }
    if (json.errcode === 0) return json;

    if (TOKEN_INVALID_CODES.has(json.errcode) && !retried) {
      this.token = null;
      return this.request(path, body, method, true);
    }
    throw mapApiError(json.errcode, json.errmsg);
  }

  private async getToken(): Promise<string> {
    const cached = this.token;
    if (cached && cached.expiresAt > this.now()) return cached.value;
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
      response = await this.fetchImpl(url, {
        method: "GET",
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch (err) {
      throw new ServiceError(
        "WECOM_TOKEN_FAILED",
        `获取微信客服 access_token 失败：${err instanceof Error ? err.message : String(err)}`,
      );
    }
    if (!response.ok) {
      throw new ServiceError("WECOM_TOKEN_FAILED", `获取微信客服 access_token 返回 HTTP ${response.status}`);
    }
    const json = (await response.json()) as ApiResponse & { access_token?: string; expires_in?: number };
    if (json.errcode !== 0 || !json.access_token) {
      throw new ServiceError(
        "WECOM_TOKEN_FAILED",
        `获取微信客服 access_token 失败：${json.errcode} ${json.errmsg ?? ""}`.trim(),
      );
    }
    const expiresIn = typeof json.expires_in === "number" ? json.expires_in : 7200;
    this.token = {
      value: json.access_token,
      expiresAt: this.now() + Math.max(60, expiresIn) * 1000 - TOKEN_EARLY_REFRESH_MS,
    };
    return json.access_token;
  }
}

function toInboundMessage(raw: unknown): KfInboundMessage | null {
  if (!raw || typeof raw !== "object") return null;
  const msg = raw as Record<string, unknown>;
  const msgId = String(msg.msgid ?? "").trim();
  const openKfId = String(msg.open_kfid ?? "").trim();
  const externalUserId = String(msg.external_userid ?? "").trim();
  if (!msgId || !openKfId || !externalUserId) return null;
  const msgType = String(msg.msgtype ?? "unknown").toLowerCase();
  const sendTime = Number(msg.send_time);
  const media = extractMedia(msgType, msg);
  return {
    msgId,
    openKfId,
    externalUserId,
    origin: Number(msg.origin ?? 3),
    msgType,
    text: extractText(msgType, msg),
    ...(media ? { media } : {}),
    ...(Number.isFinite(sendTime) ? { sendTime } : {}),
  };
}

/** 图片/语音/视频/文件消息提取媒体信息；file 附带 filename */
function extractMedia(msgType: string, msg: Record<string, unknown>) {
  if (msgType !== "image" && msgType !== "voice" && msgType !== "video" && msgType !== "file") {
    return undefined;
  }
  const body = msg[msgType] as { media_id?: unknown; filename?: unknown } | undefined;
  const mediaId = typeof body?.media_id === "string" ? body.media_id.trim() : "";
  if (!mediaId) return undefined;
  const fileName = typeof body?.filename === "string" ? body.filename.trim() : "";
  return {
    mediaId,
    mediaType: msgType as KfMediaType,
    ...(fileName ? { fileName } : {}),
  };
}

/** 客服消息统一转成可分发文本；未知类型保留占位，不丢事件 */
function extractText(msgType: string, msg: Record<string, unknown>): string {
  switch (msgType) {
    case "text": {
      const text = msg.text as { content?: unknown } | undefined;
      return typeof text?.content === "string" ? text.content : "";
    }
    case "image":
      return "[图片]";
    case "voice":
      return "[语音]";
    case "video":
      return "[视频]";
    case "file":
      return "[文件]";
    case "location": {
      const location = msg.location as { name?: unknown; address?: unknown } | undefined;
      const name = typeof location?.name === "string" ? location.name : "";
      const address = typeof location?.address === "string" ? location.address : "";
      return `[位置] ${name}${address ? ` ${address}` : ""}`.trim();
    }
    case "link": {
      const link = msg.link as { title?: unknown; url?: unknown } | undefined;
      const title = typeof link?.title === "string" ? link.title : "";
      const url = typeof link?.url === "string" ? link.url : "";
      return `[链接] ${title}${url ? ` ${url}` : ""}`.trim();
    }
    default:
      return `[${msgType || "未知消息"}]`;
  }
}

function toState(json: Record<string, unknown>): KfState {
  const state = Number(json.service_state);
  if (!Number.isInteger(state) || state < 0 || state > 4) {
    throw new ServiceError("WECOM_API_ERROR", `微信客服返回了未知会话状态：${String(json.service_state)}`);
  }
  return {
    serviceState: state,
    ...(typeof json.servicer_userid === "string" && json.servicer_userid
      ? { servicerUserId: json.servicer_userid }
      : {}),
  };
}

function assertState(value: number): asserts value is KfServiceStateValue {
  if (!Number.isInteger(value) || value < 0 || value > 4) {
    throw new ServiceError("INVALID_REQUEST", "service_state 必须是 0-4 的整数");
  }
}

function mapApiError(errcode: number, errmsg?: string): ServiceError {
  const message = errmsg?.trim() || `微信客服接口错误 ${errcode}`;
  if (errcode === 48002 || errcode === 60020) {
    return new ServiceError("FORBIDDEN_RESOURCE", `微信客服权限或 IP 未配置：${message}`);
  }
  return new ServiceError("WECOM_API_ERROR", `微信客服接口错误 ${errcode}：${message}`);
}
