import type { ServiceConfig } from "./config.js";
import { ServiceError } from "./errors.js";
import { log } from "./logger.js";
import type { PendingActionRow, Store } from "./store.js";
import type { WeComClient } from "./wecom-client.js";

/**
 * 人工确认卡片的发送与按钮回调解析。
 *
 * 卡片只发给配置的确认人；发送失败不回滚待确认操作，管理端 REST 仍可确认/取消。
 * 审计只记录接收人数量与 action_id，不落 userid 明细。
 */

export type CardActionInput = {
  requestId: string;
  fromUser: string;
  actionId: string;
  decision: "confirm" | "cancel";
  taskId?: string;
};

export type ConfirmationDeps = {
  config: ServiceConfig;
  store: Store;
  client: WeComClient;
};

export function parseCardActionKey(key: string): { decision: "confirm" | "cancel"; actionId: string } | null {
  const match = /^(confirm|cancel):(act_[A-Za-z0-9]{1,60})$/.exec(key.trim());
  if (!match) return null;
  return { decision: match[1] as "confirm" | "cancel", actionId: match[2]! };
}

export async function notifyPendingAction(
  deps: ConfirmationDeps,
  row: PendingActionRow,
): Promise<void> {
  const approvers = deps.config.confirmApprovers ?? [];
  if (approvers.length === 0) {
    // 没有确认人时无法发卡片，但必须留下可观测记录，避免待办静默过期
    deps.store.recordAudit({
      requestId: row.request_id,
      caller: "system",
      action: "CONFIRMATION_CARD_SKIPPED",
      resource: row.resource,
      decision: "ALLOW",
      result: "SUCCESS",
      detail: { action_id: row.id, action: row.action, reason: "no_approvers" },
    });
    log.warn("confirmation card skipped: no approvers", {
      action_id: row.id,
      action: row.action,
    });
    return;
  }

  const started = Date.now();
  try {
    await deps.client.sendConfirmationCard({
      toUsers: approvers,
      actionId: row.id,
      action: row.action,
      resource: row.resource,
      expiresAt: row.expires_at,
    });
    deps.store.recordAudit({
      requestId: row.request_id,
      caller: "system",
      action: "CONFIRMATION_CARD_SENT",
      resource: row.resource,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: { action_id: row.id, action: row.action, approvers: approvers.length },
    });
  } catch (err) {
    const code = err instanceof ServiceError ? err.code : "INTERNAL_ERROR";
    deps.store.recordAudit({
      requestId: row.request_id,
      caller: "system",
      action: "CONFIRMATION_CARD_SENT",
      resource: row.resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: code,
      latencyMs: Date.now() - started,
      detail: { action_id: row.id, action: row.action, approvers: approvers.length },
    });
  }
}
