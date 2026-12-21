import type { ServiceConfig } from "./config.js";
import type { BindingRow, Store } from "./store.js";

/**
 * 身份绑定解析。
 *
 * - strict（默认）：入站发送者必须已存在 channel_binding，否则按未绑定处理。
 * - auto：首次消息按模板派生 subject_id 并落库，之后与手工绑定完全等价。
 *
 * 模板必须包含 {userid}（启动期校验），避免整个企业映射到同一个主体。
 */
export function renderSubjectId(
  template: string,
  params: { userid: string; corpId: string; tenantId: string },
): string {
  return template
    .replaceAll("{userid}", params.userid)
    .replaceAll("{corpId}", params.corpId)
    .replaceAll("{tenantId}", params.tenantId)
    .trim();
}

/** auto 模式下派生 subject_id；strict 模式或无法派生时返回 null */
export function autoBindingSubject(config: ServiceConfig, externalUserId: string): string | null {
  if (config.bindingMode !== "auto") return null;
  const userid = externalUserId.trim();
  if (!userid) return null;
  const subject = renderSubjectId(config.bindingSubjectTemplate ?? "{userid}", {
    userid,
    corpId: config.corpId,
    tenantId: config.tenantId,
  });
  return subject || null;
}

export type InboundBindingInput = {
  config: ServiceConfig;
  store: Store;
  externalUserId: string;
  requestId: string;
  /** 审计调用方标识：wecom（自建应用）/ wecom_bot（智能机器人） */
  caller: string;
  channel: string;
};

/** 读取入站发送者的有效绑定；auto 模式下首次消息自动建立并写审计 */
export function resolveInboundBinding(input: InboundBindingInput): BindingRow | undefined {
  const existing = input.store.getBinding(input.externalUserId);
  if (existing) return existing;

  const subjectId = autoBindingSubject(input.config, input.externalUserId);
  if (!subjectId) return undefined;

  const { binding, created } = input.store.ensureBinding(input.externalUserId, subjectId);
  if (created) {
    input.store.recordAudit({
      requestId: input.requestId,
      caller: input.caller,
      action: "CHANNEL_BINDING_AUTO_CREATED",
      resource: input.externalUserId,
      decision: "ALLOW",
      result: "SUCCESS",
      detail: { subject_id: subjectId, channel: input.channel },
    });
  }
  return binding;
}
