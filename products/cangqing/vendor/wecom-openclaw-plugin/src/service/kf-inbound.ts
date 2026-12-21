import crypto from "node:crypto";
import { WecomCrypto } from "@wecom/aibot-node-sdk";
import type { ServiceConfig } from "./config.js";
import { ServiceError } from "./errors.js";
import type { CallbackResult } from "./inbound.js";
import type { KfClient } from "./kf.js";
import { log } from "./logger.js";
import type { Store } from "./store.js";
import {
  extractEncryptFromXml,
  extractEvent,
  extractMsgType,
  parseXml,
} from "./xml.js";

/**
 * 微信客服入站回调。
 *
 * 微信客服使用独立回调地址与独立的 Token/EncodingAESKey。回调只用来通知
 * 「有新消息」，真正内容要带事件里的 Token 调 `kf/sync_msg` 拉取；游标按
 * open_kfid 持久化，重启后可继续。只分发 origin=3（客户发送）的消息。
 */

const MAX_SYNC_PAGES = 10;
const SYNC_LIMIT = 1000;

export type KfInboundResult = CallbackResult & { ingested?: number };

type KfCallbackQuery = URLSearchParams;

export class KfInboundIngestor {
  private cryptoClient: WecomCrypto | null = null;

  constructor(
    private readonly config: ServiceConfig,
    private readonly store: Store,
    private readonly kf: KfClient | undefined,
  ) {}

  private get wecomCrypto(): WecomCrypto {
    this.cryptoClient ??= new WecomCrypto(
      this.config.kfCallbackToken ?? "",
      this.config.kfEncodingAESKey ?? "",
      this.config.corpId,
    );
    return this.cryptoClient;
  }

  verifyUrl(query: KfCallbackQuery): CallbackResult {
    const signature = query.get("msg_signature") ?? query.get("signature") ?? "";
    const timestamp = query.get("timestamp") ?? "";
    const nonce = query.get("nonce") ?? "";
    const echostr = query.get("echostr") ?? "";

    this.assertFreshTimestamp(timestamp);
    if (!echostr || !this.wecomCrypto.verifySignature(signature, timestamp, nonce, echostr)) {
      throw new ServiceError("WECOM_SIGNATURE_INVALID", "客服 URL 验证签名失败");
    }
    let plain: string;
    try {
      plain = this.wecomCrypto.decrypt(echostr);
    } catch {
      throw new ServiceError("WECOM_DECRYPT_FAILED", "客服 echostr 解密失败");
    }
    return { status: 200, contentType: "text/plain; charset=utf-8", body: plain };
  }

  async handleCallback(rawBody: string, query: KfCallbackQuery): Promise<KfInboundResult> {
    const signature = query.get("msg_signature") ?? query.get("signature") ?? "";
    const timestamp = query.get("timestamp") ?? "";
    const nonce = query.get("nonce") ?? "";
    this.assertFreshTimestamp(timestamp);

    let encrypted: string;
    try {
      encrypted = extractEncryptFromXml(rawBody);
    } catch {
      throw new ServiceError("WECOM_DECRYPT_FAILED", "客服回调报文缺少 Encrypt 字段");
    }
    if (!this.wecomCrypto.verifySignature(signature, timestamp, nonce, encrypted)) {
      throw new ServiceError("WECOM_SIGNATURE_INVALID", "客服回调验签失败");
    }

    let plain: string;
    try {
      plain = this.wecomCrypto.decrypt(encrypted);
    } catch {
      throw new ServiceError("WECOM_DECRYPT_FAILED", "客服回调解密失败");
    }

    const parsed = parseXml(plain);
    if (!parsed) {
      throw new ServiceError("WECOM_DECRYPT_FAILED", "客服解密后的 XML 无法解析");
    }

    const requestId = `kfcb_${crypto.randomUUID().replace(/-/g, "").slice(0, 16)}`;
    return this.handleAppEvent(parsed, requestId);
  }

  /**
   * 绑定自建应用模式入口：客服账号绑定到自建应用后，kf_msg_or_event 事件会
   * 推送到自建应用的回调地址（/wecom/callback），主入站器验签解密后委托到这里。
   * 独立客服回调路由（handleCallback）解密后也复用本方法。
   */
  async handleAppEvent(parsed: Record<string, unknown>, requestId: string): Promise<KfInboundResult> {
    const msgType = extractMsgType(parsed);
    const event = extractEvent(parsed);
    if (msgType !== "event" || event !== "kf_msg_or_event") {
      this.store.recordAudit({
        requestId,
        caller: "wecom_kf",
        action: "KF_EVENT_IGNORED",
        decision: "ALLOW",
        result: "SUCCESS",
        detail: { msg_type: msgType, event },
      });
      return success();
    }

    const token = String(parsed.Token ?? "").trim();
    const openKfId = String(parsed.OpenKfId ?? "").trim();
    if (!token || !openKfId) {
      this.store.recordAudit({
        requestId,
        caller: "wecom_kf",
        action: "KF_EVENT_INVALID",
        decision: "DENY",
        result: "REJECTED",
        errorCode: "INVALID_REQUEST",
        detail: { has_token: Boolean(token), has_open_kfid: Boolean(openKfId) },
      });
      return success();
    }

    if (!this.kf) {
      this.store.recordAudit({
        requestId,
        caller: "wecom_kf",
        action: "KF_SYNC_FAILED",
        decision: "DENY",
        result: "FAILURE",
        errorCode: "KF_UNAVAILABLE",
        detail: { open_kf_id: openKfId },
      });
      throw new ServiceError("KF_UNAVAILABLE", "微信客服客户端未配置，无法同步客服消息");
    }

    try {
      const ingested = await this.syncAndIngest(openKfId, token);
      this.store.recordAudit({
        requestId,
        caller: "wecom_kf",
        action: "KF_SYNC",
        resource: `kf:${openKfId}`,
        decision: "ALLOW",
        result: "SUCCESS",
        detail: { open_kf_id: openKfId, ingested },
      });
      return { ...success(), ingested };
    } catch (err) {
      const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", String(err));
      this.store.recordAudit({
        requestId,
        caller: "wecom_kf",
        action: "KF_SYNC_FAILED",
        resource: `kf:${openKfId}`,
        decision: "ALLOW",
        result: "FAILURE",
        errorCode: error.code,
        detail: { open_kf_id: openKfId },
      });
      throw error;
    }
  }

  private async syncAndIngest(openKfId: string, token: string): Promise<number> {
    let cursor = this.store.getKfCursor(openKfId);
    let ingested = 0;

    for (let page = 0; page < MAX_SYNC_PAGES; page += 1) {
      const result = await this.kf!.syncMessages({ cursor, token, limit: SYNC_LIMIT });

      for (const msg of result.messages) {
        // 只分发客户发送的消息，避免把接待人员的回复再次当入站事件
        if (msg.origin !== 3) continue;
        if (msg.openKfId && msg.openKfId !== openKfId) continue;

        const conversationKey = `wecom:${this.config.corpId}:kf:${openKfId}:${msg.externalUserId}`;
        this.store.ensureConversation({
          conversationKey,
          corpId: this.config.corpId,
          externalUserId: msg.externalUserId,
          channel: "wecom_kf",
        });

        const jobId = `in_${crypto.randomUUID().replace(/-/g, "")}`;
        const dedupeKey = `wecom:${this.config.corpId}:kf:${openKfId}:${msg.msgId}`;
        const media = msg.media
          ? {
              media_id: msg.media.mediaId,
              media_type: msg.media.mediaType,
              ...(msg.media.fileName ? { file_name: msg.media.fileName } : {}),
            }
          : undefined;
        const { inserted } = this.store.insertInboundJob({
          id: jobId,
          dedupeKey,
          corpId: this.config.corpId,
          externalUserId: msg.externalUserId,
          externalChatId: null,
          conversationKey,
          msgType: msg.msgType,
          payload: JSON.stringify({
            event_id: jobId,
            event_type: "wecom.kf.message.received",
            tenant_id: this.config.tenantId,
            corp_id: this.config.corpId,
            channel: "wecom_kf",
            open_kf_id: openKfId,
            conversation_key: conversationKey,
            external_user_id: msg.externalUserId,
            external_chat_id: null,
            msg_type: msg.msgType,
            text: msg.text,
            ...(media ? { media } : {}),
            external_message_id: msg.msgId,
            subject_id: null,
            occurred_at: msg.sendTime ? new Date(msg.sendTime * 1000).toISOString() : undefined,
          }),
          maxAttempts: this.config.subscriptionMaxAttempts,
        });

        if (inserted) {
          ingested += 1;
          this.store.recordAudit({
            requestId: `kfmsg_${msg.msgId}`,
            caller: "wecom_kf",
            action: "KF_MESSAGE_RECEIVED",
            resource: conversationKey,
            decision: "ALLOW",
            result: "SUCCESS",
            detail: {
              open_kf_id: openKfId,
              external_user_id: maskUser(msg.externalUserId),
              msg_type: msg.msgType,
            },
          });
        } else {
          this.store.recordAudit({
            requestId: `kfmsg_${msg.msgId}`,
            caller: "wecom_kf",
            action: "KF_MESSAGE_DUPLICATE",
            resource: conversationKey,
            decision: "ALLOW",
            result: "SUCCESS",
            detail: { open_kf_id: openKfId },
          });
        }
      }

      if (result.nextCursor) {
        this.store.setKfCursor(openKfId, result.nextCursor);
      }
      if (!result.hasMore || !result.nextCursor) break;
      cursor = result.nextCursor;
      if (page === MAX_SYNC_PAGES - 1) {
        log.warn("kf sync reached page limit", { open_kf_id: openKfId });
      }
    }

    return ingested;
  }

  private assertFreshTimestamp(timestamp: string): void {
    const seconds = Number(timestamp);
    if (!Number.isFinite(seconds) || seconds <= 0) {
      throw new ServiceError("WECOM_SIGNATURE_INVALID", "缺少合法时间戳");
    }
    const skew = Math.abs(Math.floor(Date.now() / 1000) - seconds);
    if (skew > this.config.callbackMaxSkewSeconds) {
      throw new ServiceError("WECOM_SIGNATURE_INVALID", `时间戳偏移过大：${skew}s`);
    }
  }
}

function success(): CallbackResult {
  return { status: 200, contentType: "text/plain; charset=utf-8", body: "success" };
}

function maskUser(userId: string): string {
  if (userId.length <= 4) return "***";
  return `***${userId.slice(-4)}`;
}
