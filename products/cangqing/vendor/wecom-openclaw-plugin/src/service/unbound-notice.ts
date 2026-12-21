import type { BotClient } from "./bot.js";
import type { ServiceConfig } from "./config.js";
import { ServiceError } from "./errors.js";
import { log } from "./logger.js";
import type { Store } from "./store.js";
import type { WeComClient } from "./wecom-client.js";

/**
 * 未绑定回执。
 *
 * 未绑定用户的消息目前会被直接拒绝（不建影子账号），但企业微信侧只看到
 * success，用户侧表现为「机器人不理我」。这里在拒绝后异步回一条固定文案，
 * 明确告知需要先完成绑定，给用户一个可解释的失败。
 *
 * 约束：
 * - 默认只回单聊（WECOM_UNBOUND_NOTICE=dm），避免在群里刷屏；group 需显式 all。
 * - 同一用户按 WECOM_UNBOUND_NOTICE_INTERVAL_SECONDS 频控，默认 24 小时。
 * - 发送失败只落审计与日志，不向回调抛错（回调必须立即应答企微）。
 */

const DEFAULT_DM_TEXT =
  "你尚未完成企业微信身份绑定，暂时无法使用 AI 助手。请联系管理员完成绑定后再试。";
const DEFAULT_GROUP_TEXT =
  "群内有成员尚未完成企业微信身份绑定，暂时无法响应。请联系管理员完成绑定。";

export type UnboundNoticeChannel = "app" | "wecom_bot";

export type UnboundNoticeInput = {
  requestId: string;
  channel: UnboundNoticeChannel;
  externalUserId: string;
  /** 群聊为 chatid；单聊为空 */
  externalChatId?: string | null;
};

export type UnboundNoticeDeps = {
  config: ServiceConfig;
  store: Store;
  client: WeComClient;
  bot?: BotClient;
};

export type UnboundNoticeResult = "sent" | "skipped" | "failed";

export async function sendUnboundNotice(
  deps: UnboundNoticeDeps,
  input: UnboundNoticeInput,
): Promise<UnboundNoticeResult> {
  const scope = deps.config.unboundNotice ?? "dm";
  if (scope === "off") return "skipped";

  const chatId = input.externalChatId?.trim() || "";
  const isGroup = chatId.length > 0;
  if (isGroup && scope !== "all") return "skipped";

  const interval = deps.config.unboundNoticeIntervalSeconds ?? 86400;
  if (!deps.store.claimUnboundNotice(input.externalUserId, interval)) {
    return "skipped";
  }

  const text = isGroup ? DEFAULT_GROUP_TEXT : deps.config.unboundNoticeText || DEFAULT_DM_TEXT;
  const resource = isGroup
    ? `wecom:${deps.config.corpId}:chat:${chatId}`
    : `wecom:${deps.config.corpId}:user:${input.externalUserId}`;
  const started = Date.now();

  try {
    if (input.channel === "wecom_bot") {
      if (!deps.bot) {
        throw new ServiceError("BOT_UNAVAILABLE", "智能机器人能力未启用");
      }
      await deps.bot.sendMessage({
        chatId: isGroup ? chatId : input.externalUserId,
        chatType: isGroup ? "group" : "single",
        content: text,
        markdown: false,
      });
    } else {
      await deps.client.sendMessage({
        ...(isGroup ? { chatId } : { toUser: input.externalUserId }),
        text,
        markdown: false,
      });
    }
    deps.store.recordAudit({
      requestId: input.requestId,
      caller: input.channel === "wecom_bot" ? "wecom_bot" : "wecom",
      action: "CHANNEL_UNBOUND_NOTICE",
      resource,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: { channel: input.channel, chat_type: isGroup ? "group" : "single" },
    });
    return "sent";
  } catch (err) {
    const code = err instanceof ServiceError ? err.code : "WECOM_API_ERROR";
    deps.store.recordAudit({
      requestId: input.requestId,
      caller: input.channel === "wecom_bot" ? "wecom_bot" : "wecom",
      action: "CHANNEL_UNBOUND_NOTICE",
      resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: code,
      latencyMs: Date.now() - started,
      detail: { channel: input.channel, chat_type: isGroup ? "group" : "single" },
    });
    log.warn("unbound notice failed", {
      request_id: input.requestId,
      channel: input.channel,
      chat_type: isGroup ? "group" : "single",
      error: err instanceof Error ? err.message : String(err),
    });
    return "failed";
  }
}
