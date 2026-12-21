import crypto from "node:crypto";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { downloadAndDecryptBotMedia } from "./bot-media.js";
import type { ServiceConfig } from "./config.js";
import { assertPublicDeliveryTarget } from "./dns-guard.js";
import type { KfClient } from "./kf.js";
import { log } from "./logger.js";
import { metrics } from "./metrics.js";
import type { DeliveryRow, InboundJobRow, OutboundJobRow, Store, SubscriptionRow } from "./store.js";
import type { WeComClient, WeComMediaType } from "./wecom-client.js";

const BATCH_SIZE = 20;
const LEASE_MS = 60_000;

function signDelivery(secret: string, timestamp: string, body: string): string {
  const digest = crypto.createHmac("sha256", secret).update(`${timestamp}.${body}`).digest("hex");
  return `sha256=${digest}`;
}

function activeEventTypes(subscription: SubscriptionRow): string[] {
  try {
    const parsed = JSON.parse(subscription.event_types) as unknown;
    return Array.isArray(parsed) ? parsed.map((item) => String(item)) : [];
  } catch {
    return [];
  }
}

export class DispatchWorker {
  private timer: NodeJS.Timeout | null = null;
  private running = false;
  private lastCleanup = 0;

  constructor(
    private readonly config: ServiceConfig,
    private readonly store: Store,
    /** 用于出站失败重试；未注入时保留 outbound_job 不处理 */
    private readonly client?: WeComClient,
    /** 用于客服入站媒体下载（KF secret 的 access_token）；未注入时保留 payload 原样分发 */
    private readonly kf?: KfClient,
  ) {}

  start(): void {
    if (this.timer) return;
    this.timer = setInterval(() => {
      void this.tick();
    }, 1000);
    this.timer.unref();
    log.info("dispatch worker started");
  }

  stop(): void {
    if (this.timer) {
      clearInterval(this.timer);
      this.timer = null;
    }
    log.info("dispatch worker stopped");
  }

  async tick(): Promise<void> {
    if (this.running) return;
    this.running = true;
    try {
      await this.dispatchInbound();
      await this.deliverPending();
      await this.processOutbound();
      this.maybeCleanup();
    } catch (err) {
      log.error("dispatch tick failed", { error: err instanceof Error ? err.message : String(err) });
    } finally {
      this.running = false;
    }
  }

  private async dispatchInbound(): Promise<void> {
    const jobs = this.store.claimInboundJobs(BATCH_SIZE, LEASE_MS);
    if (jobs.length === 0) return;

    const subscriptions = this.store.listSubscriptions(true);
    for (const job of jobs) {
      try {
        const payload = (JSON.parse(job.payload) as Record<string, unknown>) ?? {};
        const resolved = await this.resolveMedia(job, payload);
        const eventType =
          typeof resolved.event_type === "string" ? resolved.event_type : "wecom.message.received";
        const matched = subscriptions.filter((sub) => activeEventTypes(sub).includes(eventType));
        if (matched.length === 0) {
          // 保留为 UNROUTED：订阅创建后由 requeueUnroutedInboundJobs 补发
          this.store.markInboundUnrouted(job.id);
          continue;
        }
        for (const sub of matched) {
          this.store.createDelivery({
            subscriptionId: sub.id,
            eventId: job.id,
            eventType,
            url: sub.url,
            secret: sub.secret,
            body: JSON.stringify(resolved),
            maxAttempts: this.config.subscriptionMaxAttempts,
          });
        }
        this.store.finishInboundJob(job.id);
      } catch (err) {
        this.store.failInboundJob(job.id, err instanceof Error ? err.message : String(err));
      }
    }
  }

  /**
   * 入站媒体延迟到 worker 下载，避免回调线程被大文件拖慢。
   * 下载成功后在本地落盘并把可访问 URL 写回事件 payload；失败只标记 media.error，不阻塞消息分发。
   */
  private async resolveMedia(
    job: InboundJobRow,
    payload: Record<string, unknown>,
  ): Promise<Record<string, unknown>> {
    const media =
      payload.media && typeof payload.media === "object" && !Array.isArray(payload.media)
        ? (payload.media as Record<string, unknown>)
        : undefined;
    if (!media) return payload;
    // Bot 入站媒体：URL 指向企微临时加密内容，需用回调 AESKey 下载解密后落盘
    if (
      payload.channel === "wecom_bot" &&
      typeof media.url === "string" &&
      media.url.length > 0 &&
      typeof media.id !== "string"
    ) {
      return this.resolveBotMedia(job, payload, media);
    }
    // 客服入站媒体：sync_msg 已解析 media_id，需用 KF token 下载后落盘
    if (payload.channel === "wecom_kf") {
      return this.resolveKfMedia(job, payload, media);
    }
    const mediaId = typeof media?.media_id === "string" ? media.media_id : "";
    if (!mediaId || typeof media.url === "string") return payload;
    if (!this.client?.downloadMedia) return payload;

    try {
      const downloaded = await this.client.downloadMedia(mediaId);
      this.persistMedia(job, payload, media, {
        buffer: downloaded.buffer,
        contentType: downloaded.contentType,
        fileName:
          downloaded.filename ??
          (typeof media.file_name === "string" ? media.file_name : null),
      });
    } catch (err) {
      payload.media = {
        ...media,
        error: err instanceof Error ? err.message : String(err),
      };
      metrics.inc("wecom_inbound_media_total", { result: "failure" });
      log.warn("inbound media download failed", {
        event_id: job.id,
        error: err instanceof Error ? err.message : String(err),
      });
    }
    this.store.updateInboundPayload(job.id, JSON.stringify(payload));
    return payload;
  }

  /**
   * Bot 入站媒体：下载 URL 内容 → 解密 → 落盘。
   * - 长连接模式：消息体自带每个文件独立的 aeskey，优先使用
   * - HTTP 回调模式：使用 WECOM_BOT_ENCODING_AES_KEY
   * 未取得密钥时标注错误不阻塞分发；失败只标记 media.error。
   */
  private async resolveBotMedia(
    job: InboundJobRow,
    payload: Record<string, unknown>,
    media: Record<string, unknown>,
  ): Promise<Record<string, unknown>> {
    const perMessageKey = typeof media.aeskey === "string" ? media.aeskey.trim() : "";
    const aesKey = perMessageKey || this.config.botEncodingAESKey;
    if (!aesKey) {
      payload.media = { ...media, error: "bot_media_key_missing" };
      this.store.updateInboundPayload(job.id, JSON.stringify(payload));
      return payload;
    }
    try {
      const decrypted = await downloadAndDecryptBotMedia(String(media.url), aesKey, {
        maxBytes: this.config.mediaMaxBytes ?? undefined,
      });
      // 解密密钥不外泄给订阅方
      const mediaForPayload = { ...media };
      delete mediaForPayload.aeskey;
      this.persistMedia(job, payload, mediaForPayload, {
        buffer: decrypted.buffer,
        contentType: decrypted.contentType ?? null,
        fileName:
          decrypted.fileName ??
          (typeof media.file_name === "string" ? media.file_name : null),
        sourceUrl: String(media.url),
      });
    } catch (err) {
      payload.media = {
        ...media,
        error: err instanceof Error ? err.message : String(err),
      };
      metrics.inc("wecom_inbound_media_total", { result: "failure" });
      log.warn("bot inbound media download failed", {
        event_id: job.id,
        error: err instanceof Error ? err.message : String(err),
      });
    }
    this.store.updateInboundPayload(job.id, JSON.stringify(payload));
    return payload;
  }

  /**
   * 客服入站媒体：用 KF secret 的 access_token 下载后落盘。
   * 未注入 kf 客户端或下载失败时只标注 media.error，不阻塞消息分发。
   */
  private async resolveKfMedia(
    job: InboundJobRow,
    payload: Record<string, unknown>,
    media: Record<string, unknown>,
  ): Promise<Record<string, unknown>> {
    const mediaId = typeof media.media_id === "string" ? media.media_id : "";
    if (!mediaId || typeof media.url === "string") return payload;
    if (!this.kf?.downloadMedia) return payload;
    try {
      const downloaded = await this.kf.downloadMedia({ mediaId });
      this.persistMedia(job, payload, media, {
        buffer: downloaded.buffer,
        contentType: downloaded.contentType ?? null,
        fileName:
          downloaded.filename ??
          (typeof media.file_name === "string" ? media.file_name : null),
      });
    } catch (err) {
      payload.media = {
        ...media,
        error: err instanceof Error ? err.message : String(err),
      };
      metrics.inc("wecom_inbound_media_total", { result: "failure" });
      log.warn("kf inbound media download failed", {
        event_id: job.id,
        error: err instanceof Error ? err.message : String(err),
      });
    }
    this.store.updateInboundPayload(job.id, JSON.stringify(payload));
    return payload;
  }

  /** 落盘并写 media 表，payload.media 换成本地可访问 URL；超限只标注不落盘 */
  private persistMedia(
    job: InboundJobRow,
    payload: Record<string, unknown>,
    media: Record<string, unknown>,
    params: {
      buffer: Buffer;
      contentType?: string | null;
      fileName?: string | null;
      sourceUrl?: string;
    },
  ): void {
    const maxBytes = this.config.mediaMaxBytes ?? 20 * 1024 * 1024;
    const sizeBytes = params.buffer.length;
    if (sizeBytes > maxBytes) {
      payload.media = { ...media, size_bytes: sizeBytes, error: "media_too_large" };
      return;
    }
    const id = `med_${crypto.randomUUID().replace(/-/g, "")}`;
    const dir = this.config.mediaDir ?? "./data/media";
    mkdirSync(dir, { recursive: true });
    const filePath = join(dir, id);
    writeFileSync(filePath, params.buffer);
    const fileName = params.fileName ?? null;
    this.store.createMedia({
      id,
      mediaId: typeof media.media_id === "string" ? media.media_id : "bot",
      msgId: typeof payload.external_message_id === "string" ? payload.external_message_id : null,
      mediaType: typeof media.media_type === "string" ? media.media_type : "file",
      fileName,
      contentType: params.contentType ?? null,
      sizeBytes,
      filePath,
    });
    // 事件 payload 只暴露订阅方可用的信息：本地路径与来源签名 URL 属于内部细节，不下发
    const mediaForPayload: Record<string, unknown> = {
      ...media,
      id,
      url: `/v1/media/${id}`,
      size_bytes: sizeBytes,
      content_type: params.contentType ?? undefined,
      file_name: fileName ?? undefined,
    };
    delete mediaForPayload.local_path;
    delete mediaForPayload.source_url;
    delete mediaForPayload.aeskey;
    payload.media = mediaForPayload;
    metrics.inc("wecom_inbound_media_total", { result: "success" });
  }

  private async deliverPending(): Promise<void> {
    const deliveries = this.store.claimDeliveries(BATCH_SIZE, LEASE_MS);
    if (deliveries.length === 0) return;
    await Promise.all(deliveries.map((delivery) => this.deliver(delivery)));
  }

  private async deliver(delivery: DeliveryRow): Promise<void> {
    const timestamp = String(Math.floor(Date.now() / 1000));
    const signature = signDelivery(delivery.secret, timestamp, delivery.body);
    try {
      // 投递前重新解析目标地址，防止创建订阅后 DNS 被改到内网（rebinding）
      await assertPublicDeliveryTarget(delivery.url, {
        allowInsecure: this.config.allowInsecureSubscriptions,
      });
      const res = await fetch(delivery.url, {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "user-agent": "wecom-capability-service",
          "x-wecom-event": delivery.event_type,
          "x-wecom-event-id": delivery.event_id,
          "x-wecom-timestamp": timestamp,
          "x-wecom-signature": signature,
        },
        body: delivery.body,
        signal: AbortSignal.timeout(this.config.subscriptionTimeoutMs),
      });
      await res.arrayBuffer().catch(() => undefined);
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }
      this.store.finishDelivery(delivery.id);
      metrics.inc("wecom_delivery_total", { result: "success" });
      log.info("event delivered", { event_id: delivery.event_id, subscription_id: delivery.subscription_id });
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      this.store.failDelivery(delivery.id, message);
      metrics.inc("wecom_delivery_total", { result: "failure" });
      log.warn("event delivery failed", {
        event_id: delivery.event_id,
        subscription_id: delivery.subscription_id,
        attempt: delivery.attempts,
        error: message,
      });
    }
  }

  private async processOutbound(): Promise<void> {
    if (!this.client) return;
    const jobs = this.store.claimOutboundJobs(BATCH_SIZE, LEASE_MS);
    if (jobs.length === 0) return;
    await Promise.all(jobs.map((job) => this.deliverOutbound(job)));
  }

  /** 出站重试：成功时同时把幂等记录补成成功，供调用方回放 */
  private async deliverOutbound(job: OutboundJobRow): Promise<void> {
    if (!this.client) return;
    try {
      const sent =
        job.media_id && job.media_type
          ? await this.client.sendMedia({
              toUser: job.to_user ?? undefined,
              chatId: job.chat_id ?? undefined,
              mediaType: job.media_type as WeComMediaType,
              mediaId: job.media_id,
            })
          : await this.client.sendMessage({
              toUser: job.to_user ?? undefined,
              chatId: job.chat_id ?? undefined,
              text: job.text,
              markdown: job.markdown === 1,
            });
      this.store.finishOutboundJob(job.id);
      metrics.inc("wecom_outbound_total", { result: "success" });
      if (job.idempotency_scope && job.idempotency_key) {
        this.store.completeIdempotency(job.idempotency_scope, job.idempotency_key, {
          conversation_key: job.conversation_key ?? "",
          chunks: sent.chunks,
          sent: true,
          ...(job.media_id ? { media_id: job.media_id } : {}),
        });
      }
      log.info("outbound retry delivered", { outbound_job_id: job.id, attempt: job.attempts });
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      this.store.failOutboundJob(job.id, message);
      metrics.inc("wecom_outbound_total", { result: "failure" });
      log.warn("outbound retry failed", {
        outbound_job_id: job.id,
        attempt: job.attempts,
        error: message,
      });
    }
  }

  private maybeCleanup(): void {
    const now = Date.now();
    if (now - this.lastCleanup < 3600_000) return;
    this.lastCleanup = now;
    try {
      this.store.cleanup(this.config.dedupeTtlHours, {
        auditRetentionDays: this.config.auditRetentionDays ?? 180,
      });
    } catch (err) {
      log.warn("cleanup failed", { error: err instanceof Error ? err.message : String(err) });
    }
  }
}
