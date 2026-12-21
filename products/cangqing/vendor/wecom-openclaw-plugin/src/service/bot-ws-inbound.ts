import crypto from "node:crypto";
import { log } from "./logger.js";
import { metrics } from "./metrics.js";
import type { BotCallbackMessage, BotInboundIngestor } from "./bot-inbound.js";

/**
 * 智能机器人「长连接（WebSocket）」入站。
 *
 * 与 HTTP 回调模式的差异：
 * - 没有 HTTP 请求上下文，因此不存在 5 秒应答窗口；消息到达即入队，回复由订阅方
 *   后续通过 bot-ws 的 aibot_send_msg 主动发送。
 * - 媒体在 WS 模式下以「加密 URL + 每个文件独立 aeskey」下发，aeskey 随消息写入
 *   payload.media.aeskey，由 worker 下载解密时优先使用。
 *
 * 该模块只负责把 SDK 的事件帧交给 BotInboundIngestor.ingestMessage，其余
 * 治理（绑定/策略/限流/去重/审计/会话映射）与回调模式完全共用。
 */

/** 本模块依赖的最小 WS 能力，便于单测注入桩实现 */
export type BotWsEventSource = {
  isConnected: boolean;
  connect(): void | Promise<void>;
  disconnect(): void;
  on(event: string, listener: (...args: unknown[]) => void): unknown;
};

export type WsBotInboundOptions = {
  source: BotWsEventSource;
  ingestor: BotInboundIngestor;
};

export class WsBotInbound {
  private started = false;

  constructor(private readonly options: WsBotInboundOptions) {}

  /** 订阅消息/事件帧并建立连接；重复调用幂等 */
  start(): void {
    if (this.started) return;
    this.started = true;
    const { source } = this.options;

    source.on("message", (frame: unknown) => this.handleFrame(frame, "message"));
    source.on("event", (frame: unknown) => this.handleFrame(frame, "event"));
    source.on("disconnected", (reason: unknown) => {
      log.warn("bot ws inbound disconnected", { reason: String(reason) });
    });

    try {
      void Promise.resolve(source.connect()).catch((err: unknown) => {
        metrics.inc("wecom_bot_ws_inbound_total", { result: "connect_failed" });
        log.error("bot ws inbound connect failed", {
          error: err instanceof Error ? err.message : String(err),
        });
      });
      log.info("bot ws inbound started", { connected: source.isConnected });
    } catch (err) {
      metrics.inc("wecom_bot_ws_inbound_total", { result: "connect_failed" });
      log.error("bot ws inbound connect failed", {
        error: err instanceof Error ? err.message : String(err),
      });
    }
  }

  stop(): void {
    if (!this.started) return;
    this.started = false;
    try {
      this.options.source.disconnect();
    } catch {
      // 忽略关闭异常
    }
  }

  private handleFrame(frame: unknown, kind: "message" | "event"): void {
    const body = (frame as { body?: Record<string, unknown> } | null | undefined)?.body;
    if (!body || typeof body !== "object" || Array.isArray(body)) {
      metrics.inc("wecom_bot_ws_inbound_total", { result: "ignored", kind });
      return;
    }

    // 事件帧的 body 可能不带 msgtype，这里补成 event 交给共用内核识别
    const message: BotCallbackMessage =
      kind === "event" && !body.msgtype ? { ...body, msgtype: "event" } : (body as BotCallbackMessage);

    const requestId = `botws_${crypto.randomUUID().replace(/-/g, "").slice(0, 16)}`;
    try {
      this.options.ingestor.ingestMessage(message, requestId, JSON.stringify(body));
      metrics.inc("wecom_bot_ws_inbound_total", { result: "success", kind });
    } catch (err) {
      metrics.inc("wecom_bot_ws_inbound_total", { result: "failure", kind });
      log.warn("bot ws inbound failed", {
        kind,
        error: err instanceof Error ? err.message : String(err),
      });
    }
  }
}
