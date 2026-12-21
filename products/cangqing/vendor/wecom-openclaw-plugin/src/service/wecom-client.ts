import type { ServiceConfig } from "./config.js";
import { ServiceError } from "./errors.js";
import { metrics } from "./metrics.js";
import { splitTextByBytes } from "./text.js";

/**
 * 服务自带的官方端点与限制。
 * 刻意不引用插件侧常量，保证移除 OpenClaw 插件后服务仍可独立编译运行。
 */
const API_ENDPOINTS = {
  GET_TOKEN: "https://qyapi.weixin.qq.com/cgi-bin/gettoken",
  SEND_MESSAGE: "https://qyapi.weixin.qq.com/cgi-bin/message/send",
  SEND_APPCHAT: "https://qyapi.weixin.qq.com/cgi-bin/appchat/send",
  MEDIA_UPLOAD: "https://qyapi.weixin.qq.com/cgi-bin/media/upload",
  MEDIA_GET: "https://qyapi.weixin.qq.com/cgi-bin/media/get",
} as const;

const LIMITS = {
  TEXT_MAX_BYTES: 2048,
  TOKEN_REFRESH_BUFFER_MS: 60_000,
  REQUEST_TIMEOUT_MS: 15_000,
  MEDIA_MAX_BYTES: {
    image: 10 * 1024 * 1024,
    voice: 2 * 1024 * 1024,
    video: 10 * 1024 * 1024,
    file: 20 * 1024 * 1024,
  },
} as const;

const TOKEN_INVALID_CODES = new Set([40014, 42001]);

export type WeComMediaType = "image" | "voice" | "video" | "file";

export type DownloadMediaResult = {
  buffer: Buffer;
  contentType: string;
  filename?: string;
};

export type WeComClientOptions = {
  /** 测试注入；默认使用全局 fetch */
  fetchImpl?: typeof fetch;
};

type TokenCache = {
  token: string;
  expiresAt: number;
  refreshPromise: Promise<string> | null;
};

const tokenCaches = new Map<string, TokenCache>();

async function parseJsonResponse(res: Response): Promise<Record<string, unknown>> {
  try {
    const value = (await res.json()) as unknown;
    return value && typeof value === "object" && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : {};
  } catch {
    throw new ServiceError("WECOM_API_ERROR", "企微接口返回非 JSON 响应");
  }
}

function parseFilename(contentDisposition: string | null): string | undefined {
  if (!contentDisposition) return undefined;
  const encoded = /filename\*=UTF-8''([^;]+)/i.exec(contentDisposition)?.[1];
  if (encoded) {
    try {
      return decodeURIComponent(encoded);
    } catch {
      return encoded;
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(contentDisposition)?.[1];
  return plain?.trim() || undefined;
}

/** 企微应用凭证只用于调用官方接口，不能作为员工身份使用 */
export class WeComClient {
  constructor(
    private readonly config: ServiceConfig,
    private readonly options: WeComClientOptions = {},
  ) {}

  private get fetchImpl(): typeof fetch {
    return this.options.fetchImpl ?? fetch;
  }

  private cacheKey(): string {
    return `${this.config.corpId}:${this.config.agentId}`;
  }

  private tokenCache(): TokenCache {
    const key = this.cacheKey();
    let cache = tokenCaches.get(key);
    if (!cache) {
      cache = { token: "", expiresAt: 0, refreshPromise: null };
      tokenCaches.set(key, cache);
    }
    return cache;
  }

  private invalidateToken(): void {
    const cache = this.tokenCache();
    cache.token = "";
    cache.expiresAt = 0;
  }

  async getAccessToken(forceRefresh = false): Promise<string> {
    const cache = this.tokenCache();
    if (forceRefresh) this.invalidateToken();
    const now = Date.now();
    if (cache.token && cache.expiresAt > now + LIMITS.TOKEN_REFRESH_BUFFER_MS) {
      return cache.token;
    }
    if (cache.refreshPromise) return cache.refreshPromise;

    cache.refreshPromise = (async () => {
      try {
        const url = `${API_ENDPOINTS.GET_TOKEN}?corpid=${encodeURIComponent(this.config.corpId)}&corpsecret=${encodeURIComponent(this.config.appSecret)}`;
        const res = await this.fetchImpl(url, {
          signal: AbortSignal.timeout(LIMITS.REQUEST_TIMEOUT_MS),
        });
        const json = await parseJsonResponse(res);
        const accessToken = typeof json.access_token === "string" ? json.access_token : "";
        if (!accessToken) {
          throw new ServiceError(
            "WECOM_TOKEN_FAILED",
            `获取 access_token 失败：${String(json.errcode ?? "unknown")} ${String(json.errmsg ?? "")}`.trim(),
          );
        }
        const expiresIn = Number(json.expires_in ?? 7200);
        cache.token = accessToken;
        cache.expiresAt = Date.now() + (Number.isFinite(expiresIn) ? expiresIn : 7200) * 1000;
        return cache.token;
      } catch (err) {
        metrics.inc("wecom_token_failed_total");
        throw err;
      } finally {
        cache.refreshPromise = null;
      }
    })();

    return cache.refreshPromise;
  }

  private mapApiError(errcode: number, errmsg: string): ServiceError {
    metrics.inc("wecom_error_total", { code: String(errcode) });
    if (errcode === 45009) {
      return new ServiceError("RATE_LIMITED", `企微接口限流：${errcode} ${errmsg}`.trim());
    }
    if (errcode === 60020) {
      return new ServiceError(
        "WECOM_API_ERROR",
        "IP 不在企业微信可信 IP 白名单（60020）；请把服务出口 IP 加入企微可信 IP，或配置固定出口代理",
      );
    }
    return new ServiceError("WECOM_API_ERROR", `企微发送失败：${errcode} ${errmsg}`.trim());
  }

  private withToken(url: string, token: string): string {
    const separator = url.includes("?") ? "&" : "?";
    return `${url}${separator}access_token=${encodeURIComponent(token)}`;
  }

  /** 发送 JSON 请求；40014/42001 自动刷新 token 并重试一次 */
  private async postJson(
    endpoint: string,
    body: unknown,
    retried = false,
  ): Promise<Record<string, unknown>> {
    const token = await this.getAccessToken(retried);
    const res = await this.fetchImpl(this.withToken(endpoint, token), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(LIMITS.REQUEST_TIMEOUT_MS),
    });
    if (!res.ok) {
      throw new ServiceError("WECOM_API_ERROR", `企微接口返回 HTTP ${res.status}`);
    }
    const json = await parseJsonResponse(res);
    const errcode = Number(json.errcode ?? 0);
    if (errcode === 0) return json;
    if (TOKEN_INVALID_CODES.has(errcode) && !retried) {
      this.invalidateToken();
      return this.postJson(endpoint, body, true);
    }
    throw this.mapApiError(errcode, String(json.errmsg ?? ""));
  }

  /** 发送 multipart 请求；重试时重新构建 form，避免 body 被消费 */
  private async postForm(
    endpoint: string,
    buildForm: () => FormData,
    retried = false,
  ): Promise<Record<string, unknown>> {
    const token = await this.getAccessToken(retried);
    const res = await this.fetchImpl(this.withToken(endpoint, token), {
      method: "POST",
      body: buildForm(),
      signal: AbortSignal.timeout(LIMITS.REQUEST_TIMEOUT_MS),
    });
    if (!res.ok) {
      throw new ServiceError("WECOM_API_ERROR", `企微接口返回 HTTP ${res.status}`);
    }
    const json = await parseJsonResponse(res);
    const errcode = Number(json.errcode ?? 0);
    if (errcode === 0) return json;
    if (TOKEN_INVALID_CODES.has(errcode) && !retried) {
      this.invalidateToken();
      return this.postForm(endpoint, buildForm, true);
    }
    throw this.mapApiError(errcode, String(json.errmsg ?? ""));
  }

  /**
   * 发送文本/Markdown 消息。
   * 单聊走 message/send（需要 agentid），群聊走 appchat/send。
   */
  async sendMessage(params: {
    toUser?: string;
    chatId?: string;
    text: string;
    markdown?: boolean;
  }): Promise<{ chunks: number }> {
    const { toUser, chatId, text, markdown } = params;
    if (!toUser && !chatId) {
      throw new ServiceError("INVALID_REQUEST", "必须提供 toUser 或 chatId");
    }
    if (!text.trim()) {
      throw new ServiceError("INVALID_REQUEST", "消息内容为空");
    }
    const chunks = splitTextByBytes(text, LIMITS.TEXT_MAX_BYTES);
    for (const chunk of chunks) {
      await this.sendChunk({ toUser, chatId, text: chunk, markdown: Boolean(markdown) });
    }
    return { chunks: chunks.length };
  }

  private async sendChunk(params: {
    toUser?: string;
    chatId?: string;
    text: string;
    markdown: boolean;
  }): Promise<void> {
    const useChat = Boolean(params.chatId);
    const url = useChat ? API_ENDPOINTS.SEND_APPCHAT : API_ENDPOINTS.SEND_MESSAGE;

    const messageBody = params.markdown
      ? { msgtype: "markdown", markdown: { content: params.text } }
      : { msgtype: "text", text: { content: params.text } };

    const body = useChat
      ? { chatid: params.chatId, ...messageBody }
      : { touser: params.toUser, agentid: this.config.agentId, ...messageBody };

    const json = await this.postJson(url, body);
    this.assertNoInvalidRecipients(json);
  }

  private assertNoInvalidRecipients(json: Record<string, unknown>): void {
    const invalidUser = json.invaliduser;
    const invalidParty = json.invalidparty;
    const invalidTag = json.invalidtag;
    if (invalidUser || invalidParty || invalidTag) {
      throw new ServiceError(
        "WECOM_API_ERROR",
        `企微发送部分失败：invaliduser=${String(invalidUser ?? "")} invalidparty=${String(invalidParty ?? "")} invalidtag=${String(invalidTag ?? "")}`,
      );
    }
  }

  /** 上传媒体到企微，返回 media_id；调用方负责媒体类型与大小限制 */
  async uploadMedia(params: {
    mediaType: WeComMediaType;
    filename: string;
    buffer: Buffer;
  }): Promise<{ mediaId: string; type: WeComMediaType }> {
    const { mediaType, filename, buffer } = params;
    const maxBytes = LIMITS.MEDIA_MAX_BYTES[mediaType];
    if (buffer.length > maxBytes) {
      throw new ServiceError(
        "INVALID_REQUEST",
        `${mediaType} 超过 ${maxBytes} 字节上限（当前 ${buffer.length} 字节）；请改用 file 类型或压缩后重试`,
      );
    }
    const json = await this.postForm(
      `${API_ENDPOINTS.MEDIA_UPLOAD}?type=${encodeURIComponent(mediaType)}`,
      () => {
        const form = new FormData();
        form.append("media", new Blob([new Uint8Array(buffer)]), filename || `upload.${mediaType}`);
        return form;
      },
    );
    const mediaId = typeof json.media_id === "string" ? json.media_id : "";
    if (!mediaId) {
      throw new ServiceError("WECOM_API_ERROR", "企微媒体上传未返回 media_id");
    }
    return { mediaId, type: mediaType };
  }

  /** 下载媒体；返回二进制与内容类型，调用方决定落盘与事件字段 */
  async downloadMedia(mediaId: string): Promise<DownloadMediaResult> {
    for (let attempt = 0; attempt < 2; attempt += 1) {
      const token = await this.getAccessToken(attempt > 0);
      const res = await this.fetchImpl(
        this.withToken(`${API_ENDPOINTS.MEDIA_GET}?media_id=${encodeURIComponent(mediaId)}`, token),
        { signal: AbortSignal.timeout(LIMITS.REQUEST_TIMEOUT_MS) },
      );
      if (!res.ok) {
        throw new ServiceError("WECOM_API_ERROR", `下载媒体失败：HTTP ${res.status}`);
      }
      const contentType = res.headers.get("content-type") ?? "application/octet-stream";
      if (contentType.includes("application/json") || contentType.includes("text/plain")) {
        const text = await res.text();
        let json: Record<string, unknown> = {};
        try {
          const parsed = JSON.parse(text) as unknown;
          if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
            json = parsed as Record<string, unknown>;
          }
        } catch {
          throw new ServiceError("WECOM_API_ERROR", "下载媒体返回非 JSON 错误响应");
        }
        const errcode = Number(json.errcode ?? 0);
        if (errcode === 0) {
          throw new ServiceError("WECOM_API_ERROR", "下载媒体返回 JSON 但没有媒体内容");
        }
        if (TOKEN_INVALID_CODES.has(errcode) && attempt === 0) {
          this.invalidateToken();
          continue;
        }
        throw this.mapApiError(errcode, String(json.errmsg ?? ""));
      }
      const buffer = Buffer.from(await res.arrayBuffer());
      if (buffer.length === 0) {
        throw new ServiceError("WECOM_API_ERROR", "下载媒体内容为空");
      }
      return {
        buffer,
        contentType,
        ...(parseFilename(res.headers.get("content-disposition"))
          ? { filename: parseFilename(res.headers.get("content-disposition")) }
          : {}),
      };
    }
    throw new ServiceError("WECOM_TOKEN_FAILED", "下载媒体时 token 刷新失败");
  }

  /** 发送图片/语音/视频/文件消息；media_id 由 uploadMedia 或调用方提供 */
  async sendMedia(params: {
    toUser?: string;
    chatId?: string;
    mediaType: WeComMediaType;
    mediaId: string;
  }): Promise<{ chunks: number }> {
    const { toUser, chatId, mediaType, mediaId } = params;
    if (!toUser && !chatId) {
      throw new ServiceError("INVALID_REQUEST", "必须提供 toUser 或 chatId");
    }
    if (!mediaId.trim()) {
      throw new ServiceError("INVALID_REQUEST", "media_id 不能为空");
    }
    if (!["image", "voice", "video", "file"].includes(mediaType)) {
      throw new ServiceError("INVALID_REQUEST", "media_type 必须是 image/voice/video/file");
    }
    const useChat = Boolean(chatId);
    const url = useChat ? API_ENDPOINTS.SEND_APPCHAT : API_ENDPOINTS.SEND_MESSAGE;
    const body = useChat
      ? { chatid: chatId, msgtype: mediaType, [mediaType]: { media_id: mediaId } }
      : { touser: toUser, agentid: this.config.agentId, msgtype: mediaType, [mediaType]: { media_id: mediaId } };
    const json = await this.postJson(url, body);
    this.assertNoInvalidRecipients(json);
    return { chunks: 0 };
  }

  /** 发送任意模板卡片（调用方传入官方 template_card 结构） */
  async sendTemplateCard(params: {
    toUser?: string;
    chatId?: string;
    templateCard: Record<string, unknown>;
  }): Promise<void> {
    const { toUser, chatId, templateCard } = params;
    if (!toUser && !chatId) {
      throw new ServiceError("INVALID_REQUEST", "必须提供 toUser 或 chatId");
    }
    const body = chatId
      ? { chatid: chatId, msgtype: "template_card", template_card: templateCard }
      : {
          touser: toUser,
          agentid: this.config.agentId,
          msgtype: "template_card",
          template_card: templateCard,
        };
    const json = await this.postJson(API_ENDPOINTS.SEND_MESSAGE, body);
    this.assertNoInvalidRecipients(json);
  }

  /**
   * 发送人工确认卡片（button_interaction）。
   * 按钮 key 固定为 `confirm:<action_id>` / `cancel:<action_id>`，由回调解析。
   */
  async sendConfirmationCard(params: {
    toUsers: string[];
    actionId: string;
    action: string;
    resource: string;
    expiresAt: string;
  }): Promise<void> {
    if (params.toUsers.length === 0) {
      throw new ServiceError("INVALID_REQUEST", "确认卡片至少需要一个接收人");
    }
    const templateCard = {
      card_type: "button_interaction",
      source: { desc: "企微能力服务" },
      main_title: {
        title: "高风险操作待确认",
        // quote_area 在 button_interaction 下要求必填 url，这里把资源并入描述避免 42028
        desc: `${params.action} · ${params.resource.slice(0, 64)} · 有效期至 ${params.expiresAt}`,
      },
      task_id: params.actionId,
      button_list: [
        { text: "确认执行", style: 1, key: `confirm:${params.actionId}` },
        { text: "取消", style: 2, key: `cancel:${params.actionId}` },
      ],
    };
    await this.sendTemplateCard({ toUser: params.toUsers.join("|"), templateCard });
  }

  /**
   * 主动推送：复用 message/send，按 touser/toparty/totag 群发。
   * 部门与标签能力依赖应用的实际可见范围，属于 P0 待核验项。
   */
  async pushMessage(params: {
    users?: string[];
    departments?: string[];
    tags?: string[];
    text: string;
    markdown?: boolean;
  }): Promise<{ chunks: number }> {
    const users = params.users ?? [];
    const departments = params.departments ?? [];
    const tags = params.tags ?? [];
    if (users.length + departments.length + tags.length === 0) {
      throw new ServiceError("INVALID_REQUEST", "主动推送至少需要一个接收方");
    }
    if (!params.text.trim()) {
      throw new ServiceError("INVALID_REQUEST", "消息内容为空");
    }

    const chunks = splitTextByBytes(params.text, LIMITS.TEXT_MAX_BYTES);
    for (const chunk of chunks) {
      const messageBody = params.markdown
        ? { msgtype: "markdown", markdown: { content: chunk } }
        : { msgtype: "text", text: { content: chunk } };
      const json = await this.postJson(API_ENDPOINTS.SEND_MESSAGE, {
        touser: users.length > 0 ? users.join("|") : undefined,
        toparty: departments.length > 0 ? departments.join("|") : undefined,
        totag: tags.length > 0 ? tags.join("|") : undefined,
        agentid: this.config.agentId,
        ...messageBody,
      });
      this.assertNoInvalidRecipients(json);
    }
    return { chunks: chunks.length };
  }
}
