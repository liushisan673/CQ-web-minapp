import type { InboundPolicyMode, ServiceConfig } from "./config.js";

export type InboundPolicyInput = {
  externalUserId: string;
  /** 群聊 chatid；私聊为空 */
  externalChatId?: string | null;
};

export type InboundPolicyDecision = {
  allowed: boolean;
  /** 拒绝原因，写入审计 detail，不返回给企微 */
  reason?: "dm_disabled" | "dm_not_allowed" | "group_disabled" | "group_not_allowed" | "group_sender_not_allowed";
};

function modeOf(value: InboundPolicyMode | undefined): InboundPolicyMode {
  return value ?? "open";
}

/**
 * 入站访问策略：
 * - 单聊：dmPolicy + allowFrom
 * - 群聊：groupPolicy + groupAllowFrom，再叠加按群的发送者白名单
 *
 * 这里只做“是否允许进入处理链路”，不负责身份绑定；绑定在 inbound.ts 后续步骤校验。
 */
export function evaluateInboundPolicy(
  config: ServiceConfig,
  input: InboundPolicyInput,
): InboundPolicyDecision {
  const userId = input.externalUserId.trim();
  const chatId = input.externalChatId?.trim();

  if (chatId) {
    const policy = modeOf(config.groupPolicy);
    if (policy === "disabled") {
      return { allowed: false, reason: "group_disabled" };
    }
    if (policy === "allowlist" && !(config.groupAllowFrom ?? []).includes(chatId)) {
      return { allowed: false, reason: "group_not_allowed" };
    }
    const senderAllow = config.groupSenderAllowFrom?.[chatId];
    if (senderAllow && senderAllow.length > 0 && !senderAllow.includes(userId)) {
      return { allowed: false, reason: "group_sender_not_allowed" };
    }
    return { allowed: true };
  }

  const policy = modeOf(config.dmPolicy);
  if (policy === "disabled") {
    return { allowed: false, reason: "dm_disabled" };
  }
  if (policy === "allowlist" && !(config.allowFrom ?? []).includes(userId)) {
    return { allowed: false, reason: "dm_not_allowed" };
  }
  return { allowed: true };
}

/**
 * 群聊文本通常带 `@机器人名` 前缀；只剥离开头的一个/多个 mention，避免误删正文中的 @。
 * 例：`@企微助手 帮我查一下` → `帮我查一下`
 */
export function stripGroupMention(text: string): string {
  return text.replace(/^\s*(?:@[^\s@]+(?:\s+|(?=@)))+/, "").trim();
}
