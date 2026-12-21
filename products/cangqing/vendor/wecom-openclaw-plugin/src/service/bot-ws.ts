import { WSClient } from "@wecom/aibot-node-sdk";
import type {
  BotCardUpdateInput,
  BotClient,
  BotMediaType,
  BotSendInput,
  BotSendMediaInput,
  BotSendResult,
} from "./bot.js";
import { applyBotCardEventState, type TemplateCardEvent } from "./bot-card.js";
import type { Store } from "./store.js";
import { log } from "./logger.js";
import { metrics } from "./metrics.js";

/**
 * 智能机器人 WS 发送客户端。
 *
 * 复用插件层验证过的通道：@wecom/aibot-node-sdk 的 WSClient（默认
 * wss://openws.work.weixin.qq.com），sendMessage 即 aibot_send_msg。
 * 连接是惰性的：首次发送时才建立，失败不阻塞服务启动。
 *
 * 模板卡片交互回调（template_card_event）通过 WS 事件帧到达；SDK 要求用
 * 事件帧的 req_id 在 5 秒内回 update_template_card，因此卡片更新在 WS
 * 入站事件处理中完成（缓存查 store.getTemplateCard，更新后回写）。
 */

/** SDK WSClient 中本服务依赖的最小接口，便于测试注入桩实现 */
export type BotWsLike = {
  isConnected: boolean;
  connect(): void | Promise<void>;
  disconnect(): void;
  sendMessage(
    chatId: string,
    payload: Record<string, unknown>,
  ): Promise<{ headers?: { req_id?: string } } | undefined> | { headers?: { req_id?: string } } | undefined;
  /** frame.headers.req_id 必须来自事件帧，用于 reply 类指令 */
  updateTemplateCard(
    frame: { headers?: { req_id?: string } },
    card: Record<string, unknown>,
    userIds?: string[],
  ): Promise<unknown>;
  /** 上传临时素材（三步分片），返回 3 天有效的 media_id */
  uploadMedia(
    fileBuffer: Buffer,
    options: { type: BotMediaType; filename: string },
  ): Promise<{ media_id: string }>;
  /** 主动发送媒体消息（aibot_send_msg） */
  sendMediaMessage(
    chatid: string,
    mediaType: BotMediaType,
    mediaId: string,
    videoOptions?: { title?: string; description?: string },
  ): Promise<{ headers?: { req_id?: string } } | undefined>;
  on(event: string, listener: (...args: unknown[]) => void): unknown;
};

export type WsBotOptions = {
  botId: string;
  secret: string;
  /** 默认官方地址 */
  wsUrl?: string;
  /** 模板卡片缓存；未注入时不处理卡片交互回调 */
  store?: Store;
  /** 测试注入桩；生产使用 SDK WSClient */
  wsFactory?: (options: { botId: string; secret: string; wsUrl?: string }) => BotWsLike;
};

const CONNECT_TIMEOUT_MS = 15_000;

/** WS 事件帧中卡片回调关心的字段 */
type BotCardEventFrameBody = {
  chatid?: string;
  from?: { userid?: string };
  event?: { eventtype?: string; template_card_event?: TemplateCardEvent };
};

class WsBotClient implements BotClient {
  private readonly ws: BotWsLike;
  private readonly store?: Store;
  private connecting: Promise<void> | null = null;

  constructor(options: WsBotOptions) {
    const factory = options.wsFactory ?? defaultWsFactory;
    this.ws = factory({ botId: options.botId, secret: options.secret, wsUrl: options.wsUrl });
    this.store = options.store;
    if (this.store) {
      this.ws.on("event.template_card_event", (...args: unknown[]) => {
        void this.handleCardEventFrame(args[0]);
      });
    }
  }

  get connected(): boolean {
    return this.ws.isConnected;
  }

  async sendMessage(input: BotSendInput): Promise<BotSendResult> {
    await this.ensureConnected();
    // aibot_send_msg 只接受 markdown / template_card，纯 text 会被企微拒绝，
    // 因此统一按 markdown 发送（纯文本内容在 markdown 下等价渲染）。
    const payload = input.card
      ? { msgtype: "template_card", template_card: input.card }
      : { msgtype: "markdown", markdown: { content: input.content } };
    const result = await this.ws.sendMessage(input.chatId, payload);
    if (input.card && this.store) {
      const taskId = typeof input.card.task_id === "string" ? input.card.task_id : "";
      if (taskId) {
        this.store.saveTemplateCard({ taskId, chatId: input.chatId, card: input.card });
      }
    }
    return { ...(result?.headers?.req_id ? { reqId: result.headers.req_id } : {}) };
  }

  async sendMedia(input: BotSendMediaInput): Promise<BotSendResult> {
    await this.ensureConnected();
    const uploaded = await this.ws.uploadMedia(input.buffer, {
      type: input.mediaType,
      filename: input.fileName,
    });
    const mediaId = String(uploaded?.media_id ?? "").trim();
    if (!mediaId) {
      throw new Error("智能机器人媒体上传未返回 media_id");
    }
    const videoOptions =
      input.mediaType === "video" && (input.title || input.description)
        ? {
            ...(input.title ? { title: input.title } : {}),
            ...(input.description ? { description: input.description } : {}),
          }
        : undefined;
    const result = await this.ws.sendMediaMessage(
      input.chatId,
      input.mediaType,
      mediaId,
      videoOptions,
    );
    metrics.inc("wecom_bot_media_send_total", { result: "success", media_type: input.mediaType });
    return { ...(result?.headers?.req_id ? { reqId: result.headers.req_id } : {}) };
  }

  async updateTemplateCard(input: BotCardUpdateInput): Promise<void> {
    await this.ensureConnected();
    await this.ws.updateTemplateCard(
      { headers: { req_id: input.reqId } },
      input.card,
      input.userIds && input.userIds.length > 0 ? input.userIds : undefined,
    );
  }

  /** WS 入站 template_card_event：查缓存卡片 → 应用选中态 → 5 秒窗口内回更新帧 */
  private async handleCardEventFrame(frame: unknown): Promise<void> {
    if (!this.store) return;
    const body = (frame as { body?: BotCardEventFrameBody } | null | undefined)?.body;
    const cardEvent = body?.event?.template_card_event;
    const taskId = String(cardEvent?.task_id ?? "").trim();
    if (!taskId) return;

    const cached = this.store.getTemplateCard(taskId);
    if (!cached) {
      metrics.inc("wecom_bot_card_update_total", { result: "cache_miss" });
      log.warn("bot template card cache miss", { task_id: taskId });
      return;
    }

    let card: Record<string, unknown>;
    try {
      card = JSON.parse(cached.card_json) as Record<string, unknown>;
    } catch {
      metrics.inc("wecom_bot_card_update_total", { result: "failure" });
      log.warn("bot template card cache corrupted", { task_id: taskId });
      return;
    }

    try {
      const updated = applyBotCardEventState(card, cardEvent);
      const fromUser = String(body?.from?.userid ?? "").trim();
      await this.ws.updateTemplateCard(
        frame as { headers?: { req_id?: string } },
        updated,
        fromUser ? [fromUser] : undefined,
      );
      this.store.saveTemplateCard({
        taskId,
        chatId: body?.chatid ?? cached.chat_id,
        card: updated,
      });
      metrics.inc("wecom_bot_card_update_total", { result: "success" });
      log.info("bot template card updated", { task_id: taskId });
    } catch (err) {
      metrics.inc("wecom_bot_card_update_total", { result: "failure" });
      log.warn("bot template card update failed", {
        task_id: taskId,
        error: err instanceof Error ? err.message : String(err),
      });
    }
  }

  private async ensureConnected(): Promise<void> {
    if (this.ws.isConnected) return;
    this.connecting ??= (async () => {
      log.info("bot ws connecting", { ws_url: "configured" });
      const timer = setTimeout(() => {
        log.warn("bot ws connect still pending", { after_ms: CONNECT_TIMEOUT_MS });
      }, CONNECT_TIMEOUT_MS);
      timer.unref?.();
      try {
        await this.ws.connect();
        this.ws.on("disconnected", (reason: unknown) => {
          log.warn("bot ws disconnected", { reason: String(reason) });
        });
        this.ws.on("error", (error: unknown) => {
          log.error("bot ws error", { error: error instanceof Error ? error.message : String(error) });
        });
      } finally {
        clearTimeout(timer);
        this.connecting = null;
      }
    })();
    await this.connecting;
    if (!this.ws.isConnected) {
      throw new Error("智能机器人 WS 连接未就绪");
    }
  }
}

export function defaultWsFactory(options: { botId: string; secret: string; wsUrl?: string }): BotWsLike {
  return new WSClient({
    botId: options.botId,
    secret: options.secret,
    ...(options.wsUrl ? { wsUrl: options.wsUrl } : {}),
    logger: {
      debug: (msg: string) => log.info(msg),
      info: (msg: string) => log.info(msg),
      warn: (msg: string) => log.warn(msg),
      error: (msg: string) => log.error(msg),
    },
  }) as unknown as BotWsLike;
}

export function createWsBotClient(options: WsBotOptions): BotClient {
  return new WsBotClient(options);
}
