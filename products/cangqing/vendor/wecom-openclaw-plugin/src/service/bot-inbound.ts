import crypto from "node:crypto";
import { WecomCrypto } from "@wecom/aibot-node-sdk";
import { resolveInboundBinding } from "./binding.js";
import type { ServiceConfig } from "./config.js";
import { ServiceError } from "./errors.js";
import type { CallbackResult } from "./inbound.js";
import { log } from "./logger.js";
import { evaluateInboundPolicy, stripGroupMention } from "./policy.js";
import type { Store } from "./store.js";
import type { UnboundNoticeInput } from "./unbound-notice.js";

/**
 * 智能机器人（aibot）入站 JSON 回调。
 *
 * 复用插件层 webhook 模式的报文格式：POST body 为 { encrypt } JSON（兼容
 * Encrypt 大写），query 携带 msg_signature/timestamp/nonce；解密后是 Bot 消息
 * JSON（msgtype/aibotid/chattype/chatid/from.userid 等）。URL 验证（GET echostr）
 * 与企微回调一致，返回明文。
 *
 * 只分发真实用户消息：发送者缺失或为 sys、群聊缺 chatid 的报文直接忽略；
 * aibotid 白名单（WECOM_BOT_IDS）配置后不匹配的机器人被拒绝。入站复用
 * inbound_job / 绑定 / 单聊群聊策略 / 去重 / 限流 / 审计，事件类型为
 * wecom.bot.message.received。应答与插件一致：加密 JSON 包装（text/plain）。
 */

export type BotInboundResult = CallbackResult;

export type BotInboundOptions = {
  /** 未绑定用户回执；实现应异步执行，回调仍立即应答 */
  onUnbound?: (input: UnboundNoticeInput) => void | Promise<void>;
};

type RateBucket = { windowStart: number; count: number };

export type BotCallbackMessage = {
  msgtype?: string;
  msgid?: string;
  aibotid?: string;
  chattype?: "single" | "group";
  chatid?: string;
  /** 部分回调版本会带群名；字段名兼容多种写法 */
  chat_name?: string;
  chatname?: string;
  room_name?: string;
  room_topic?: string;
  chat?: { name?: string; chat_name?: string };
  from?: { userid?: string };
  text?: { content?: string };
  voice?: { content?: string };
  image?: { url?: string; aeskey?: string };
  file?: { url?: string; filename?: string; file_name?: string; aeskey?: string };
  video?: { url?: string; aeskey?: string };
  mixed?: { msg_item?: Array<{ msgtype?: string; text?: { content?: string } }> };
  quote?: { text?: { content?: string } };
  event?: {
    eventtype?: string;
    template_card_event?: {
      task_id?: string;
      card_type?: string;
      selected_items?: {
        selected_item?: Array<{ question_key?: string; option_ids?: { option_id?: string[] } }>;
      };
    };
  };
};

/** 支持分发的消息类型（与插件层 webhook 分发一致） */
const PROCESSABLE_MSG_TYPES = ["text", "image", "file", "voice", "video", "mixed"];

/** 群名自登记句式：本群叫X / 本群名称是X / 群名是X / 登记群名：X */
const GROUP_NAME_COMMANDS = [
  /^本群名称(?:叫|是|为)?\s*[：:]*\s*(.+)$/,
  /^本群(?:叫|是|为)\s*[：:]*\s*(.+)$/,
  /^群名称?\s*(?:叫|是|为)?\s*[：:]\s*(.+)$/,
  /^登记群名\s*[：:]?\s*(.+)$/,
];

/**
 * 从群内消息文本里识别「群名登记」指令。
 *
 * 企微智能机器人的消息报文只带 chatid，不带群名，因此新群无法自动获知群名。
 * 让用户在群里 @机器人 说「本群叫：哈哈哈」，即可把 chatid ↔ 群名写入别名表，
 * 之后就能按群名发送。
 */
export function parseGroupNameCommand(text: string): string | undefined {
  const cleaned = text
    .trim()
    .replace(/^(?:@\S+\s*)+/, "")
    .trim();
  for (const pattern of GROUP_NAME_COMMANDS) {
    const matched = pattern.exec(cleaned);
    const name = matched?.[1]?.trim().replace(/[。.!！,，]$/, "");
    if (name && name.length <= 64) return name;
  }
  return undefined;
}

/** 从不同版本的回调字段里提取群名；没有就返回空串 */
export function extractBotChatName(message: BotCallbackMessage): string {
  const candidates = [
    message.chat_name,
    message.chatname,
    message.room_name,
    message.room_topic,
    message.chat?.name,
    message.chat?.chat_name,
  ];
  for (const item of candidates) {
    const text = String(item ?? "").trim();
    if (text) return text;
  }
  return "";
}

export class BotInboundIngestor {
  private cryptoClient: WecomCrypto | null = null;
  private readonly rateBuckets = new Map<string, RateBucket>();

  constructor(
    private readonly config: ServiceConfig,
    private readonly store: Store,
    private readonly options: BotInboundOptions = {},
  ) {}

  private get wecomCrypto(): WecomCrypto {
    this.cryptoClient ??= new WecomCrypto(
      this.config.botCallbackToken ?? "",
      this.config.botEncodingAESKey ?? "",
      this.config.corpId,
    );
    return this.cryptoClient;
  }

  /** GET URL 验证：解密 echostr 并返回明文 */
  verifyUrl(query: URLSearchParams): CallbackResult {
    const signature = query.get("msg_signature") ?? query.get("signature") ?? "";
    const timestamp = query.get("timestamp") ?? "";
    const nonce = query.get("nonce") ?? "";
    const echostr = query.get("echostr") ?? "";

    this.assertFreshTimestamp(timestamp);
    if (!echostr || !this.wecomCrypto.verifySignature(signature, timestamp, nonce, echostr)) {
      throw new ServiceError("WECOM_SIGNATURE_INVALID", "Bot URL 验证签名失败");
    }
    let plain: string;
    try {
      plain = this.wecomCrypto.decrypt(echostr);
    } catch {
      throw new ServiceError("WECOM_DECRYPT_FAILED", "Bot echostr 解密失败");
    }
    return { status: 200, contentType: "text/plain; charset=utf-8", body: plain };
  }

  /** POST 消息回调：验签 → 解密 → 过滤 → 入队；应答为加密 JSON 包装 */
  handleCallback(rawBody: string, query: URLSearchParams): BotInboundResult {
    const signature = query.get("msg_signature") ?? query.get("signature") ?? "";
    const timestamp = query.get("timestamp") ?? "";
    const nonce = query.get("nonce") ?? "";
    this.assertFreshTimestamp(timestamp);

    let body: Record<string, unknown>;
    try {
      body = JSON.parse(rawBody) as Record<string, unknown>;
    } catch {
      throw new ServiceError("INVALID_REQUEST", "Bot 回调报文不是合法 JSON");
    }
    const encrypted = String(body.encrypt ?? body.Encrypt ?? "");
    if (!encrypted) {
      throw new ServiceError("INVALID_REQUEST", "Bot 回调缺少 encrypt 字段");
    }
    if (!this.wecomCrypto.verifySignature(signature, timestamp, nonce, encrypted)) {
      throw new ServiceError("WECOM_SIGNATURE_INVALID", "Bot 回调验签失败");
    }

    let plain: string;
    try {
      plain = this.wecomCrypto.decrypt(encrypted);
    } catch {
      throw new ServiceError("WECOM_DECRYPT_FAILED", "Bot 回调解密失败");
    }

    let message: BotCallbackMessage;
    try {
      message = JSON.parse(plain) as BotCallbackMessage;
    } catch {
      throw new ServiceError("WECOM_DECRYPT_FAILED", "Bot 解密后的报文不是合法 JSON");
    }

    const requestId = `botcb_${crypto.randomUUID().replace(/-/g, "").slice(0, 16)}`;
    this.ingestMessage(message, requestId, plain);
    return this.encryptedReply(timestamp, nonce);
  }

  /**
   * 与传输无关的入站核心：HTTP 回调与 WS 长连接共用。
   * 过滤、机器人白名单、限流、访问策略、绑定校验、去重、会话映射、入队与审计都在这里。
   *
   * @param dedupeRaw 无 msgid 时用于生成去重哈希的原文
   */
  ingestMessage(message: BotCallbackMessage, requestId: string, dedupeRaw: string): void {
    const msgType = String(message.msgtype ?? "").trim();
    const eventType = String(message.event?.eventtype ?? "").trim();
    // 模板卡片点击事件：入队分发供订阅方消费（卡片状态更新由 WS 连接直接响应，见 bot-ws.ts）
    const isCardEvent = msgType === "event" && eventType === "template_card_event";

    // 流式刷新与其他事件：本服务只做入站分发，事件回调记录审计后忽略
    if (msgType === "stream" || (msgType === "event" && !isCardEvent)) {
      this.store.recordAudit({
        requestId,
        caller: "wecom_bot",
        action: "BOT_EVENT_IGNORED",
        decision: "ALLOW",
        result: "SUCCESS",
        detail: {
          msg_type: msgType,
          event_type: msgType === "event" ? eventType : undefined,
        },
      });
      return;
    }

    if (!isCardEvent && !PROCESSABLE_MSG_TYPES.includes(msgType)) {
      this.store.recordAudit({
        requestId,
        caller: "wecom_bot",
        action: "BOT_EVENT_IGNORED",
        decision: "ALLOW",
        result: "SUCCESS",
        detail: { msg_type: msgType, reason: "unknown_msg_type" },
      });
      return;
    }

    // 只处理真实用户消息（对齐插件层 shouldProcessBotInboundMessage）
    const fromUser = String(message.from?.userid ?? "").trim();
    if (!fromUser || fromUser.toLowerCase() === "sys") {
      this.store.recordAudit({
        requestId,
        caller: "wecom_bot",
        action: "BOT_SENDER_IGNORED",
        decision: "ALLOW",
        result: "SUCCESS",
        detail: { msg_type: msgType, reason: fromUser ? "system_sender" : "missing_sender" },
      });
      return;
    }

    const chatType = String(message.chattype ?? "single").toLowerCase() === "group" ? "group" : "single";
    const chatId = chatType === "group" ? String(message.chatid ?? "").trim() : "";
    if (chatType === "group" && !chatId) {
      this.store.recordAudit({
        requestId,
        caller: "wecom_bot",
        action: "BOT_SENDER_IGNORED",
        decision: "ALLOW",
        result: "SUCCESS",
        detail: { msg_type: msgType, reason: "missing_chatid" },
      });
      return;
    }

    // aibotid 白名单：签名匹配也要确认消息来自预期的机器人
    const expectedBotIds = this.config.botIds ?? [];
    const inboundBotId = String(message.aibotid ?? "").trim();
    if (expectedBotIds.length > 0 && (!inboundBotId || !expectedBotIds.includes(inboundBotId))) {
      this.store.recordAudit({
        requestId,
        caller: "wecom_bot",
        action: "BOT_ID_MISMATCH",
        decision: "DENY",
        result: "REJECTED",
        errorCode: "FORBIDDEN_SCOPE",
        detail: { inbound_bot_id: inboundBotId || "(empty)" },
      });
      return;
    }

    if (!this.allowInbound(fromUser)) {
      this.store.recordAudit({
        requestId,
        caller: "wecom_bot",
        action: "BOT_MESSAGE_RECEIVED",
        decision: "DENY",
        result: "REJECTED",
        errorCode: "RATE_LIMITED",
        detail: { external_user_id: maskUser(fromUser) },
      });
      return;
    }

    const conversationKey =
      chatType === "group"
        ? `wecom:${this.config.corpId}:chat:${chatId}`
        : `wecom:${this.config.corpId}:user:${fromUser}`;

    const policy = evaluateInboundPolicy(this.config, {
      externalUserId: fromUser,
      ...(chatId ? { externalChatId: chatId } : {}),
    });
    if (!policy.allowed) {
      this.store.recordAudit({
        requestId,
        caller: "wecom_bot",
        action: "BOT_MESSAGE_RECEIVED",
        resource: conversationKey,
        decision: "DENY",
        result: "REJECTED",
        errorCode: "FORBIDDEN_SCOPE",
        detail: { external_user_id: maskUser(fromUser), reason: policy.reason },
      });
      return;
    }

    const msgId = String(message.msgid ?? "").trim();
    const dedupeKey = msgId
      ? `wecom:${this.config.corpId}:bot:${msgId}`
      : `wecom:${this.config.corpId}:bot:sha256:${crypto.createHash("sha256").update(dedupeRaw).digest("hex")}`;

    const binding = resolveInboundBinding({
      config: this.config,
      store: this.store,
      externalUserId: fromUser,
      requestId,
      caller: "wecom_bot",
      channel: "wecom_bot",
    });
    const jobId = `in_${crypto.randomUUID().replace(/-/g, "")}`;
    if (!binding) {
      const { inserted, id } = this.store.insertInboundJob({
        id: jobId,
        dedupeKey,
        corpId: this.config.corpId,
        externalUserId: fromUser,
        externalChatId: chatId || null,
        conversationKey,
        msgType,
        payload: JSON.stringify({ event_id: jobId, conversation_key: conversationKey, msg_type: msgType }),
        maxAttempts: this.config.subscriptionMaxAttempts,
      });
      if (inserted) {
        this.store.rejectInboundJob(id, "IDENTITY_UNBOUND");
        this.store.recordAudit({
          requestId,
          caller: "wecom_bot",
          action: "BOT_IDENTITY_UNBOUND",
          resource: conversationKey,
          decision: "DENY",
          result: "REJECTED",
          errorCode: "IDENTITY_UNBOUND",
          detail: { external_user_id: maskUser(fromUser) },
        });
        this.notifyUnbound({
          requestId,
          channel: "wecom_bot",
          externalUserId: fromUser,
          externalChatId: chatId || null,
        });
      }
      return;
    }

    const content = extractBotContent(message);
    const declaredGroupName =
      chatType === "group" ? parseGroupNameCommand(content.text) : undefined;
    const chatName =
      chatType === "group" ? extractBotChatName(message) || declaredGroupName || "" : "";
    if (chatType === "group" && chatName && chatId) {
      this.store.upsertConversationAlias({
        aliasType: "chat",
        externalId: chatId,
        displayName: chatName,
        corpId: this.config.corpId,
      });
    }

    this.store.ensureConversation({
      conversationKey,
      corpId: this.config.corpId,
      externalUserId: fromUser,
      ...(chatId ? { externalChatId: chatId } : {}),
      channel: "wecom_bot",
    });

    const text = !isCardEvent && chatType === "group" ? stripGroupMention(content.text) : content.text;
    const { inserted } = this.store.insertInboundJob({
      id: jobId,
      dedupeKey,
      corpId: this.config.corpId,
      externalUserId: fromUser,
      externalChatId: chatId || null,
      conversationKey,
      msgType,
      payload: JSON.stringify({
        event_id: jobId,
        event_type: isCardEvent ? "wecom.bot.template_card.event" : "wecom.bot.message.received",
        tenant_id: this.config.tenantId,
        corp_id: this.config.corpId,
        channel: "wecom_bot",
        conversation_key: conversationKey,
        external_user_id: fromUser,
        external_chat_id: chatId || null,
        chat_type: chatType,
        chat_name: chatName || null,
        needs_group_name: chatType === "group" && !chatName,
        aibot_id: inboundBotId || null,
        msg_type: msgType,
        text,
        external_message_id: msgId || null,
        subject_id: binding.subject_id,
        ...(isCardEvent
          ? {
              task_id: String(message.event?.template_card_event?.task_id ?? ""),
              template_card_event: message.event?.template_card_event ?? {},
            }
          : {
              ...(content.media ? { media: content.media } : {}),
              ...(content.quote ? { quote: content.quote } : {}),
            }),
      }),
      maxAttempts: this.config.subscriptionMaxAttempts,
    });

    if (!inserted) {
      this.store.recordAudit({
        requestId,
        caller: "wecom_bot",
        action: "BOT_MESSAGE_DUPLICATE",
        resource: conversationKey,
        decision: "ALLOW",
        result: "SUCCESS",
        detail: { dedupe_key: dedupeKey },
      });
      return;
    }

    this.store.recordAudit({
      requestId,
      caller: "wecom_bot",
      action: "BOT_MESSAGE_RECEIVED",
      resource: conversationKey,
      decision: "ALLOW",
      result: "SUCCESS",
      detail: {
        msg_type: msgType,
        chat_type: chatType,
        chat_name: chatName || null,
        external_user_id: maskUser(fromUser),
        ...(isCardEvent ? { event_type: eventType } : {}),
      },
    });
    return;
  }

  /** 应答与插件层一致：加密 JSON 包装，以 text/plain 返回 */
  private encryptedReply(timestamp: string, nonce: string): BotInboundResult {
    let body: string;
    try {
      const { encrypt, signature } = this.wecomCrypto.encrypt("{}", timestamp, nonce);
      body = JSON.stringify({ encrypt, msgsignature: signature, timestamp, nonce });
    } catch (err) {
      // 加密应答失败时降级为明文 success，避免企微无限重试
      log.warn("bot encrypted reply failed", { error: err instanceof Error ? err.message : String(err) });
      return { status: 200, contentType: "text/plain; charset=utf-8", body: "success" };
    }
    return { status: 200, contentType: "text/plain; charset=utf-8", body };
  }

  /** 未绑定回执：异步发送，异常只记录日志，不影响回调应答 */
  private notifyUnbound(input: UnboundNoticeInput): void {
    const handler = this.options.onUnbound;
    if (!handler) return;
    try {
      const pending = handler(input);
      if (pending && typeof (pending as Promise<void>).catch === "function") {
        (pending as Promise<void>).catch((err: unknown) => {
          log.warn("bot unbound notice handler failed", {
            error: err instanceof Error ? err.message : String(err),
          });
        });
      }
    } catch (err) {
      log.warn("bot unbound notice handler failed", {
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

/** 按消息类型提取文本与媒体信息（对齐插件层 buildInboundBody 语义） */
function extractBotContent(msg: BotCallbackMessage): {
  text: string;
  media?: { media_type: string; url?: string; file_name?: string; aeskey?: string };
  quote?: { text?: string };
} {
  switch (msg.msgtype) {
    case "text":
      return { text: String(msg.text?.content ?? "") };
    case "voice":
      return { text: String(msg.voice?.content ?? ""), media: { media_type: "voice" } };
    case "image":
      return {
        text: "",
        ...(msg.image?.url
          ? {
              media: {
                media_type: "image",
                url: msg.image.url,
                ...(msg.image.aeskey ? { aeskey: msg.image.aeskey } : {}),
              },
            }
          : {}),
      };
    case "file": {
      const fileName = msg.file?.filename ?? msg.file?.file_name;
      return {
        text: fileName ? `[file] ${fileName}` : "",
        ...(msg.file?.url
          ? {
              media: {
                media_type: "file",
                url: msg.file.url,
                ...(fileName ? { file_name: fileName } : {}),
                ...(msg.file.aeskey ? { aeskey: msg.file.aeskey } : {}),
              },
            }
          : {}),
      };
    }
    case "video":
      return {
        text: "",
        ...(msg.video?.url
          ? {
              media: {
                media_type: "video",
                url: msg.video.url,
                ...(msg.video.aeskey ? { aeskey: msg.video.aeskey } : {}),
              },
            }
          : {}),
      };
    case "mixed": {
      const parts = (msg.mixed?.msg_item ?? [])
        .map((item) => (item.msgtype === "text" ? String(item.text?.content ?? "") : `[${item.msgtype ?? "media"}]`))
        .filter(Boolean);
      return { text: parts.join("\n") };
    }
    default:
      return { text: "" };
  }
}

function maskUser(userId: string): string {
  if (userId.length <= 4) return "***";
  return `***${userId.slice(-4)}`;
}
