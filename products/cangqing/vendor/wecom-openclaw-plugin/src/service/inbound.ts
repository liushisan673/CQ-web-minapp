import crypto from "node:crypto";
import { WecomCrypto } from "@wecom/aibot-node-sdk";
import { resolveInboundBinding } from "./binding.js";
import type { ServiceConfig } from "./config.js";
import { parseCardActionKey, type CardActionInput } from "./confirmation.js";
import { ServiceError } from "./errors.js";
import { log } from "./logger.js";
import { evaluateInboundPolicy, stripGroupMention } from "./policy.js";
import type { Store } from "./store.js";
import type { UnboundNoticeInput } from "./unbound-notice.js";
import {
  extractChatId,
  extractContent,
  extractEncryptFromXml,
  extractEvent,
  extractEventKey,
  extractFileName,
  extractFormat,
  extractFromUser,
  extractMediaId,
  extractMixed,
  extractMsgId,
  extractMsgType,
  extractPicUrl,
  extractQuote,
  extractTaskId,
  parseXml,
} from "./xml.js";

export type CallbackResult = {
  status: number;
  contentType: "text/plain; charset=utf-8" | "application/json; charset=utf-8";
  body: string;
};

type RateBucket = { windowStart: number; count: number };

export type InboundOptions = {
  /** 模板卡片按钮回调；由 main.ts 接到确认/取消内核 */
  onCardAction?: (input: CardActionInput) => void | Promise<void>;
  /**
   * 绑定自建应用模式：应用回调收到 kf_msg_or_event（微信客服）事件时委托给
   * 客服入站处理器；实现应异步执行，主回调立即应答 success。
   */
  onKfEvent?: (parsed: Record<string, unknown>, requestId: string) => Promise<unknown>;
  /** 未绑定用户回执；实现应异步执行，回调仍立即应答 success */
  onUnbound?: (input: UnboundNoticeInput) => void | Promise<void>;
};

export class InboundIngestor {
  private cryptoClient: WecomCrypto | null = null;
  private readonly rateBuckets = new Map<string, RateBucket>();

  constructor(
    private readonly config: ServiceConfig,
    private readonly store: Store,
    private readonly options: InboundOptions = {},
  ) {}

  /** 未启用企微时也允许启动服务，因此延迟到真正处理回调时再校验密钥 */
  private get wecomCrypto(): WecomCrypto {
    this.cryptoClient ??= new WecomCrypto(
      this.config.callbackToken,
      this.config.encodingAESKey,
      this.config.corpId,
    );
    return this.cryptoClient;
  }

  verifyUrl(query: URLSearchParams): CallbackResult {
    const signature = query.get("msg_signature") ?? query.get("signature") ?? "";
    const timestamp = query.get("timestamp") ?? "";
    const nonce = query.get("nonce") ?? "";
    const echostr = query.get("echostr") ?? "";

    this.assertFreshTimestamp(timestamp);
    if (!echostr || !this.wecomCrypto.verifySignature(signature, timestamp, nonce, echostr)) {
      throw new ServiceError("WECOM_SIGNATURE_INVALID", "URL 验证签名失败");
    }
    let plain: string;
    try {
      plain = this.wecomCrypto.decrypt(echostr);
    } catch {
      throw new ServiceError("WECOM_DECRYPT_FAILED", "echostr 解密失败");
    }
    return { status: 200, contentType: "text/plain; charset=utf-8", body: plain };
  }

  handleCallback(rawBody: string, query: URLSearchParams): CallbackResult {
    const signature = query.get("msg_signature") ?? query.get("signature") ?? "";
    const timestamp = query.get("timestamp") ?? "";
    const nonce = query.get("nonce") ?? "";
    this.assertFreshTimestamp(timestamp);

    let encrypted: string;
    try {
      encrypted = extractEncryptFromXml(rawBody);
    } catch {
      throw new ServiceError("WECOM_DECRYPT_FAILED", "回调报文缺少 Encrypt 字段");
    }
    if (!this.wecomCrypto.verifySignature(signature, timestamp, nonce, encrypted)) {
      throw new ServiceError("WECOM_SIGNATURE_INVALID", "回调验签失败");
    }

    let plain: string;
    try {
      plain = this.wecomCrypto.decrypt(encrypted);
    } catch {
      throw new ServiceError("WECOM_DECRYPT_FAILED", "回调解密失败");
    }

    const parsed = parseXml(plain);
    if (!parsed) {
      throw new ServiceError("WECOM_DECRYPT_FAILED", "解密后的 XML 无法解析");
    }

    const requestId = `cb_${crypto.randomUUID().replace(/-/g, "").slice(0, 16)}`;
    const msgType = extractMsgType(parsed);
    const fromUser = extractFromUser(parsed);
    if (!fromUser) {
      throw new ServiceError("WECOM_DECRYPT_FAILED", "回调缺少 FromUserName");
    }

    if (msgType === "event") {
      const event = extractEvent(parsed);
      if (event === "template_card_event") {
        return this.handleTemplateCardEvent(parsed, requestId, fromUser);
      }
      if (event === "kf_msg_or_event" && this.options.onKfEvent) {
        // 绑定自建应用模式：立即应答 success，客服消息同步在后台执行（失败有审计）
        void this.options
          .onKfEvent(parsed, requestId)
          .catch((err: unknown) => {
            log.warn("kf event delegation failed", {
              error: err instanceof Error ? err.message : String(err),
            });
          });
        return { status: 200, contentType: "text/plain; charset=utf-8", body: "success" };
      }
      this.store.recordAudit({
        requestId,
        caller: "wecom",
        action: "CHANNEL_EVENT_IGNORED",
        decision: "ALLOW",
        result: "SUCCESS",
        detail: { msg_type: msgType, event: extractEvent(parsed) },
      });
      return success();
    }

    const chatId = extractChatId(parsed) ?? null;
    const conversationKey = chatId
      ? `wecom:${this.config.corpId}:chat:${chatId}`
      : `wecom:${this.config.corpId}:user:${fromUser}`;

    if (!this.allowInbound(fromUser)) {
      this.store.recordAudit({
        requestId,
        caller: "wecom",
        action: "CHANNEL_MESSAGE_RECEIVED",
        resource: conversationKey,
        decision: "DENY",
        result: "REJECTED",
        errorCode: "RATE_LIMITED",
        detail: { external_user_id: maskUser(fromUser) },
      });
      return success();
    }

    const policy = evaluateInboundPolicy(this.config, {
      externalUserId: fromUser,
      externalChatId: chatId,
    });
    if (!policy.allowed) {
      this.store.recordAudit({
        requestId,
        caller: "wecom",
        action: "CHANNEL_MESSAGE_RECEIVED",
        resource: conversationKey,
        decision: "DENY",
        result: "REJECTED",
        errorCode: "FORBIDDEN_SCOPE",
        detail: { external_user_id: maskUser(fromUser), reason: policy.reason },
      });
      return success();
    }

    const msgId = extractMsgId(parsed);
    const dedupeKey = msgId
      ? `wecom:${this.config.corpId}:${msgId}`
      : `wecom:${this.config.corpId}:sha256:${crypto.createHash("sha256").update(plain).digest("hex")}`;

    const binding = resolveInboundBinding({
      config: this.config,
      store: this.store,
      externalUserId: fromUser,
      requestId,
      caller: "wecom",
      channel: "app",
    });
    const jobId = `in_${crypto.randomUUID().replace(/-/g, "")}`;
    if (!binding) {
      const { inserted, id } = this.store.insertInboundJob({
        id: jobId,
        dedupeKey,
        corpId: this.config.corpId,
        externalUserId: fromUser,
        externalChatId: chatId,
        conversationKey,
        msgType,
        payload: JSON.stringify({ event_id: jobId, conversation_key: conversationKey, msg_type: msgType }),
        maxAttempts: this.config.subscriptionMaxAttempts,
      });
      if (inserted) {
        this.store.rejectInboundJob(id, "IDENTITY_UNBOUND");
        this.store.recordAudit({
          requestId,
          caller: "wecom",
          action: "CHANNEL_IDENTITY_UNBOUND",
          resource: conversationKey,
          decision: "DENY",
          result: "REJECTED",
          errorCode: "IDENTITY_UNBOUND",
          detail: { external_user_id: maskUser(fromUser) },
        });
        this.notifyUnbound({
          requestId,
          channel: "app",
          externalUserId: fromUser,
          externalChatId: chatId,
        });
      }
      return success();
    }

    this.store.ensureConversation({
      conversationKey,
      corpId: this.config.corpId,
      externalUserId: fromUser,
      externalChatId: chatId,
      channel: "app",
    });

    const rawText = extractContent(parsed);
    const text = chatId ? stripGroupMention(rawText) : rawText;
    const mediaId = extractMediaId(parsed);
    const picUrl = extractPicUrl(parsed);
    const media = mediaId || picUrl
      ? {
          media_id: mediaId ?? null,
          media_type: msgType,
          file_name: extractFileName(parsed) ?? null,
          format: extractFormat(parsed) ?? null,
          pic_url: picUrl ?? null,
        }
      : undefined;
    const quote = extractQuote(parsed);
    const mixed = extractMixed(parsed);
    const { inserted } = this.store.insertInboundJob({
      id: jobId,
      dedupeKey,
      corpId: this.config.corpId,
      externalUserId: fromUser,
      externalChatId: chatId,
      conversationKey,
      msgType,
      payload: JSON.stringify({
        event_id: jobId,
        event_type: "wecom.message.received",
        tenant_id: this.config.tenantId,
        corp_id: this.config.corpId,
        conversation_key: conversationKey,
        external_user_id: fromUser,
        external_chat_id: chatId,
        needs_group_name: Boolean(chatId),
        msg_type: msgType,
        text,
        external_message_id: msgId ?? null,
        subject_id: binding.subject_id,
        ...(media ? { media } : {}),
        ...(quote ? { quote } : {}),
        ...(mixed ? { mixed } : {}),
      }),
      maxAttempts: this.config.subscriptionMaxAttempts,
    });

    if (!inserted) {
      this.store.recordAudit({
        requestId,
        caller: "wecom",
        action: "CHANNEL_MESSAGE_DUPLICATE",
        resource: conversationKey,
        decision: "ALLOW",
        result: "SUCCESS",
        detail: { dedupe_key: dedupeKey },
      });
      return success();
    }

    this.store.recordAudit({
      requestId,
      caller: "wecom",
      action: "CHANNEL_MESSAGE_RECEIVED",
      resource: conversationKey,
      decision: "ALLOW",
      result: "SUCCESS",
      detail: { msg_type: msgType, external_user_id: maskUser(fromUser) },
    });

    return success();
  }

  /**
   * 模板卡片按钮回调：
   * - 只接受配置的确认人
   * - 按钮 key 必须匹配 confirm:<action_id> / cancel:<action_id>
   * - TaskId 与 action_id 不一致时拒绝
   * 业务执行异步进行，回调本身仍立即返回 success。
   */
  private handleTemplateCardEvent(
    msg: Record<string, unknown>,
    requestId: string,
    fromUser: string,
  ): CallbackResult {
    const approvers = this.config.confirmApprovers ?? [];
    const key = extractEventKey(msg) ?? "";
    const taskId = extractTaskId(msg);

    if (approvers.length === 0 || !approvers.includes(fromUser)) {
      this.store.recordAudit({
        requestId,
        caller: "wecom",
        action: "CARD_ACTION_UNAUTHORIZED",
        decision: "DENY",
        result: "REJECTED",
        errorCode: "FORBIDDEN_SCOPE",
        detail: { external_user_id: maskUser(fromUser) },
      });
      return success();
    }

    const parsedKey = parseCardActionKey(key);
    if (!parsedKey) {
      this.store.recordAudit({
        requestId,
        caller: "wecom",
        action: "CARD_ACTION_IGNORED",
        decision: "ALLOW",
        result: "REJECTED",
        errorCode: "INVALID_REQUEST",
        detail: { external_user_id: maskUser(fromUser) },
      });
      return success();
    }

    if (taskId && taskId !== parsedKey.actionId) {
      this.store.recordAudit({
        requestId,
        caller: "wecom",
        action: "CARD_ACTION_TASK_MISMATCH",
        resource: `action:${parsedKey.actionId}`,
        decision: "DENY",
        result: "REJECTED",
        errorCode: "INVALID_REQUEST",
        detail: { external_user_id: maskUser(fromUser) },
      });
      return success();
    }

    const input: CardActionInput = {
      requestId,
      fromUser,
      actionId: parsedKey.actionId,
      decision: parsedKey.decision,
      ...(taskId ? { taskId } : {}),
    };
    this.store.recordAudit({
      requestId,
      caller: "wecom",
      action: "CARD_ACTION_RECEIVED",
      resource: `action:${parsedKey.actionId}`,
      decision: "ALLOW",
      result: "SUCCESS",
      detail: { decision: parsedKey.decision, external_user_id: maskUser(fromUser) },
    });

    const handler = this.options.onCardAction;
    if (!handler) {
      this.store.recordAudit({
        requestId,
        caller: "wecom",
        action: "CARD_ACTION_UNHANDLED",
        resource: `action:${parsedKey.actionId}`,
        decision: "DENY",
        result: "REJECTED",
        errorCode: "INTERNAL_ERROR",
      });
      return success();
    }

    try {
      const pending = handler(input);
      if (pending && typeof (pending as Promise<void>).catch === "function") {
        (pending as Promise<void>).catch((err: unknown) => {
          log.error("card action failed", {
            action_id: parsedKey.actionId,
            error: err instanceof Error ? err.message : String(err),
          });
        });
      }
    } catch (err) {
      log.error("card action failed", {
        action_id: parsedKey.actionId,
        error: err instanceof Error ? err.message : String(err),
      });
    }
    return success();
  }

  /** 未绑定回执：异步发送，异常只记录日志，不影响回调应答 */
  private notifyUnbound(input: UnboundNoticeInput): void {
    const handler = this.options.onUnbound;
    if (!handler) return;
    try {
      const pending = handler(input);
      if (pending && typeof (pending as Promise<void>).catch === "function") {
        (pending as Promise<void>).catch((err: unknown) => {
          log.warn("unbound notice handler failed", {
            error: err instanceof Error ? err.message : String(err),
          });
        });
      }
    } catch (err) {
      log.warn("unbound notice handler failed", {
        error: err instanceof Error ? err.message : String(err),
      });
    }
  }

  private allowInbound(externalUserId: string): boolean {
    const limit = this.config.maxInboundPerMinute;
    if (limit <= 0) return true;
    const now = Date.now();
    const windowStart = Math.floor(now / 60000) * 60000;
    const bucket = this.rateBuckets.get(externalUserId);
    if (!bucket || bucket.windowStart !== windowStart) {
      this.rateBuckets.set(externalUserId, { windowStart, count: 1 });
      return true;
    }
    if (bucket.count >= limit) return false;
    bucket.count += 1;
    return true;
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
