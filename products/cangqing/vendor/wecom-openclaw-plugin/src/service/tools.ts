import crypto from "node:crypto";
import type { AuthContext } from "./auth.js";
import { requireScope } from "./auth.js";
import type { ApprovalAppClient } from "./approval-app.js";
import { createApprovalCategoryTools } from "./approval-tools.js";
import type { CheckinAppClient } from "./checkin-app.js";
import { createCheckinCategoryTools } from "./checkin-tools.js";
import type { ReportAppClient } from "./report-app.js";
import { createReportCategoryTools } from "./report-tools.js";
import type { HrAppClient } from "./hr-app.js";
import { createHrCategoryTools } from "./hr-tools.js";
import type { BotClient, BotMediaType } from "./bot.js";
import { createUnavailableBotClient } from "./bot.js";
import { createBotEmailCategoryTools } from "./bot-email-tools.js";
import type { BotMailClient } from "./bot-mail-http.js";
import type { BotScheduleClient } from "./bot-schedule-http.js";
import { createBotScheduleCategoryTools } from "./bot-schedule-tools.js";
import type { BotTodoClient } from "./bot-todo-http.js";
import { createBotTodoCategoryTools } from "./bot-todo-tools.js";
import type { BotMeetingClient } from "./bot-meeting-http.js";
import { createBotMeetingCategoryTools } from "./bot-meeting-tools.js";
import type { BotContactClient } from "./bot-contact-http.js";
import { createBotContactsCategoryTools } from "./bot-contacts-tools.js";
import { getCapabilities } from "./capabilities.js";
import type { ServiceConfig } from "./config.js";
import { notifyPendingAction, type CardActionInput } from "./confirmation.js";
import { isoAfter, isoNow } from "./db.js";
import type { DirectoryClient, DirectoryUser } from "./directory.js";
import { createUnavailableDirectoryClient } from "./directory.js";
import type { DocClient, RedactionCount } from "./doc.js";
import {
  createUnavailableDocClient,
  maskSensitiveText,
  redactTerms,
  truncateByBytes,
} from "./doc.js";
import { createDocCategoryTools, type DocToolBridges } from "./doc-tools.js";
import { createEmailCategoryTools } from "./email-tools.js";
import { describeError, ServiceError, type ErrorCode } from "./errors.js";
import type { ExmailAppClient } from "./exmail-app.js";
import type { ScheduleAppClient } from "./schedule-app.js";
import { createScheduleCategoryTools } from "./schedule-tools.js";
import type { MeetingAppClient } from "./meeting-app.js";
import { createMeetingCategoryTools } from "./meeting-tools.js";
import type { MeetingRoomAppClient } from "./meetingroom-app.js";
import { createMeetingRoomCategoryTools } from "./meetingroom-tools.js";
import type { ContactsAppClient } from "./contacts-app.js";
import { createContactsCategoryTools } from "./contacts-tools.js";
import type { TodoAppClient } from "./todo-app.js";
import { createTodoCategoryTools } from "./todo-tools.js";
import type { KfClient } from "./kf.js";
import { createUnavailableKfClient } from "./kf.js";
import { createKfCategoryTools, type KfBridges } from "./kf-tools.js";
import { createMessageCategoryTools, type MessageBridges } from "./message-tools.js";
import { createPlatformCategoryTools, type PlatformBridges } from "./platform-tools.js";
import { createSetupTools } from "./setup-tools.js";
import { log } from "./logger.js";
import type {
  SmartSheetClient,
  SmartSheetField,
  SmartSheetOperation,
  SmartSheetRecord,
  SmartSheetSheet,
} from "./smartsheet.js";
import {
  createUnavailableSmartSheetClient,
  maskIdentifier,
  smartSheetScopeOf,
} from "./smartsheet.js";
import type {
  AppResourcePlane,
  AppResourceRow,
  AppResourceType,
  ConversationAliasType,
  ConversationChannel,
  ConversationKind,
  ConversationRow,
  PendingActionRow,
  ResourceType,
  Store,
} from "./store.js";
import {
  APP_RESOURCE_PLANES,
  APP_RESOURCE_TYPES,
} from "./store.js";
import {
  resolveResources,
  type ResolvedResource,
  type ResolveDeps,
} from "./resource-resolver.js";
import { splitTextByBytes } from "./text.js";
import { requireResourceAcl, requireScopeWithAudit } from "./tool-guards.js";
import type { WeComClient, WeComMediaType } from "./wecom-client.js";
import type { WedocAppClient } from "./wedoc-app.js";

export type ToolDeps = {
  config: ServiceConfig;
  store: Store;
  client: WeComClient;
  /** 智能表格客户端；未注入时能力返回 SMARTSHEET_UNAVAILABLE，不会猜测官方端点 */
  smartSheet?: SmartSheetClient;
  /** robot-plane 智能表格客户端：直接消费文档 URL（s3_...） */
  robotSmartSheet?: SmartSheetClient;
  /** 文档客户端（robot-plane）；未注入时 robot 动作返回 DOC_UNAVAILABLE */
  doc?: DocClient;
  /** 自建应用文档客户端（app-plane）；未注入时 app 动作返回 DOC_UNAVAILABLE */
  wedocApp?: WedocAppClient;
  /** 自建应用邮件客户端；未注入时邮件动作返回 EMAIL_UNAVAILABLE */
  emailApp?: ExmailAppClient;
  /** 智能机器人邮件客户端；未注入时 bot-email 返回 BOT_EMAIL_UNAVAILABLE */
  botMail?: BotMailClient;
  /** 智能机器人日程客户端；未注入时 bot-schedule 返回 BOT_SCHEDULE_UNAVAILABLE */
  botSchedule?: BotScheduleClient;
  /** 自建应用日程客户端；未注入时 app-schedule 返回 SCHEDULE_UNAVAILABLE */
  scheduleApp?: ScheduleAppClient;
  /** 自建应用会议客户端；未注入时 app-meeting 返回 MEETING_UNAVAILABLE */
  meetingApp?: MeetingAppClient;
  /** 自建应用会议室客户端；未注入时 app-meetingroom 返回 MEETINGROOM_UNAVAILABLE */
  meetingroomApp?: MeetingRoomAppClient;
  /** 自建应用通讯录客户端；未注入时 app-Contacts-* 返回 CONTACTS_UNAVAILABLE */
  contactsApp?: ContactsAppClient;
  /** 自建应用待办客户端；未注入时 app-todo 返回 TODO_UNAVAILABLE */
  todoApp?: TodoAppClient;
  /** 自建应用审批客户端；未注入时 app-oa 返回 APPROVAL_UNAVAILABLE */
  approvalApp?: ApprovalAppClient;
  /** 自建应用打卡客户端；未注入时 app-checkin 返回 CHECKIN_UNAVAILABLE */
  checkinApp?: CheckinAppClient;
  /** 自建应用汇报客户端；未注入时 app-report 返回 REPORT_UNAVAILABLE */
  reportApp?: ReportAppClient;
  /** 自建应用人事助手客户端；未注入时 app-hr 返回 HR_UNAVAILABLE */
  hrApp?: HrAppClient;
  /** 智能机器人待办客户端；未注入时 bot-todo 返回 BOT_TODO_UNAVAILABLE */
  botTodo?: BotTodoClient;
  /** 智能机器人会议客户端；未注入时 bot-meeting 返回 BOT_MEETING_UNAVAILABLE */
  botMeeting?: BotMeetingClient;
  /** 智能机器人通讯录客户端；未注入时 bot-contacts 返回 BOT_CONTACT_UNAVAILABLE */
  botContact?: BotContactClient;
  /** 微信客服客户端；未注入时能力返回 KF_UNAVAILABLE */
  kf?: KfClient;
  /** 智能机器人客户端；未注入时能力返回 BOT_UNAVAILABLE */
  bot?: BotClient;
  /** 通讯录只读客户端；未注入时能力返回 DIRECTORY_UNAVAILABLE */
  directory?: DirectoryClient;
  /** 首次接入配置服务；未注入时不注册 wecom-setup 工具（单测/嵌入场景） */
  setup?: import("./setup.js").SetupService;
};

export type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  /** 缺省表示公共工具：任意已认证调用方均可调用（如能力清单） */
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: { auth: AuthContext }) => Promise<unknown>;
};

export type SendMessageInput = {
  conversationKey: string;
  text?: string;
  markdown?: boolean;
  mediaId?: string;
  mediaType?: WeComMediaType;
  idempotencyKey?: string;
};

export type SendMessageResult = {
  conversation_key: string;
  chunks: number;
  sent: true;
  media_id?: string;
  req_id?: string;
};

/** 可进入出站重试的错误：明确失败或限流，重试不会造成「已发送却重复发送」 */
const RETRYABLE_OUTBOUND_CODES: ErrorCode[] = [
  "WECOM_API_ERROR",
  "WECOM_TOKEN_FAILED",
  "RATE_LIMITED",
];

/**
 * REST 与 MCP 共用的消息发送内核。
 * 门面层只做参数转换，不允许各自实现业务逻辑。
 */
export async function sendConversationMessage(
  deps: ToolDeps,
  auth: AuthContext,
  input: SendMessageInput,
): Promise<SendMessageResult> {
  requireScope(auth, "message.send");
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }
  if (!input.conversationKey) {
    throw new ServiceError("INVALID_REQUEST", "conversation_key 不能为空");
  }
  const text = input.text?.trim() ? input.text : "";
  const hasMedia = Boolean(input.mediaId?.trim());
  if (!text && !hasMedia) {
    throw new ServiceError("INVALID_REQUEST", "text 与 media_id 至少提供一个");
  }
  if (hasMedia && !input.mediaType) {
    throw new ServiceError("INVALID_REQUEST", "发送媒体时必须提供 media_type");
  }
  if (hasMedia && text) {
    throw new ServiceError("INVALID_REQUEST", "text 与 media_id 只能二选一；需要配文时请分两次发送");
  }
  if (input.mediaType && !["image", "voice", "video", "file"].includes(input.mediaType)) {
    throw new ServiceError("INVALID_REQUEST", "media_type 必须是 image/voice/video/file");
  }

  const started = Date.now();
  const conversation = deps.store.getConversation(input.conversationKey);
  if (!conversation) {
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "MESSAGE_SEND",
      resource: input.conversationKey,
      decision: "DENY",
      result: "REJECTED",
      errorCode: "FORBIDDEN_RESOURCE",
      latencyMs: Date.now() - started,
    });
    throw new ServiceError("FORBIDDEN_RESOURCE", "会话不存在或不在可访问范围内");
  }

  // 机器人会话：按会话记录自动分流，调用方不需要再手工传 channel
  if (conversation.channel === "wecom_bot") {
    if (hasMedia) {
      throw new ServiceError(
        "INVALID_REQUEST",
        "机器人会话不支持 media_id；请使用 /v1/bot/messages 上传并发送媒体",
      );
    }
    const chatId = conversation.external_chat_id || conversation.external_user_id;
    if (!chatId) {
      throw new ServiceError("INVALID_REQUEST", "机器人会话缺少 chat_id");
    }
    const botResult = await sendBotMessage(deps, auth, {
      chatId,
      chatType: conversation.external_chat_id ? "group" : "single",
      text,
      markdown: input.markdown,
      idempotencyKey: input.idempotencyKey,
    });
    return {
      conversation_key: input.conversationKey,
      chunks: botResult.chunks,
      sent: true as const,
      ...(botResult.req_id ? { req_id: botResult.req_id } : {}),
    };
  }

  // 客服会话有独立发送通道与幂等语义，不允许走应用消息兜底
  if (conversation.channel === "wecom_kf") {
    throw new ServiceError(
      "INVALID_REQUEST",
      "客服会话请使用 /v1/reply 或 /v1/kf/messages 发送",
    );
  }

  const idempotencyScope = `message.send:${auth.callerId}`;
  if (input.idempotencyKey) {
    const state = deps.store.beginIdempotency(idempotencyScope, input.idempotencyKey);
    if (state.state === "done") {
      deps.store.recordAudit({
        requestId: auth.requestId,
        caller: auth.callerId,
        action: "MESSAGE_SEND",
        resource: input.conversationKey,
        decision: "ALLOW",
        result: "SUCCESS",
        latencyMs: Date.now() - started,
        detail: { idempotent_replay: true },
      });
      return state.response as SendMessageResult;
    }
    if (state.state === "in_progress") {
      throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键的请求正在处理中");
    }
    if (state.state === "failed") {
      // 上一次失败已缓存（可能已进入出站重试队列），同键直接回放失败，避免重复发送
      const failure = (state.response as { error?: { code?: ErrorCode; message?: string } }).error;
      const code = failure?.code ?? "WECOM_API_ERROR";
      deps.store.recordAudit({
        requestId: auth.requestId,
        caller: auth.callerId,
        action: "MESSAGE_SEND",
        resource: input.conversationKey,
        decision: "ALLOW",
        result: "FAILURE",
        errorCode: code,
        latencyMs: Date.now() - started,
        detail: { idempotent_replay: true },
      });
      throw new ServiceError(code, failure?.message ?? "上一次发送失败，请使用新的幂等键重试");
    }
  }

  try {
    const result = hasMedia
      ? await deps.client.sendMedia({
          toUser: conversation.external_chat_id ? undefined : conversation.external_user_id,
          chatId: conversation.external_chat_id ?? undefined,
          mediaType: input.mediaType!,
          mediaId: input.mediaId!,
        })
      : await deps.client.sendMessage({
          toUser: conversation.external_chat_id ? undefined : conversation.external_user_id,
          chatId: conversation.external_chat_id ?? undefined,
          text,
          markdown: input.markdown,
        });
    const payload: SendMessageResult = {
      conversation_key: input.conversationKey,
      chunks: result.chunks,
      sent: true,
      ...(hasMedia ? { media_id: input.mediaId! } : {}),
    };
    if (input.idempotencyKey) {
      deps.store.completeIdempotency(idempotencyScope, input.idempotencyKey, payload);
    }
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "MESSAGE_SEND",
      resource: input.conversationKey,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: hasMedia
        ? { chunks: result.chunks, media_type: input.mediaType }
        : { chunks: result.chunks, markdown: Boolean(input.markdown) },
    });
    return payload;
  } catch (err) {
    const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));

    // 带幂等键且属于可重试错误：入队后台重试，避免调用方反复手工重发
    let outboundJobId: string | undefined;
    if (input.idempotencyKey) {
      if (RETRYABLE_OUTBOUND_CODES.includes(error.code)) {
        const job = deps.store.createOutboundJob({
          requestId: auth.requestId,
          caller: auth.callerId,
          conversationKey: input.conversationKey,
          toUser: conversation.external_chat_id ? null : conversation.external_user_id,
          chatId: conversation.external_chat_id ?? null,
          text,
          markdown: Boolean(input.markdown),
          mediaId: input.mediaId ?? null,
          mediaType: input.mediaType ?? null,
          idempotencyScope,
          idempotencyKey: input.idempotencyKey,
        });
        outboundJobId = job.id;
        deps.store.failIdempotency(idempotencyScope, input.idempotencyKey, {
          error: { code: error.code, message: error.message },
          outbound_job_id: job.id,
        });
      } else {
        // 参数/资源类错误：请求未发出，释放幂等键允许修正后重试
        deps.store.releaseIdempotency(idempotencyScope, input.idempotencyKey);
      }
    }

    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "MESSAGE_SEND",
      resource: input.conversationKey,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: error.code,
      latencyMs: Date.now() - started,
      detail: outboundJobId ? { retry_queued: true, outbound_job_id: outboundJobId } : undefined,
    });
    if (outboundJobId) {
      throw new ServiceError(error.code, error.message, {
        queued_retry: true,
        outbound_job_id: outboundJobId,
      });
    }
    throw error;
  }
}

function asRecord(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new ServiceError("INVALID_REQUEST", "参数必须是对象");
  }
  return value as Record<string, unknown>;
}

// ---------------------------------------------------------------- media
const MEDIA_MAX_BYTES: Record<WeComMediaType, number> = {
  image: 10 * 1024 * 1024,
  voice: 2 * 1024 * 1024,
  video: 10 * 1024 * 1024,
  file: 20 * 1024 * 1024,
};

export type UploadMediaInput = {
  mediaType: string;
  fileName: string;
  contentBase64: string;
};

export type UploadMediaResult = {
  media_id: string;
  media_type: WeComMediaType;
  size: number;
};

function normalizeMediaType(value: unknown): WeComMediaType {
  const type = String(value ?? "").trim().toLowerCase();
  if (type !== "image" && type !== "voice" && type !== "video" && type !== "file") {
    throw new ServiceError("INVALID_REQUEST", "media_type 必须是 image/voice/video/file");
  }
  return type;
}

function safeFileName(value: string, mediaType: WeComMediaType): string {
  const base = value.split(/[\\/]/).pop()?.trim().slice(0, 128);
  return base || `upload.${mediaType}`;
}

/**
 * 上传媒体到企微。
 * 调用方传 base64，服务端负责大小限制、官方上传与审计；返回的 media_id 可直接用于发送。
 */
export async function uploadMedia(
  deps: ToolDeps,
  auth: AuthContext,
  input: UploadMediaInput,
): Promise<UploadMediaResult> {
  requireScope(auth, "media.write");
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }
  const mediaType = normalizeMediaType(input.mediaType);
  const fileName = safeFileName(input.fileName, mediaType);
  const encoded = input.contentBase64.trim();
  if (!encoded) {
    throw new ServiceError("INVALID_REQUEST", "content_base64 不能为空");
  }
  if (!/^[A-Za-z0-9+/=\s]+$/.test(encoded)) {
    throw new ServiceError("INVALID_REQUEST", "content_base64 不是合法 Base64");
  }
  const buffer = Buffer.from(encoded, "base64");
  if (buffer.length === 0) {
    throw new ServiceError("INVALID_REQUEST", "媒体内容为空");
  }
  const maxBytes = MEDIA_MAX_BYTES[mediaType];
  if (buffer.length > maxBytes) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `${mediaType} 超过 ${maxBytes} 字节上限（当前 ${buffer.length} 字节）；请改用 file 类型或压缩后重试`,
    );
  }

  const started = Date.now();
  try {
    const uploaded = await deps.client.uploadMedia({ mediaType, filename: fileName, buffer });
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "MEDIA_UPLOAD",
      resource: `media:${mediaType}`,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: { media_type: mediaType, size: buffer.length },
    });
    return {
      media_id: uploaded.mediaId,
      media_type: mediaType,
      size: buffer.length,
    };
  } catch (err) {
    const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "MEDIA_UPLOAD",
      resource: `media:${mediaType}`,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: error.code,
      latencyMs: Date.now() - started,
      detail: { media_type: mediaType, size: buffer.length },
    });
    throw error;
  }
}

export type SendCardInput = {
  conversationKey: string;
  templateCard: Record<string, unknown>;
  idempotencyKey?: string;
};

export type SendCardResult = {
  conversation_key: string;
  sent: true;
};

/** 发送通用模板卡片；卡片结构由调用方按官方文档传入 */
export async function sendCardMessage(
  deps: ToolDeps,
  auth: AuthContext,
  input: SendCardInput,
): Promise<SendCardResult> {
  requireScope(auth, "message.send");
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }
  if (!input.conversationKey) {
    throw new ServiceError("INVALID_REQUEST", "conversation_key 不能为空");
  }
  const card = asRecord(input.templateCard);
  if (typeof card.card_type !== "string" || !card.card_type.trim()) {
    throw new ServiceError("INVALID_REQUEST", "template_card.card_type 不能为空");
  }
  if (JSON.stringify(card).length > 16 * 1024) {
    throw new ServiceError("INVALID_REQUEST", "template_card 过大");
  }
  const conversation = deps.store.getConversation(input.conversationKey);
  if (!conversation) {
    throw new ServiceError("FORBIDDEN_RESOURCE", "会话不存在或不在可访问范围内");
  }

  const started = Date.now();
  const scope = `message.card:${auth.callerId}`;
  if (input.idempotencyKey) {
    const state = deps.store.beginIdempotency(scope, input.idempotencyKey);
    if (state.state === "done") {
      return state.response as SendCardResult;
    }
    if (state.state === "in_progress") {
      throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键的请求正在处理中");
    }
    if (state.state === "failed") {
      throw new ServiceError("WECOM_API_ERROR", "上一次卡片发送失败，请使用新的幂等键重试");
    }
  }

  try {
    await deps.client.sendTemplateCard({
      toUser: conversation.external_chat_id ? undefined : conversation.external_user_id,
      chatId: conversation.external_chat_id ?? undefined,
      templateCard: card,
    });
    const result: SendCardResult = { conversation_key: input.conversationKey, sent: true };
    if (input.idempotencyKey) {
      deps.store.completeIdempotency(scope, input.idempotencyKey, result);
    }
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "MESSAGE_CARD_SEND",
      resource: input.conversationKey,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: { card_type: card.card_type },
    });
    return result;
  } catch (err) {
    const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
    if (input.idempotencyKey) {
      deps.store.releaseIdempotency(scope, input.idempotencyKey);
    }
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "MESSAGE_CARD_SEND",
      resource: input.conversationKey,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: error.code,
      latencyMs: Date.now() - started,
      detail: { card_type: card.card_type },
    });
    throw error;
  }
}

// ------------------------------------------------------------- smartsheet
// 智能表格的 REST 与 MCP 门面都只做参数转换，业务规则全部集中在这里。

const QUERY_LIMIT_DEFAULT = 50;
const QUERY_LIMIT_MAX = 200;
const FIELD_TITLES_MAX = 100;
const VALUES_MAX_BYTES = 64 * 1024;

export type QuerySmartSheetInput = {
  docId: unknown;
  docUrl?: unknown;
  sheetTitle: unknown;
  fieldTitles?: unknown;
  filter?: unknown;
  sort?: unknown;
  limit?: unknown;
  cursor?: unknown;
};

export type QuerySmartSheetOutput = {
  doc_id: string;
  sheet_title: string;
  plane: "app" | "robot";
  doc_url?: string;
  records: SmartSheetRecord[];
  next_cursor: string | null;
  count: number;
};

export type DescribeSmartSheetInput = {
  docId: unknown;
  docUrl?: unknown;
  sheetTitle?: unknown;
};

export type DescribeSmartSheetOutput = {
  doc_id: string;
  plane: "app" | "robot";
  doc_url?: string;
  /** 不传 sheet_title 时返回子表列表 */
  sheets?: SmartSheetSheet[];
  /** 传入 sheet_title 时返回字段列表 */
  sheet_title?: string;
  fields?: SmartSheetField[];
  count: number;
};

export type UpsertSmartSheetInput = {
  docId: unknown;
  docUrl?: unknown;
  sheetTitle: unknown;
  recordId?: unknown;
  values?: unknown;
  idempotencyKey?: unknown;
};

export type UpsertSmartSheetOutput = {
  record_id: string;
  created: boolean;
  verified: boolean;
  plane: "app" | "robot";
  doc_url?: string;
};

type SmartSheetDeps = Pick<ToolDeps, "config" | "store" | "smartSheet" | "robotSmartSheet">;
type BatchCreateDeps = Pick<
  ToolDeps,
  "config" | "store" | "smartSheet" | "robotSmartSheet" | "client"
>;

type SmartSheetTarget = {
  docId: string;
  docUrl?: string;
  plane: "app" | "robot";
  client: SmartSheetClient;
};

type IdempotentUpsertSuccess = { fingerprint: string; result: UpsertSmartSheetOutput };
type IdempotentUpsertFailure = {
  fingerprint: string;
  error: { code: ErrorCode; message: string };
};

/** 这些错误发生在「写入尚未发出」阶段，释放幂等键让调用方原样重试 */
const RETRYABLE_FAILURE_CODES: ErrorCode[] = [
  "INVALID_REQUEST",
  "SMARTSHEET_UNAVAILABLE",
  "WECOM_DISABLED",
];

function smartSheetOf(deps: SmartSheetDeps): SmartSheetClient {
  return deps.smartSheet ?? createUnavailableSmartSheetClient();
}

/**
 * 智能表格目标解析：
 * - 传 URL：必须解析成 smartsheet，默认走 robot-plane（app-plane 的 wedoc 不接受 URL）；
 * - 传裸 docid：本地索引记录为 robot-plane 才走 robot，否则保持 app-plane 兼容行为。
 */
async function resolveSmartSheetTarget(
  deps: SmartSheetDeps,
  input: { docId?: unknown; docUrl?: unknown },
): Promise<SmartSheetTarget> {
  const rawDocId = String(input.docId ?? "").trim();
  const rawDocUrl = String(input.docUrl ?? "").trim();
  if (!rawDocId && !rawDocUrl) {
    throw new ServiceError("INVALID_REQUEST", "doc_id 或 doc_url 必填");
  }

  if (rawDocUrl) {
    const items = await resolveResources({ store: deps.store }, { docUrl: rawDocUrl });
    const candidate = items[0];
    if (!candidate || candidate.type !== "smartsheet") {
      throw new ServiceError("INVALID_REQUEST", "该链接不是智能表格；普通文档请用 app-doc/bot-doc 的 read");
    }
    if (candidate.plane !== "robot") {
      throw new ServiceError(
        "INVALID_REQUEST",
        "该智能表格属于自建应用平面，URL 不能直接用于 app-plane；请使用新建文档返回的 docid",
        { next_action: "用 docid 调用 /v1/smartsheet/*，或改用 bot-doc/bot-smartsheet 的 create 新建 robot-plane 智能表格" },
      );
    }
    const client = deps.robotSmartSheet;
    if (!client) {
      throw new ServiceError("SMARTSHEET_UNAVAILABLE", "robot-plane 智能表格未配置 WECOM_DOC_ROBOT_APIKEY");
    }
    return {
      docId: candidate.external_id,
      docUrl: rawDocUrl,
      plane: "robot",
      client,
    };
  }

  const local = deps.store
    .findResourceRefs({ externalId: rawDocId, limit: 10 })
    .find((row) => row.resource_type === "smartsheet");
  if (local?.plane === "robot") {
    const client = deps.robotSmartSheet;
    if (!client) {
      throw new ServiceError("SMARTSHEET_UNAVAILABLE", "robot-plane 智能表格未配置 WECOM_DOC_ROBOT_APIKEY");
    }
    return {
      docId: rawDocId,
      ...(local.url ? { docUrl: local.url } : {}),
      plane: "robot",
      client,
    };
  }

  return { docId: rawDocId, plane: "app", client: smartSheetOf(deps) };
}

/** 同键不同参必须拒绝，避免静默返回上一次写入结果 */
function upsertFingerprint(input: {
  docId: string;
  sheetTitle: string;
  recordId?: string;
  values: Record<string, unknown>;
}): string {
  return crypto
    .createHash("sha256")
    .update(JSON.stringify([input.docId, input.sheetTitle, input.recordId ?? null, input.values]))
    .digest("hex");
}

function storedFingerprint(value: unknown): string | undefined {
  if (!value || typeof value !== "object") return undefined;
  const fingerprint = (value as { fingerprint?: unknown }).fingerprint;
  return typeof fingerprint === "string" ? fingerprint : undefined;
}

function assertDocTarget(docId: string, sheetTitle: string): void {
  if (!docId) {
    throw new ServiceError("INVALID_REQUEST", "doc_id 不能为空");
  }
  if (docId.length > 256) {
    throw new ServiceError("INVALID_REQUEST", "doc_id 过长");
  }
  if (!sheetTitle) {
    throw new ServiceError("INVALID_REQUEST", "sheet_title 不能为空");
  }
  if (sheetTitle.length > 128) {
    throw new ServiceError("INVALID_REQUEST", "sheet_title 过长");
  }
}

function normalizeFieldTitles(value: unknown): string[] | undefined {
  if (value === undefined || value === null) return undefined;
  if (!Array.isArray(value)) {
    throw new ServiceError("INVALID_REQUEST", "field_titles 必须是字符串数组");
  }
  const titles = value.map((item) => String(item).trim()).filter(Boolean);
  if (titles.length === 0) {
    throw new ServiceError("INVALID_REQUEST", "field_titles 不能为空数组");
  }
  if (titles.length > FIELD_TITLES_MAX) {
    throw new ServiceError("INVALID_REQUEST", `field_titles 最多 ${FIELD_TITLES_MAX} 项`);
  }
  return titles;
}

function normalizeLimit(value: unknown): number {
  if (value === undefined || value === null) return QUERY_LIMIT_DEFAULT;
  const limit = Number(value);
  if (!Number.isInteger(limit) || limit < 1 || limit > QUERY_LIMIT_MAX) {
    throw new ServiceError("INVALID_REQUEST", `limit 必须是 1-${QUERY_LIMIT_MAX} 的整数`);
  }
  return limit;
}

function normalizeFilter(value: unknown): Record<string, unknown> | undefined {
  if (value === undefined || value === null) return undefined;
  const filter = asRecord(value);
  if (Object.keys(filter).length === 0) {
    throw new ServiceError("INVALID_REQUEST", "filter 不能为空对象");
  }
  return filter;
}

function normalizeSort(value: unknown): unknown {
  if (value === undefined || value === null) return undefined;
  if (typeof value !== "object") {
    throw new ServiceError("INVALID_REQUEST", "sort 必须是对象或数组");
  }
  if (Array.isArray(value) && value.length === 0) {
    throw new ServiceError("INVALID_REQUEST", "sort 不能为空数组");
  }
  return value;
}

function normalizeCursor(value: unknown): string | undefined {
  if (value === undefined || value === null) return undefined;
  const cursor = String(value).trim();
  if (!cursor) return undefined;
  if (cursor.length > 512) {
    throw new ServiceError("INVALID_REQUEST", "cursor 过长");
  }
  return cursor;
}

function normalizeRecordId(value: unknown): string | undefined {
  if (value === undefined || value === null) return undefined;
  const recordId = String(value).trim();
  if (!recordId) return undefined;
  if (recordId.length > 128) {
    throw new ServiceError("INVALID_REQUEST", "record_id 过长");
  }
  return recordId;
}

function normalizeValues(value: unknown): Record<string, unknown> {
  const values = asRecord(value);
  if (Object.keys(values).length === 0) {
    throw new ServiceError("INVALID_REQUEST", "values 不能为空对象");
  }
  if (Buffer.byteLength(JSON.stringify(values)) > VALUES_MAX_BYTES) {
    throw new ServiceError("INVALID_REQUEST", "values 超过 64KB，请改用批量接口或拆分写入");
  }
  return values;
}

function applyFieldBlacklist(
  records: SmartSheetRecord[],
  blacklist: string[] | undefined,
): SmartSheetRecord[] {
  if (!blacklist || blacklist.length === 0) return records;
  const blocked = new Set(blacklist);
  return records.map((record) => {
    const values = { ...record.values };
    for (const key of Object.keys(values)) {
      if (blocked.has(key)) delete values[key];
    }
    return { ...record, values };
  });
}

export async function querySmartSheet(
  deps: SmartSheetDeps,
  auth: AuthContext,
  input: QuerySmartSheetInput,
): Promise<QuerySmartSheetOutput> {
  const started = Date.now();
  const target = await resolveSmartSheetTarget(deps, {
    docId: input.docId,
    docUrl: input.docUrl,
  });
  const docId = target.docId;
  const sheetTitle = String(input.sheetTitle ?? "").trim();
  const resource = `smartsheet:${maskIdentifier(docId || "unknown")}`;

  requireScopeWithAudit(deps.store, auth, "smartsheet.read", "SMARTSHEET_QUERY", resource);
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }
  assertDocTarget(docId, sheetTitle);
  requireResourceAcl(deps.store, auth, "smartsheet.read", docId, "SMARTSHEET_QUERY", resource);

  const query = {
    docId,
    ...(target.docUrl ? { docUrl: target.docUrl } : {}),
    sheetTitle,
    fieldTitles: normalizeFieldTitles(input.fieldTitles),
    filter: normalizeFilter(input.filter),
    sort: normalizeSort(input.sort),
    limit: normalizeLimit(input.limit),
    cursor: normalizeCursor(input.cursor),
  };

  try {
    const result = await target.client.queryRecords(query);
    const records = applyFieldBlacklist(result.records, deps.config.smartsheetFieldBlacklist);
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "SMARTSHEET_QUERY",
      resource,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: {
        docid_masked: maskIdentifier(docId),
        plane: target.plane,
        sheet_title: sheetTitle.slice(0, 64),
        count: records.length,
        limit: query.limit,
        ...(deps.config.smartsheetFieldBlacklist?.length
          ? { redacted_fields: deps.config.smartsheetFieldBlacklist.length }
          : {}),
      },
    });
    return {
      doc_id: docId,
      sheet_title: sheetTitle,
      plane: target.plane,
      ...(target.docUrl ? { doc_url: target.docUrl } : {}),
      records,
      next_cursor: result.nextCursor ?? null,
      count: records.length,
    };
  } catch (err) {
    const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "SMARTSHEET_QUERY",
      resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: error.code,
      latencyMs: Date.now() - started,
    });
    throw error;
  }
}

/**
 * 智能表格结构发现（L0 只读）。
 *
 * - 只传 doc_id：返回数据子表列表（过滤仪表盘）；
 * - 传 doc_id + sheet_title：返回该子表的字段名与类型。
 *
 * 用于在查询/写入前获得真实的 sheet_title 与字段名，避免让用户手抄 ID。
 */
export async function describeSmartSheet(
  deps: SmartSheetDeps,
  auth: AuthContext,
  input: DescribeSmartSheetInput,
): Promise<DescribeSmartSheetOutput> {
  const started = Date.now();
  const target = await resolveSmartSheetTarget(deps, {
    docId: input.docId,
    docUrl: input.docUrl,
  });
  const docId = target.docId;
  const sheetTitle = String(input.sheetTitle ?? "").trim();
  const resource = `smartsheet:${maskIdentifier(docId || "unknown")}`;

  requireScopeWithAudit(deps.store, auth, "smartsheet.read", "SMARTSHEET_DESCRIBE", resource);
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }
  if (!docId) {
    throw new ServiceError("INVALID_REQUEST", "doc_id 不能为空");
  }
  if (docId.length > 256) {
    throw new ServiceError("INVALID_REQUEST", "doc_id 过长");
  }
  if (sheetTitle.length > 128) {
    throw new ServiceError("INVALID_REQUEST", "sheet_title 过长");
  }
  requireResourceAcl(deps.store, auth, "smartsheet.read", docId, "SMARTSHEET_DESCRIBE", resource);

  try {
    if (!sheetTitle) {
      const sheets = await target.client.listSheets(docId, target.docUrl);
      deps.store.recordAudit({
        requestId: auth.requestId,
        caller: auth.callerId,
        action: "SMARTSHEET_DESCRIBE",
        resource,
        decision: "ALLOW",
        result: "SUCCESS",
        latencyMs: Date.now() - started,
        detail: {
          docid_masked: maskIdentifier(docId),
          plane: target.plane,
          mode: "sheets",
          count: sheets.length,
        },
      });
      return {
        doc_id: docId,
        plane: target.plane,
        ...(target.docUrl ? { doc_url: target.docUrl } : {}),
        sheets,
        count: sheets.length,
      };
    }

    const fields = await target.client.listFields(docId, sheetTitle, target.docUrl);
    const blacklist = deps.config.smartsheetFieldBlacklist;
    const visible =
      blacklist && blacklist.length > 0
        ? fields.filter((field) => !blacklist.includes(field.field_title))
        : fields;
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "SMARTSHEET_DESCRIBE",
      resource,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: {
        docid_masked: maskIdentifier(docId),
        plane: target.plane,
        mode: "fields",
        sheet_title: sheetTitle.slice(0, 64),
        count: visible.length,
        ...(blacklist?.length ? { redacted_fields: fields.length - visible.length } : {}),
      },
    });
    return {
      doc_id: docId,
      plane: target.plane,
      ...(target.docUrl ? { doc_url: target.docUrl } : {}),
      sheet_title: sheetTitle,
      fields: visible,
      count: visible.length,
    };
  } catch (err) {
    const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "SMARTSHEET_DESCRIBE",
      resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: error.code,
      latencyMs: Date.now() - started,
    });
    throw error;
  }
}

export async function upsertSmartSheet(
  deps: SmartSheetDeps,
  auth: AuthContext,
  input: UpsertSmartSheetInput,
): Promise<UpsertSmartSheetOutput> {
  const started = Date.now();
  const target = await resolveSmartSheetTarget(deps, {
    docId: input.docId,
    docUrl: input.docUrl,
  });
  const docId = target.docId;
  const sheetTitle = String(input.sheetTitle ?? "").trim();
  const resource = `smartsheet:${maskIdentifier(docId || "unknown")}`;

  requireScopeWithAudit(deps.store, auth, "smartsheet.write", "SMARTSHEET_UPSERT", resource);
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }
  assertDocTarget(docId, sheetTitle);
  requireResourceAcl(deps.store, auth, "smartsheet.write", docId, "SMARTSHEET_UPSERT", resource);

  const recordId = normalizeRecordId(input.recordId);
  const values = normalizeValues(input.values);
  const idempotencyKey = String(input.idempotencyKey ?? "").trim();
  if (!idempotencyKey) {
    throw new ServiceError("INVALID_REQUEST", "写入必须携带 idempotency_key");
  }
  if (idempotencyKey.length > 128) {
    throw new ServiceError("INVALID_REQUEST", "idempotency_key 过长");
  }

  const idempotencyScope = `smartsheet.upsert:${auth.callerId}`;
  const fingerprint = upsertFingerprint({ docId, sheetTitle, recordId, values });
  const state = deps.store.beginIdempotency(idempotencyScope, idempotencyKey);
  if (state.state === "done" || state.state === "failed") {
    if (storedFingerprint(state.response) !== fingerprint) {
      deps.store.recordAudit({
        requestId: auth.requestId,
        caller: auth.callerId,
        action: "SMARTSHEET_UPSERT",
        resource,
        decision: "DENY",
        result: "REJECTED",
        errorCode: "IDEMPOTENCY_CONFLICT",
        latencyMs: Date.now() - started,
        detail: { reason: "idempotency_key_reused_with_different_payload" },
      });
      throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键已用于不同的请求内容");
    }
    if (state.state === "failed") {
      const failure = (state.response as IdempotentUpsertFailure).error;
      deps.store.recordAudit({
        requestId: auth.requestId,
        caller: auth.callerId,
        action: "SMARTSHEET_UPSERT",
        resource,
        decision: "ALLOW",
        result: "FAILURE",
        errorCode: failure.code,
        latencyMs: Date.now() - started,
        detail: { idempotent_replay: true, docid_masked: maskIdentifier(docId) },
      });
      throw new ServiceError(failure.code, failure.message);
    }
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "SMARTSHEET_UPSERT",
      resource,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: { idempotent_replay: true, docid_masked: maskIdentifier(docId) },
    });
    return (state.response as IdempotentUpsertSuccess).result;
  }
  if (state.state === "in_progress") {
    throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键的请求正在处理中");
  }

  try {
    const client = target.client;
    const result = await client.upsertRecord({
      docId,
      ...(target.docUrl ? { docUrl: target.docUrl } : {}),
      sheetTitle,
      recordId,
      values,
    });

    // 写入后读取校验：失败不影响写入结论，但要如实记录，
    // 避免调用方误以为「接口返回成功」等于「数据可见」。
    let verified = false;
    let verifyError: string | undefined;
    try {
      const record = await client.getRecord({
        docId,
        ...(target.docUrl ? { docUrl: target.docUrl } : {}),
        sheetTitle,
        recordId: result.recordId,
      });
      verified = Boolean(record && record.record_id === result.recordId);
    } catch (err) {
      verifyError = err instanceof ServiceError ? err.code : "INTERNAL_ERROR";
    }

    const payload: UpsertSmartSheetOutput = {
      record_id: result.recordId,
      created: result.created,
      verified,
      plane: target.plane,
      ...(target.docUrl ? { doc_url: target.docUrl } : {}),
    };
    deps.store.completeIdempotency(idempotencyScope, idempotencyKey, {
      fingerprint,
      result: payload,
    } satisfies IdempotentUpsertSuccess);
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "SMARTSHEET_UPSERT",
      resource,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: {
        docid_masked: maskIdentifier(docId),
        plane: target.plane,
        sheet_title: sheetTitle.slice(0, 64),
        created: result.created,
        verified,
        ...(verifyError ? { verify_error: verifyError } : {}),
      },
    });
    return payload;
  } catch (err) {
    const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
    if (RETRYABLE_FAILURE_CODES.includes(error.code)) {
      // 确认写入未发出，释放幂等键允许原样重试
      deps.store.releaseIdempotency(idempotencyScope, idempotencyKey);
    } else {
      // 写入可能已经发出：缓存失败结果，同键重试不再触发第二次写入
      deps.store.failIdempotency(idempotencyScope, idempotencyKey, {
        fingerprint,
        error: { code: error.code, message: error.message },
      } satisfies IdempotentUpsertFailure);
    }
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "SMARTSHEET_UPSERT",
      resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: error.code,
      latencyMs: Date.now() - started,
    });
    throw error;
  }
}

/** 单次结构化写操作的最大条目数，避免一次请求压垮上游 */
export const SMARTSHEET_OPERATION_MAX_ITEMS = 200;

export type InvokeSmartSheetOperationInput = {
  operation: unknown;
  docId?: unknown;
  docUrl?: unknown;
  /** 官方工具参数；文档标识已由工具层剥离 */
  args?: Record<string, unknown>;
};

function isEmptyArgument(value: unknown): boolean {
  if (value === undefined || value === null) return true;
  if (typeof value === "string") return value.trim().length === 0;
  if (Array.isArray(value)) return value.length === 0;
  return false;
}

/**
 * 结构化智能表格操作内核（REST/MCP 共用）。
 *
 * 与 query/upsert 一样先解析 robot-plane 目标并做 scope + ACL 校验；
 * 参数结构交给官方工具，服务端只校验必填项与单次条数上限，并记录审计。
 */
export async function invokeSmartSheetOperation(
  deps: SmartSheetDeps,
  auth: AuthContext,
  input: InvokeSmartSheetOperationInput,
): Promise<Record<string, unknown>> {
  const operation = String(input.operation ?? "").trim() as SmartSheetOperation;
  const spec = SMARTSHEET_OPERATION_SPECS.find((item) => item.operation === operation);
  if (!spec) {
    throw new ServiceError("INVALID_REQUEST", `不支持的智能表格操作：${operation || "(空)"}`);
  }

  const started = Date.now();
  const action = `SMARTSHEET_${operation.toUpperCase()}`;
  const scope = smartSheetScopeOf(operation);
  const target = spec.doc
    ? await resolveSmartSheetTarget(deps, { docId: input.docId, docUrl: input.docUrl })
    : undefined;
  const docId = target?.docId ?? "";
  const resource = docId ? `smartsheet:${maskIdentifier(docId)}` : "smartsheet:file_level";

  requireScopeWithAudit(deps.store, auth, scope, action, resource);
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }
  if (target) {
    requireResourceAcl(deps.store, auth, scope, docId, action, resource);
  }

  const args = { ...(input.args ?? {}) };
  for (const key of spec.required) {
    if (isEmptyArgument(args[key])) {
      throw new ServiceError("INVALID_REQUEST", `${operation} 缺少必填参数：${key}`);
    }
  }
  if (spec.arrayKey) {
    const items = args[spec.arrayKey];
    if (!Array.isArray(items) || items.length > SMARTSHEET_OPERATION_MAX_ITEMS) {
      throw new ServiceError(
        "INVALID_REQUEST",
        `${spec.arrayKey} 必须是 1-${SMARTSHEET_OPERATION_MAX_ITEMS} 项的数组`,
      );
    }
  }
  // SQL 查询可以任意投影字段，无法套用字段黑名单；启用黑名单时要求改用结构化查询
  if (operation === "records_query_submit" && deps.config.smartsheetFieldBlacklist?.length) {
    throw new ServiceError(
      "INVALID_REQUEST",
      "已启用智能表格字段黑名单，SQL 查询无法保证字段脱敏；请改用 app-smartsheet/bot-smartsheet 的 query_records",
    );
  }

  const client = target?.client ?? deps.robotSmartSheet;
  if (!client) {
    throw new ServiceError("SMARTSHEET_UNAVAILABLE", "robot-plane 智能表格未配置 WECOM_DOC_ROBOT_APIKEY");
  }

  try {
    const result = await client.invoke(operation, {
      ...(docId ? { docId } : {}),
      ...(target?.docUrl ? { docUrl: target.docUrl } : {}),
      args,
    });
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action,
      resource,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: {
        operation,
        ...(docId ? { docid_masked: maskIdentifier(docId) } : {}),
        plane: target?.plane ?? "robot",
        ...(typeof args.sheet_title === "string"
          ? { sheet_title: args.sheet_title.slice(0, 64) }
          : {}),
      },
    });
    return {
      operation,
      ...(docId ? { doc_id: docId } : {}),
      ...(target?.docUrl ? { doc_url: target.docUrl } : {}),
      plane: target?.plane ?? "robot",
      result,
    };
  } catch (err) {
    const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action,
      resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: error.code,
      latencyMs: Date.now() - started,
      detail: { operation },
    });
    throw error;
  }
}

// ------------------------------------------------------------------ doc
// 只读 L0：正文在服务端脱敏后返回，审计只记脱敏标识与统计。

const DOC_CONTENT_MAX_BYTES = 256 * 1024;

export type ReadDocInput = {
  docId: unknown;
  /** 可选：企微文档链接，与 docId 二选一 */
  docUrl?: unknown;
};

export type ReadDocOutput = {
  doc_id: string;
  title: string;
  content: string;
  truncated: boolean;
  redactions: RedactionCount;
  resource_key: string;
  plane: "robot";
  page_id?: string;
  pages?: { page_id: string; title?: string; content?: string }[];
  url?: string;
};

type DocDeps = Pick<ToolDeps, "config" | "store" | "doc">;

function docClientOf(deps: DocDeps): DocClient {
  return deps.doc ?? createUnavailableDocClient();
}

export async function readDoc(
  deps: DocDeps,
  auth: AuthContext,
  input: ReadDocInput,
): Promise<ReadDocOutput> {
  const started = Date.now();
  const resolved = await resolveDocCandidate(deps, {
    docId: input.docId,
    docUrl: input.docUrl,
  });
  const docId = resolved.external_id;
  const resource = `doc:${maskIdentifier(docId || "unknown")}`;

  requireScopeWithAudit(deps.store, auth, "doc.read", "DOC_READ", resource);
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }
  // 智能表格链接里的 s3_… 不是文档通道可用的 docid，明确引导到智能表格接口
  if (resolved.type === "smartsheet") {
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "DOC_READ",
      resource,
      decision: "DENY",
      result: "REJECTED",
      errorCode: "INVALID_REQUEST",
      detail: { reason: "smartsheet_link" },
    });
    throw new ServiceError(
      "INVALID_REQUEST",
      "智能表格链接不能走文档读取；请用 /v1/smartsheet/describe 查询结构，并使用新建文档接口返回的 docid 读写",
    );
  }
  if (resolved.plane !== "robot") {
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "DOC_READ",
      resource,
      decision: "DENY",
      result: "REJECTED",
      errorCode: "INVALID_REQUEST",
      detail: { reason: "app_plane_doc" },
    });
    throw new ServiceError(
      "INVALID_REQUEST",
      "该文档属于自建应用平面，正文读取需要 robot-plane；请先用 robot-doc 创建/授权该文档",
      { next_action: "用 bot-doc 的 create_with_content 创建文档，或让文档所有者把机器人创建者加入文档" },
    );
  }
  requireResourceAcl(deps.store, auth, "doc.read", docId, "DOC_READ", resource);

  try {
    const result = await docClientOf(deps).readDoc({ docId });
    const title = result.title ?? "";
    // 先按字节截断再脱敏，避免超大正文放大正则与审计开销
    const limited = truncateByBytes(result.content ?? "", DOC_CONTENT_MAX_BYTES);
    const masked = maskSensitiveText(limited.text);
    const redacted = redactTerms(masked.text, deps.config.docRedactTerms ?? []);
    const redactions = { ...masked.redactions, terms: redacted.matches };
    const persisted = deps.store.upsertResourceRef({
      plane: "robot",
      resourceType: resolved.type,
      externalId: docId,
      pageId: result.pageId ?? resolved.page_id ?? null,
      url: result.url ?? resolved.url ?? null,
      title: title || resolved.title || null,
      source: "read",
    });

    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "DOC_READ",
      resource,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: {
        docid_masked: maskIdentifier(docId),
        source: resolved.source === "link" ? "link" : "doc_id",
        ...(resolved.type ? { link_type: resolved.type } : {}),
        plane: resolved.plane,
        title: title.slice(0, 128),
        bytes: Buffer.byteLength(redacted.text, "utf8"),
        truncated: limited.truncated,
        redactions,
      },
    });
    return {
      doc_id: result.docId || docId,
      title,
      content: redacted.text,
      truncated: limited.truncated,
      redactions,
      resource_key: persisted.resource_key,
      plane: "robot",
      ...(result.pageId ? { page_id: result.pageId } : {}),
      ...(result.pages
        ? {
            pages: result.pages.map((page) => ({
              page_id: page.pageId,
              ...(page.title ? { title: page.title } : {}),
              ...(page.content ? { content: page.content } : {}),
            })),
          }
        : {}),
      ...(result.url ? { url: result.url } : {}),
    };
  } catch (err) {
    const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "DOC_READ",
      resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: error.code,
      latencyMs: Date.now() - started,
    });
    throw error;
  }
}

// ----------------------------------------------------------- resource resolve

type ResolveToolDeps = Pick<ToolDeps, "config" | "store" | "doc">;

function resolveDepsOf(deps: ResolveToolDeps): ResolveDeps {
  return {
    store: deps.store,
    doc: deps.doc,
    ...(deps.config.corpId ? { corpId: deps.config.corpId } : {}),
  };
}

async function resolveDocCandidate(
  deps: ResolveToolDeps,
  input: { docId?: unknown; docUrl?: unknown },
): Promise<ResolvedResource> {
  const items = await resolveResources(resolveDepsOf(deps), {
    docId: input.docId,
    docUrl: input.docUrl,
  });
  const candidate = items[0];
  if (!candidate) {
    throw new ServiceError("INVALID_REQUEST", "无法解析文档引用");
  }
  return candidate;
}

/** 判断资源是否在调用方 ACL 内；未配置 ACL 时视为允许，与既有行为一致 */
function isResourceAllowed(
  store: Store,
  auth: AuthContext,
  capability: string,
  resource: string,
): boolean {
  if (!store.hasResourceAcls(auth.callerId, capability)) return true;
  return store.isResourceAllowed(auth.callerId, capability, resource);
}

const RESOURCE_SCOPE: Record<ResourceType, string> = {
  doc: "doc.read",
  sheet: "doc.read",
  smartpage: "doc.read",
  smartsheet: "smartsheet.read",
  calendar: "schedule.read",
  schedule: "schedule.read",
  meeting: "meeting.read",
  chat: "message.send",
  user: "directory.read",
  kf: "kf.manage",
};

const RESOURCE_ACL_CAPABILITY: Partial<Record<ResourceType, string>> = {
  doc: "doc.read",
  sheet: "doc.read",
  smartpage: "doc.read",
  smartsheet: "smartsheet.read",
};

export type ResolveResourceInput = {
  docId?: unknown;
  docUrl?: unknown;
  keyword?: unknown;
  title?: unknown;
  aliasType?: unknown;
  aliasName?: unknown;
  type?: unknown;
  plane?: unknown;
  limit?: unknown;
};

export async function resolveResourceTool(
  deps: ResolveToolDeps,
  auth: AuthContext,
  input: ResolveResourceInput,
) {
  const started = Date.now();
  const items = await resolveResources(
    {
      ...resolveDepsOf(deps),
      // 共享模式（默认）下不按 caller 过滤，保证拆分部署的两个智能体能互相解析；
      // 隔离模式下只解析当前调用方创建的资源。
      ...(deps.config.resourceLedgerShared === false ? { callerId: auth.callerId } : {}),
    },
    {
      docId: input.docId,
      docUrl: input.docUrl,
      keyword: input.keyword,
      title: input.title,
      aliasType: input.aliasType,
      aliasName: input.aliasName,
      type: input.type,
      plane: input.plane,
      limit: input.limit,
    },
  );

  const visible = items.filter((item) => {
    if (!auth.scopes.includes(RESOURCE_SCOPE[item.type])) return false;
    const aclCapability = RESOURCE_ACL_CAPABILITY[item.type];
    if (!aclCapability) return true;
    return isResourceAllowed(deps.store, auth, aclCapability, item.external_id);
  });

  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "RESOURCE_RESOLVE",
    resource: null,
    decision: "ALLOW",
    result: "SUCCESS",
    latencyMs: Date.now() - started,
    detail: {
      candidates: items.length,
      visible: visible.length,
      types: [...new Set(visible.map((item) => item.type))],
    },
  });

  const emptyKeyword = String(input.aliasName ?? input.keyword ?? "").trim();
  const aliasLookup =
    Boolean(input.aliasName ?? input.aliasType) ||
    ["chat", "user", "kf"].includes(String(input.type ?? ""));
  const aliasHint =
    visible.length === 0 && emptyKeyword
      ? aliasLookup
        ? {
            hint:
              `未找到「${emptyKeyword}」。` +
              "若是群名，请在该群 @智能机器人 发送「本群叫：<群名>」完成登记；" +
              "或调用 wecom-resource 的 alias_set 动作手工登记 chat_id ↔ 群名。",
            next_action: "在群内登记群名，或手工写别名",
            suggested_tool: "wecom-resource",
          }
        : {
            hint:
              `未找到「${emptyKeyword}」。台账只记录本服务创建成功的资源；` +
              "日历/日程/会议在企微客户端手动创建的、或服务上线前已存在的无法按名解析，" +
              "请用户提供链接/ID，或改在企微客户端操作。",
            next_action: "请用户提供链接或 ID，或改在企微客户端操作",
            suggested_tool: "wecom-resource",
          }
      : {};

  return {
    items: visible.map((item) => ({
      resource_key: item.resource_key,
      plane: item.plane,
      type: item.type,
      external_id: item.external_id,
      doc_id: item.external_id,
      ...(item.parent_id ? { parent_id: item.parent_id } : {}),
      ...(item.page_id ? { page_id: item.page_id } : {}),
      ...(item.url ? { url: item.url } : {}),
      ...(item.title ? { title: item.title } : {}),
      source: item.source,
    })),
    count: visible.length,
    ...aliasHint,
  };
}

// --------------------------------------------------------------- doc create

export type CreateDocInput = {
  docType: unknown;
  name: unknown;
  content?: unknown;
  contentType?: unknown;
  sheetTitle?: unknown;
  fields?: unknown;
};

const DOC_TYPES = ["doc", "sheet", "smartsheet", "smartpage"] as const;

function normalizeDocType(value: unknown): (typeof DOC_TYPES)[number] {
  const text = String(value ?? "").trim();
  if (!DOC_TYPES.includes(text as (typeof DOC_TYPES)[number])) {
    throw new ServiceError("INVALID_REQUEST", "doc_type 必须是 doc / sheet / smartsheet / smartpage");
  }
  return text as (typeof DOC_TYPES)[number];
}

export async function createDoc(
  deps: DocDeps,
  auth: AuthContext,
  input: CreateDocInput,
) {
  const started = Date.now();
  const docType = normalizeDocType(input.docType);
  const name = String(input.name ?? "").trim();
  if (!name) throw new ServiceError("INVALID_REQUEST", "name 不能为空");
  const resource = `doc:new:${docType}`;
  requireScopeWithAudit(deps.store, auth, "doc.write", "DOC_CREATE", resource);
  if (!deps.config.enabled) throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  const client = docClientOf(deps);
  if (!client.createDoc) {
    throw new ServiceError("DOC_UNAVAILABLE", "文档创建需要 robot-doc 客户端");
  }
  const content = typeof input.content === "string" ? input.content : undefined;
  const contentType =
    input.contentType === "markdown" || input.contentType === "text"
      ? input.contentType
      : undefined;
  const result = await client.createDoc({
    docType,
    name,
    ...(content !== undefined ? { content } : {}),
    ...(contentType ? { contentType } : {}),
    ...(typeof input.sheetTitle === "string" && input.sheetTitle.trim()
      ? { sheetTitle: input.sheetTitle.trim() }
      : {}),
    ...(Array.isArray(input.fields) ? { fields: input.fields } : {}),
  });

  const persisted = deps.store.upsertResourceRef({
    plane: "robot",
    resourceType: docType,
    externalId: result.docId,
    pageId: result.pageId ?? null,
    url: result.url ?? null,
    title: result.title || name,
    owner: auth.callerId,
    source: "create",
  });
  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "DOC_CREATE",
    resource: `doc:${maskIdentifier(result.docId)}`,
    decision: "ALLOW",
    result: "SUCCESS",
    latencyMs: Date.now() - started,
    detail: {
      doc_type: docType,
      title: result.title.slice(0, 128),
      has_content: Boolean(content?.trim()),
      bytes: content ? Buffer.byteLength(content, "utf8") : 0,
    },
  });
  return {
    doc_id: result.docId,
    title: result.title,
    plane: "robot",
    resource_key: persisted.resource_key,
    ...(result.url ? { url: result.url } : {}),
    ...(result.pageId ? { page_id: result.pageId } : {}),
    ...(result.pages
      ? {
          pages: result.pages.map((page) => ({
            page_id: page.pageId,
            ...(page.title ? { title: page.title } : {}),
          })),
        }
      : {}),
  };
}

// ---------------------------------------------------------------- doc edit

export type EditDocInput = {
  docId?: unknown;
  docUrl?: unknown;
  target: unknown;
  operation: unknown;
  content?: unknown;
  contentType?: unknown;
  pageId?: unknown;
  sheetId?: unknown;
  gridData?: unknown;
  row?: unknown;
  version?: unknown;
};

const EDIT_TARGETS = ["doc", "smartpage", "sheet"] as const;
const EDIT_OPERATIONS = ["append", "overwrite", "range_update", "row_append"] as const;

export async function editDoc(
  deps: DocDeps,
  auth: AuthContext,
  input: EditDocInput,
) {
  const started = Date.now();
  const resolved = await resolveDocCandidate(deps, {
    docId: input.docId,
    docUrl: input.docUrl,
  });
  const resource = `doc:${maskIdentifier(resolved.external_id)}`;
  requireScopeWithAudit(deps.store, auth, "doc.write", "DOC_EDIT", resource);
  if (!deps.config.enabled) throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  if (resolved.plane !== "robot") {
    throw new ServiceError(
      "INVALID_REQUEST",
      "该文档属于自建应用平面，编辑需要 robot-plane；请用 bot-doc 的 create_with_content 重新创建",
      { next_action: "bot-doc" },
    );
  }
  requireResourceAcl(deps.store, auth, "doc.write", resolved.external_id, "DOC_EDIT", resource);

  const target = String(input.target ?? "").trim();
  if (!EDIT_TARGETS.includes(target as (typeof EDIT_TARGETS)[number])) {
    throw new ServiceError("INVALID_REQUEST", "target 必须是 doc / smartpage / sheet");
  }
  const operation = String(input.operation ?? "").trim();
  if (!EDIT_OPERATIONS.includes(operation as (typeof EDIT_OPERATIONS)[number])) {
    throw new ServiceError("INVALID_REQUEST", "operation 必须是 append / overwrite / range_update / row_append");
  }
  const expectedTarget =
    resolved.type === "smartpage" ? "smartpage" : resolved.type === "sheet" ? "sheet" : "doc";
  if (target !== expectedTarget) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `文档类型 ${resolved.type} 对应的 target 是 ${expectedTarget}，请修正 target`,
    );
  }
  const explicitPageId =
    typeof input.pageId === "string" && input.pageId.trim() ? input.pageId.trim() : undefined;
  if (target === "smartpage" && !explicitPageId && !resolved.page_id) {
    throw new ServiceError(
      "INVALID_REQUEST",
      "编辑智能文档必须提供 page_id；先调用 bot-smartpage 的 read_pages 获取 pages[].page_id",
      { next_action: "bot-smartpage" },
    );
  }
  const explicitSheetId =
    typeof input.sheetId === "string" && input.sheetId.trim() ? input.sheetId.trim() : undefined;
  if (target === "sheet" && !explicitSheetId) {
    throw new ServiceError("INVALID_REQUEST", "编辑在线表格必须提供 sheet_id", {
      next_action: "先查询表格工作表 ID",
    });
  }

  const client = docClientOf(deps);
  if (!client.editDoc) {
    throw new ServiceError("DOC_UNAVAILABLE", "文档编辑需要 robot-doc 客户端");
  }
  const content = typeof input.content === "string" ? input.content : undefined;
  const contentType =
    input.contentType === "markdown" || input.contentType === "text"
      ? input.contentType
      : undefined;
  const result = await client.editDoc({
    docId: resolved.external_id,
    target: target as (typeof EDIT_TARGETS)[number],
    operation: operation as (typeof EDIT_OPERATIONS)[number],
    ...(content !== undefined ? { content } : {}),
    ...(contentType ? { contentType } : {}),
    ...(typeof input.pageId === "string" && input.pageId.trim()
      ? { pageId: input.pageId.trim() }
      : resolved.page_id
        ? { pageId: resolved.page_id }
        : {}),
    ...(typeof input.sheetId === "string" && input.sheetId.trim()
      ? { sheetId: input.sheetId.trim() }
      : {}),
    ...(input.gridData && typeof input.gridData === "object"
      ? { gridData: input.gridData as Record<string, unknown> }
      : {}),
    ...(input.row && typeof input.row === "object"
      ? { row: input.row as Record<string, unknown> }
      : {}),
    ...(typeof input.version === "number" ? { version: input.version } : {}),
  });

  const persisted = deps.store.upsertResourceRef({
    plane: "robot",
    resourceType: resolved.type,
    externalId: resolved.external_id,
    pageId: result.pageId ?? resolved.page_id ?? null,
    url: resolved.url ?? null,
    title: resolved.title ?? null,
    source: "edit",
  });
  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "DOC_EDIT",
    resource,
    decision: "ALLOW",
    result: "SUCCESS",
    latencyMs: Date.now() - started,
    detail: {
      target,
      operation,
      page_id: result.pageId ? maskIdentifier(result.pageId) : null,
      bytes: content ? Buffer.byteLength(content, "utf8") : 0,
    },
  });
  return {
    doc_id: result.docId,
    updated: result.updated,
    operation: result.operation,
    plane: "robot",
    resource_key: persisted.resource_key,
    ...(result.pageId ? { page_id: result.pageId } : {}),
  };
}

// --------------------------------------------------------------- doc share

export type ShareDocInput = {
  docId?: unknown;
  docUrl?: unknown;
  members?: unknown;
};

function normalizeMembers(value: unknown): { userid: string; permission?: string; userType?: string }[] {
  if (!Array.isArray(value) || value.length === 0) {
    throw new ServiceError("INVALID_REQUEST", "members 必须是非空数组");
  }
  const members = value.map((item) => {
    const record = (item ?? {}) as Record<string, unknown>;
    const userid = String(record.userid ?? "").trim();
    if (!userid) throw new ServiceError("INVALID_REQUEST", "members[].userid 不能为空");
    const permission = String(record.permission ?? "").trim() || undefined;
    const userType = String(record.user_type ?? record.userType ?? "").trim() || undefined;
    return {
      userid,
      ...(permission ? { permission } : {}),
      ...(userType ? { userType } : {}),
    };
  });
  if (members.length > 100) {
    throw new ServiceError("INVALID_REQUEST", "members 最多 100 人");
  }
  return members;
}

export async function shareDoc(
  deps: DocDeps,
  auth: AuthContext,
  input: ShareDocInput,
) {
  const started = Date.now();
  const resolved = await resolveDocCandidate(deps, {
    docId: input.docId,
    docUrl: input.docUrl,
  });
  const resource = `doc:${maskIdentifier(resolved.external_id)}`;
  requireScopeWithAudit(deps.store, auth, "doc.write", "DOC_SHARE", resource);
  if (resolved.plane !== "robot") {
    throw new ServiceError(
      "INVALID_REQUEST",
      "该文档属于自建应用平面，添加协作者需要 robot-plane",
      { next_action: "bot-smartpage" },
    );
  }
  requireResourceAcl(deps.store, auth, "doc.write", resolved.external_id, "DOC_SHARE", resource);
  const members = normalizeMembers(input.members);
  const client = docClientOf(deps);
  if (!client.shareDoc) {
    throw new ServiceError("DOC_UNAVAILABLE", "文档协作者需要 robot-doc 客户端");
  }
  const result = await client.shareDoc({ docId: resolved.external_id, members });
  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "DOC_SHARE",
    resource,
    decision: "ALLOW",
    result: "SUCCESS",
    latencyMs: Date.now() - started,
    detail: { added: result.added },
  });
  return { doc_id: result.docId, added: result.added, resource_key: resolved.resource_key };
}

// ------------------------------------------------ smartpage advanced edit

/**
 * 解析到 robot-plane 智能文档并完成 scope / ACL 校验。
 * 非 smartpage 类型直接拒绝，避免把 block / pages 操作打到普通文档上。
 */
async function requireSmartpageTarget(
  deps: DocDeps,
  auth: AuthContext,
  input: { docId?: unknown; docUrl?: unknown },
  scope: "doc.read" | "doc.write",
  action: string,
): Promise<ResolvedResource & { resource: string }> {
  const resolved = await resolveDocCandidate(deps, input);
  const resource = `doc:${maskIdentifier(resolved.external_id)}`;
  requireScopeWithAudit(deps.store, auth, scope, action, resource);
  if (!deps.config.enabled) throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  if (resolved.type !== "smartpage") {
    throw new ServiceError("INVALID_REQUEST", "该操作仅支持智能文档（smartpage）");
  }
  if (resolved.plane !== "robot") {
    throw new ServiceError(
      "INVALID_REQUEST",
      "该文档属于自建应用平面，智能文档编辑需要 robot-plane",
      { next_action: "bot-smartpage" },
    );
  }
  requireResourceAcl(deps.store, auth, scope, resolved.external_id, action, resource);
  return { ...resolved, resource };
}

const PAGE_STRUCTURE_OPERATIONS = [
  "create_page",
  "delete_page",
  "rename_page",
  "move_page",
  "update_page_layout",
] as const;

export type SmartpagePagesInput = {
  docId?: unknown;
  docUrl?: unknown;
  operation: unknown;
  pageName?: unknown;
  parentPageId?: unknown;
  index?: unknown;
  pageId?: unknown;
  newName?: unknown;
  newParentPageId?: unknown;
  layout?: unknown;
};

function optionalTrimmed(value: unknown): string | undefined {
  const text = typeof value === "string" ? value.trim() : "";
  return text || undefined;
}

export async function updateSmartpagePages(
  deps: DocDeps,
  auth: AuthContext,
  input: SmartpagePagesInput,
) {
  const started = Date.now();
  const target = await requireSmartpageTarget(deps, auth, input, "doc.write", "DOC_EDIT");
  const client = docClientOf(deps);
  if (!client.updatePages) {
    throw new ServiceError("DOC_UNAVAILABLE", "智能文档页面结构需要 robot-doc 客户端");
  }
  const operation = String(input.operation ?? "").trim();
  if (!PAGE_STRUCTURE_OPERATIONS.includes(operation as (typeof PAGE_STRUCTURE_OPERATIONS)[number])) {
    throw new ServiceError(
      "INVALID_REQUEST",
      "operation 必须是 create_page / delete_page / rename_page / move_page / update_page_layout",
    );
  }
  const pageId = optionalTrimmed(input.pageId);
  const parentPageId = optionalTrimmed(input.parentPageId);
  const newParentPageId = optionalTrimmed(input.newParentPageId);
  const pageName = optionalTrimmed(input.pageName);
  const newName = optionalTrimmed(input.newName);
  const layout = optionalTrimmed(input.layout);
  const index = typeof input.index === "number" ? input.index : undefined;

  const structure: Parameters<NonNullable<DocClient["updatePages"]>>[0] = {
    docId: target.external_id,
    ...(operation === "create_page"
      ? {
          createPage: {
            pageName: pageName ?? "",
            ...(parentPageId ? { parentPageId } : {}),
            ...(index !== undefined ? { index } : {}),
          },
        }
      : {}),
    ...(operation === "delete_page" ? { deletePage: { pageId: pageId ?? "" } } : {}),
    ...(operation === "rename_page"
      ? { renamePage: { pageId: pageId ?? "", newName: newName ?? "" } }
      : {}),
    ...(operation === "move_page"
      ? {
          movePage: {
            pageId: pageId ?? "",
            ...(newParentPageId ? { newParentPageId } : {}),
            ...(index !== undefined ? { index } : {}),
          },
        }
      : {}),
    ...(operation === "update_page_layout"
      ? {
          updatePageLayout: {
            pageId: pageId ?? "",
            layout: (layout ?? "") as "default" | "full_width" | "paper",
          },
        }
      : {}),
  };
  const result = await client.updatePages(structure);

  const persisted = deps.store.upsertResourceRef({
    plane: "robot",
    resourceType: "smartpage",
    externalId: target.external_id,
    pageId: result.pageId ?? target.page_id ?? null,
    url: result.pageUrl ?? target.url ?? null,
    title: target.title ?? null,
    source: "edit",
  });
  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "DOC_EDIT",
    resource: target.resource,
    decision: "ALLOW",
    result: "SUCCESS",
    latencyMs: Date.now() - started,
    detail: {
      target: "smartpage",
      operation: `pages:${operation}`,
      page_id: result.pageId ? maskIdentifier(result.pageId) : null,
    },
  });
  return {
    doc_id: target.external_id,
    operation,
    plane: "robot",
    resource_key: persisted.resource_key,
    ...(result.pageId ? { page_id: result.pageId } : {}),
    ...(result.pageUrl ? { page_url: result.pageUrl } : {}),
    ...(result.pageTitle ? { page_title: result.pageTitle } : {}),
  };
}

const BLOCK_METHODS = ["insertBefore", "insertAfter", "prepend", "append", "replace", "delete"] as const;

export type SmartpageBlocksInput = {
  docId?: unknown;
  docUrl?: unknown;
  pageId?: unknown;
  method: unknown;
  mdx?: unknown;
  blockId?: unknown;
  blockIds?: unknown;
};

export async function updateSmartpageBlocks(
  deps: DocDeps,
  auth: AuthContext,
  input: SmartpageBlocksInput,
) {
  const started = Date.now();
  const target = await requireSmartpageTarget(deps, auth, input, "doc.write", "DOC_EDIT");
  const client = docClientOf(deps);
  if (!client.updateBlocks) {
    throw new ServiceError("DOC_UNAVAILABLE", "智能文档 block 编辑需要 robot-doc 客户端");
  }
  const method = String(input.method ?? "").trim();
  if (!BLOCK_METHODS.includes(method as (typeof BLOCK_METHODS)[number])) {
    throw new ServiceError("INVALID_REQUEST", `method 必须是 ${BLOCK_METHODS.join(" / ")}`);
  }
  const pageId = optionalTrimmed(input.pageId) ?? target.page_id ?? undefined;
  if (!pageId) {
    throw new ServiceError(
      "INVALID_REQUEST",
      "编辑智能文档 block 必须提供 page_id；先调用 bot-smartpage 的 read_pages 获取 pages[].page_id",
      { next_action: "bot-smartpage" },
    );
  }
  const blockIds = Array.isArray(input.blockIds)
    ? input.blockIds.map((item) => String(item).trim()).filter(Boolean)
    : [];
  const result = await client.updateBlocks({
    docId: target.external_id,
    pageId,
    method: method as (typeof BLOCK_METHODS)[number],
    ...(typeof input.mdx === "string" ? { mdx: input.mdx } : {}),
    ...(optionalTrimmed(input.blockId) ? { blockId: optionalTrimmed(input.blockId)! } : {}),
    ...(blockIds.length > 0 ? { blockIds } : {}),
  });

  const persisted = deps.store.upsertResourceRef({
    plane: "robot",
    resourceType: "smartpage",
    externalId: target.external_id,
    pageId: result.pageId,
    url: target.url ?? null,
    title: target.title ?? null,
    source: "edit",
  });
  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "DOC_EDIT",
    resource: target.resource,
    decision: "ALLOW",
    result: "SUCCESS",
    latencyMs: Date.now() - started,
    detail: {
      target: "smartpage",
      operation: `blocks:${method}`,
      page_id: maskIdentifier(result.pageId),
      blocks: result.deletedBlockIds?.length ?? result.insertedBlockIds?.length ?? 0,
    },
  });
  return {
    doc_id: target.external_id,
    page_id: result.pageId,
    status: result.status,
    plane: "robot",
    resource_key: persisted.resource_key,
    ...(result.blockId ? { block_id: result.blockId } : {}),
    ...(result.newBlockId ? { new_block_id: result.newBlockId } : {}),
    ...(result.insertedBlockIds ? { inserted_block_ids: result.insertedBlockIds } : {}),
    ...(result.deletedBlockIds ? { deleted_block_ids: result.deletedBlockIds } : {}),
  };
}

export type SmartpageImportInput = {
  name: unknown;
  content?: unknown;
  filePath?: unknown;
  contentType?: unknown;
};

export async function importSmartpageDoc(
  deps: DocDeps,
  auth: AuthContext,
  input: SmartpageImportInput,
) {
  const started = Date.now();
  const name = String(input.name ?? "").trim();
  if (!name) throw new ServiceError("INVALID_REQUEST", "name 不能为空");
  const resource = "doc:new:smartpage";
  requireScopeWithAudit(deps.store, auth, "doc.write", "DOC_CREATE", resource);
  if (!deps.config.enabled) throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  const client = docClientOf(deps);
  if (!client.importDoc) {
    throw new ServiceError("DOC_UNAVAILABLE", "智能文档导入需要 robot-doc 客户端");
  }
  const content = typeof input.content === "string" ? input.content : undefined;
  const filePath = optionalTrimmed(input.filePath);
  if (!filePath && !content?.trim()) {
    throw new ServiceError("INVALID_REQUEST", "content 与 file_path 至少提供一个");
  }
  const result = await client.importDoc({
    name,
    ...(content !== undefined ? { content } : {}),
    ...(filePath ? { filePath } : {}),
  });

  const persisted = deps.store.upsertResourceRef({
    plane: "robot",
    resourceType: "smartpage",
    externalId: result.docId,
    pageId: null,
    url: result.url ?? null,
    title: result.title || name,
    owner: auth.callerId,
    source: "create",
  });
  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "DOC_CREATE",
    resource: `doc:${maskIdentifier(result.docId)}`,
    decision: "ALLOW",
    result: "SUCCESS",
    latencyMs: Date.now() - started,
    detail: {
      doc_type: "smartpage",
      source: "import",
      title: result.title.slice(0, 128),
      bytes: content ? Buffer.byteLength(content, "utf8") : 0,
    },
  });
  return {
    doc_id: result.docId,
    title: result.title,
    plane: "robot",
    resource_key: persisted.resource_key,
    ...(result.url ? { url: result.url } : {}),
  };
}

export type SmartpageUploadInput = {
  docId?: unknown;
  docUrl?: unknown;
  kind: unknown;
  filePath?: unknown;
  mediaId?: unknown;
};

export async function uploadSmartpageFile(
  deps: DocDeps,
  auth: AuthContext,
  input: SmartpageUploadInput,
) {
  const started = Date.now();
  const target = await requireSmartpageTarget(deps, auth, input, "doc.write", "DOC_UPLOAD");
  const client = docClientOf(deps);
  if (!client.uploadDocFile) {
    throw new ServiceError("DOC_UNAVAILABLE", "文档附件上传需要 robot-doc 客户端");
  }
  const kind = String(input.kind ?? "").trim();
  if (kind !== "file" && kind !== "image") {
    throw new ServiceError("INVALID_REQUEST", "kind 必须是 file / image");
  }
  const filePath = optionalTrimmed(input.filePath);
  const mediaId = optionalTrimmed(input.mediaId);
  if (!filePath && !mediaId) {
    throw new ServiceError("INVALID_REQUEST", "file_path 与 media_id 至少提供一个");
  }
  const result = await client.uploadDocFile({
    docId: target.external_id,
    kind,
    ...(filePath ? { filePath } : {}),
    ...(mediaId ? { mediaId } : {}),
  });

  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "DOC_UPLOAD",
    resource: target.resource,
    decision: "ALLOW",
    result: "SUCCESS",
    latencyMs: Date.now() - started,
    detail: { kind, source: filePath ? "file_path" : "media_id" },
  });
  return {
    doc_id: result.docId,
    url: result.url,
    plane: "robot",
    resource_key: target.resource_key,
  };
}

export type SmartpageDatabasesInput = {
  docId?: unknown;
  docUrl?: unknown;
  tableName?: unknown;
};

export async function getSmartpageDatabases(
  deps: DocDeps,
  auth: AuthContext,
  input: SmartpageDatabasesInput,
) {
  const started = Date.now();
  const target = await requireSmartpageTarget(deps, auth, input, "doc.read", "DOC_DATABASES");
  const client = docClientOf(deps);
  if (!client.getDocDatabases) {
    throw new ServiceError("DOC_UNAVAILABLE", "智能文档数据表读取需要 robot-doc 客户端");
  }
  const tableName = optionalTrimmed(input.tableName);
  const result = await client.getDocDatabases({
    docId: target.external_id,
    ...(tableName ? { tableName } : {}),
  });

  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "DOC_DATABASES",
    resource: target.resource,
    decision: "ALLOW",
    result: "SUCCESS",
    latencyMs: Date.now() - started,
    detail: { tables: result.tables.length },
  });
  return {
    doc_id: result.docId,
    plane: "robot",
    resource_key: target.resource_key,
    ...(result.databaseId ? { database_id: result.databaseId } : {}),
    tables: result.tables.map((table) => ({
      id: table.id,
      ...(table.name ? { name: table.name } : {}),
    })),
  };
}

// --------------------------------------------------- flow: doc create + share

export type DocCreateShareInput = {
  docType: unknown;
  name: unknown;
  content?: unknown;
  contentType?: unknown;
  sheetTitle?: unknown;
  fields?: unknown;
  members?: unknown;
  notifyUsers?: unknown;
  notifyChatIds?: unknown;
  notifyText?: unknown;
  channel?: unknown;
};

function normalizeStringArray(value: unknown, field: string, max = 50): string[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value)) {
    throw new ServiceError("INVALID_REQUEST", `${field} 必须是字符串数组`);
  }
  const items = value.map((item) => String(item).trim()).filter(Boolean);
  if (items.length > max) {
    throw new ServiceError("INVALID_REQUEST", `${field} 最多 ${max} 项`);
  }
  return items;
}

/**
 * 复合流程：创建文档 → 加协作者 → 把链接发给指定成员/群。
 * 文档创建成功是主结果；分享失败会带 doc_id 返回，通知失败只记录在 failures 中。
 */
export async function createDocAndShare(
  deps: ToolDeps,
  auth: AuthContext,
  input: DocCreateShareInput,
) {
  const started = Date.now();
  const created = await createDoc(deps, auth, {
    docType: input.docType,
    name: input.name,
    content: input.content,
    contentType: input.contentType,
    sheetTitle: input.sheetTitle,
    fields: input.fields,
  });

  let shared = 0;
  const members = input.members;
  if (Array.isArray(members) && members.length > 0) {
    try {
      const result = await shareDoc(deps, auth, {
        docId: created.doc_id,
        members,
      });
      shared = result.added;
    } catch (err) {
      const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
      throw new ServiceError(error.code, error.message, {
        ...(error.details && typeof error.details === "object"
          ? (error.details as Record<string, unknown>)
          : {}),
        doc_id: created.doc_id,
        resource_key: created.resource_key,
        next_action: "bot-permission",
      });
    }
  }

  const users = normalizeStringArray(input.notifyUsers, "notify_users");
  const chats = normalizeStringArray(input.notifyChatIds, "notify_chat_ids");
  const text =
    String(input.notifyText ?? "").trim() ||
    `已创建文档《${created.title}》\n${created.url ?? created.doc_id}`;
  const channel = input.channel === "wecom_bot" ? "wecom_bot" : "app";
  const failures: { target: string; error_code: string; message: string }[] = [];
  let notified = 0;

  for (const userId of users) {
    try {
      await sendToTarget(deps, auth, { userId, text, channel });
      notified += 1;
    } catch (err) {
      const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
      failures.push({
        target: `user:${maskIdentifier(userId)}`,
        error_code: error.code,
        message: error.message.slice(0, 200),
      });
    }
  }
  for (const chatId of chats) {
    try {
      await sendToTarget(deps, auth, { chatId, text, channel });
      notified += 1;
    } catch (err) {
      const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
      failures.push({
        target: `chat:${maskIdentifier(chatId)}`,
        error_code: error.code,
        message: error.message.slice(0, 200),
      });
    }
  }

  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "FLOW_DOC_CREATE_SHARE",
    resource: `doc:${maskIdentifier(created.doc_id)}`,
    decision: "ALLOW",
    result: "SUCCESS",
    latencyMs: Date.now() - started,
    detail: {
      doc_type: String(input.docType ?? ""),
      shared,
      notified,
      failed: failures.length,
    },
  });
  return {
    doc_id: created.doc_id,
    title: created.title,
    resource_key: created.resource_key,
    ...(created.url ? { url: created.url } : {}),
    ...(created.page_id ? { page_id: created.page_id } : {}),
    shared,
    notified,
    failures,
  };
}

// --------------------------------------------------------------- doc search
export type SearchDocInput = {
  keywords?: unknown;
  limit?: unknown;
  cursor?: unknown;
  docTypes?: unknown;
  searchScope?: unknown;
  creators?: unknown;
  visitors?: unknown;
  createdAfter?: unknown;
  createdBefore?: unknown;
  openedAfter?: unknown;
  openedBefore?: unknown;
  sortBy?: unknown;
};

const DOC_SEARCH_TIME_PATTERN = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/;

function docSearchUserids(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return [...new Set(value.map((item) => String(item).trim()).filter(Boolean))];
}

function docSearchTime(value: unknown, field: string): string | undefined {
  if (value === undefined || value === null || value === "") return undefined;
  const text = String(value).trim();
  if (!DOC_SEARCH_TIME_PATTERN.test(text)) {
    throw new ServiceError("INVALID_REQUEST", `${field} 必须是 YYYY-MM-DD HH:mm:ss 格式`);
  }
  return text;
}

export async function searchDocs(
  deps: DocDeps,
  auth: AuthContext,
  input: SearchDocInput,
) {
  const started = Date.now();
  requireScopeWithAudit(deps.store, auth, "doc.read", "DOC_SEARCH", "doc:search");
  const keywords = Array.isArray(input.keywords)
    ? input.keywords.map((item) => String(item).trim()).filter(Boolean)
    : [];
  if (keywords.length === 0) {
    throw new ServiceError("INVALID_REQUEST", "keywords 必须是非空字符串数组");
  }
  const limit = Math.min(Math.max(Number(input.limit ?? 10) || 10, 1), 50);
  const cursor = typeof input.cursor === "string" && input.cursor.trim() ? input.cursor.trim() : undefined;
  const creators = docSearchUserids(input.creators);
  const visitors = docSearchUserids(input.visitors);
  const createdAfter = docSearchTime(input.createdAfter, "created_after");
  const createdBefore = docSearchTime(input.createdBefore, "created_before");
  const openedAfter = docSearchTime(input.openedAfter, "opened_after");
  const openedBefore = docSearchTime(input.openedBefore, "opened_before");
  const sortBy =
    input.sortBy === "best_match" || input.sortBy === "create_time" || input.sortBy === "modify_time"
      ? input.sortBy
      : undefined;
  if (input.sortBy !== undefined && sortBy === undefined) {
    throw new ServiceError(
      "INVALID_REQUEST",
      "sort_by 必须是 best_match / create_time / modify_time",
    );
  }

  // 本地索引只有标题与 URL，不含创建者、时间与排序信息；带这些条件或翻页时只用 robot 结果，避免混入不符合条件的记录
  const useLocalIndex = !(
    cursor ||
    creators.length > 0 ||
    visitors.length > 0 ||
    createdAfter ||
    createdBefore ||
    openedAfter ||
    openedBefore ||
    sortBy
  );
  const localRows = useLocalIndex ? deps.store.findResourceRefs({ keyword: keywords[0]!, limit }) : [];
  const items = new Map<string, Record<string, unknown>>();
  for (const row of localRows) {
    if (!["doc", "sheet", "smartpage", "smartsheet"].includes(row.resource_type)) continue;
    if (!isResourceAllowed(deps.store, auth, "doc.read", row.external_id)) continue;
    items.set(row.resource_key, {
      doc_id: row.external_id,
      type: row.resource_type,
      title: row.title ?? "",
      resource_key: row.resource_key,
      plane: row.plane,
      ...(row.url ? { url: row.url } : {}),
    });
  }

  const client = docClientOf(deps);
  let searchAvailable = false;
  let nextCursor: string | undefined;
  if (client.searchDocs) {
    searchAvailable = true;
    const result = await client.searchDocs({
      keywords,
      limit,
      ...(cursor ? { cursor } : {}),
      ...(Array.isArray(input.docTypes)
        ? { docTypes: input.docTypes.map((item) => String(item)) }
        : {}),
      ...(input.searchScope === "title" ||
      input.searchScope === "title_content" ||
      input.searchScope === "content"
        ? { searchScope: input.searchScope }
        : {}),
      ...(creators.length > 0 ? { creators } : {}),
      ...(visitors.length > 0 ? { visitors } : {}),
      ...(createdAfter ? { createdAfter } : {}),
      ...(createdBefore ? { createdBefore } : {}),
      ...(openedAfter ? { openedAfter } : {}),
      ...(openedBefore ? { openedBefore } : {}),
      ...(sortBy ? { sortBy } : {}),
    });
    nextCursor = result.nextCursor;
    for (const item of result.items) {
      const key = `robot:${item.type}:${item.docId}`;
      if (items.has(key)) continue;
      items.set(key, {
        doc_id: item.docId,
        type: item.type,
        title: item.title,
        resource_key: key,
        plane: "robot",
        ...(item.url ? { url: item.url } : {}),
        ...(item.excerpt ? { excerpt: item.excerpt } : {}),
      });
    }
  }

  const visible = [...items.values()].slice(0, limit);
  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "DOC_SEARCH",
    resource: "doc:search",
    decision: "ALLOW",
    result: "SUCCESS",
    latencyMs: Date.now() - started,
    detail: { keywords: keywords.length, results: visible.length, search_available: searchAvailable },
  });
  return {
    items: visible,
    count: visible.length,
    search_available: searchAvailable,
    ...(nextCursor ? { next_cursor: nextCursor } : {}),
  };
}

// ------------------------------------------------- smartsheet batch upsert
// L2 高风险操作：先落 pending_action，人工确认后才逐条执行。

/** 待确认操作的默认有效期 */
export const PENDING_ACTION_TTL_MS = 15 * 60 * 1000;
export const BATCH_ITEMS_MAX = 100;

function pendingActionTtlMs(config: ServiceConfig): number {
  return (config.pendingActionTtlSeconds ?? 900) * 1000;
}

export type BatchUpsertItem = {
  record_id?: string;
  values: Record<string, unknown>;
};

export type BatchUpsertInput = {
  docId: unknown;
  docUrl?: unknown;
  sheetTitle: unknown;
  items: unknown;
  idempotencyKey?: unknown;
};

export type BatchUpsertRecordResult = {
  record_id: string;
  created: boolean;
};

export type ConfirmResult = {
  action_id: string;
  status: "SUCCEEDED";
  applied: number;
  results: unknown[];
  delivered?: PushDeliveredSummary;
};

export type PushDeliveredSummary = {
  users: number;
  departments: number;
  tags: number;
  chats: number;
};

type StoredBatchResult = {
  applied: number;
  results: BatchUpsertRecordResult[];
  failed_index?: number;
  /** 失败后已补偿删除的新增记录数（更新记录无法还原旧值） */
  rolled_back?: number;
  rollback_failed?: number;
};

type StoredBatchPayload = {
  doc_id: string;
  doc_url?: string;
  plane?: "app" | "robot";
  sheet_title: string;
  items: BatchUpsertItem[];
};

function normalizeBatchItems(value: unknown): BatchUpsertItem[] {
  if (!Array.isArray(value)) {
    throw new ServiceError("INVALID_REQUEST", "items 必须是数组");
  }
  if (value.length === 0) {
    throw new ServiceError("INVALID_REQUEST", "items 不能为空");
  }
  if (value.length > BATCH_ITEMS_MAX) {
    throw new ServiceError("INVALID_REQUEST", `items 最多 ${BATCH_ITEMS_MAX} 条`);
  }
  return value.map((raw, index) => {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
      throw new ServiceError("INVALID_REQUEST", `items[${index}] 必须是对象`);
    }
    const item = raw as Record<string, unknown>;
    const recordId = normalizeRecordId(item.record_id);
    return {
      ...(recordId ? { record_id: recordId } : {}),
      values: normalizeValues(item.values),
    };
  });
}

/** 批量写入的幂等指纹：doc/sheet/全部条目，同键不同参必须拒绝 */
function batchFingerprint(input: { docId: string; sheetTitle: string; items: BatchUpsertItem[] }): string {
  return crypto
    .createHash("sha256")
    .update(
      JSON.stringify([
        input.docId,
        input.sheetTitle,
        input.items.map((item) => [item.record_id ?? null, item.values]),
      ]),
    )
    .digest("hex");
}

function storedActionId(value: unknown): string | undefined {
  if (!value || typeof value !== "object") return undefined;
  const actionId = (value as { action_id?: unknown }).action_id;
  return typeof actionId === "string" ? actionId : undefined;
}

function parseStoredBatchResult(value: string | null): StoredBatchResult {
  if (!value) return { applied: 0, results: [] };
  try {
    const parsed = JSON.parse(value) as Partial<StoredBatchResult>;
    return {
      applied: typeof parsed.applied === "number" ? parsed.applied : 0,
      results: Array.isArray(parsed.results) ? parsed.results : [],
      ...(typeof parsed.failed_index === "number" ? { failed_index: parsed.failed_index } : {}),
    };
  } catch {
    return { applied: 0, results: [] };
  }
}

function parseStoredBatchPayload(row: PendingActionRow): StoredBatchPayload {
  let parsed: Partial<StoredBatchPayload>;
  try {
    parsed = JSON.parse(row.payload) as Partial<StoredBatchPayload>;
  } catch {
    throw new ServiceError("INTERNAL_ERROR", "待确认操作的载荷已损坏");
  }
  if (!Array.isArray(parsed.items)) {
    throw new ServiceError("INTERNAL_ERROR", "待确认操作的载荷已损坏");
  }
  return {
    doc_id: String(parsed.doc_id ?? ""),
    ...(typeof parsed.doc_url === "string" && parsed.doc_url ? { doc_url: parsed.doc_url } : {}),
    ...(parsed.plane === "robot" || parsed.plane === "app" ? { plane: parsed.plane } : {}),
    sheet_title: String(parsed.sheet_title ?? ""),
    items: parsed.items as BatchUpsertItem[],
  };
}

function confirmationRequired(
  row: PendingActionRow,
  message = "该操作属于高风险操作，需要人工确认后才会执行",
): ServiceError {
  return new ServiceError("CONFIRMATION_REQUIRED", message, {
    action_id: row.id,
    status: row.status,
    expires_at: row.expires_at,
    confirm_endpoint: `/v1/actions/${row.id}/confirm`,
    cancel_endpoint: `/v1/actions/${row.id}/cancel`,
  });
}

function replayExistingAction(
  store: Store,
  auth: AuthContext,
  row: PendingActionRow,
  started: number,
  auditAction: string,
  detail: Record<string, unknown>,
): ConfirmResult {
  if (row.status === "SUCCEEDED") {
    const stored = parseStoredBatchResult(row.result);
    store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: auditAction,
      resource: row.resource,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: { ...detail, action_id: row.id, idempotent_replay: true, applied: stored.applied },
    });
    return successFromStored(row);
  }
  if (row.status === "PENDING") {
    store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: auditAction,
      resource: row.resource,
      decision: "PENDING",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: { ...detail, action_id: row.id, idempotent_replay: true, expires_at: row.expires_at },
    });
    throw confirmationRequired(row);
  }
  // EXPIRED / FAILED / EXECUTING 都不能再次创建，必须换新的幂等键
  store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: auditAction,
    resource: row.resource,
    decision: "ALLOW",
    result: "FAILURE",
    errorCode: "INVALID_REQUEST",
    latencyMs: Date.now() - started,
    detail: { action_id: row.id, idempotent_replay: true, status: row.status },
  });
  throw new ServiceError(
    "INVALID_REQUEST",
    `待确认操作当前状态为 ${row.status}，不能重复创建；如仍需执行请使用新的 idempotency_key`,
    { action_id: row.id, status: row.status, expires_at: row.expires_at, error_code: row.error_code },
  );
}

/**
 * 创建批量写入的待确认操作。永远不在这里写表：
 * - 首次创建：落 pending_action，抛 409 CONFIRMATION_REQUIRED
 * - 同键重复：返回同一 action_id（已成功则回放结果）
 */
export async function createBatchUpsertAction(
  deps: BatchCreateDeps,
  auth: AuthContext,
  input: BatchUpsertInput,
): Promise<ConfirmResult> {
  const started = Date.now();
  const target = await resolveSmartSheetTarget(deps, {
    docId: input.docId,
    docUrl: input.docUrl,
  });
  const docId = target.docId;
  const sheetTitle = String(input.sheetTitle ?? "").trim();
  const resource = `smartsheet:${maskIdentifier(docId || "unknown")}`;

  requireScopeWithAudit(deps.store, auth, "smartsheet.write", "SMARTSHEET_BATCH_UPSERT", resource);
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }
  assertDocTarget(docId, sheetTitle);
  requireResourceAcl(deps.store, auth, "smartsheet.write", docId, "SMARTSHEET_BATCH_UPSERT", resource);

  const items = normalizeBatchItems(input.items);
  const idempotencyKey = String(input.idempotencyKey ?? "").trim();
  if (!idempotencyKey) {
    throw new ServiceError("INVALID_REQUEST", "批量写入必须携带 idempotency_key");
  }
  if (idempotencyKey.length > 128) {
    throw new ServiceError("INVALID_REQUEST", "idempotency_key 过长");
  }

  const idempotencyScope = `smartsheet.batch_upsert:${auth.callerId}`;
  const fingerprint = batchFingerprint({ docId, sheetTitle, items });
  const state = deps.store.beginIdempotency(idempotencyScope, idempotencyKey);
  // 读取前先惰性过期，避免把超时操作当作待确认返回
  deps.store.expirePendingActions();

  if (state.state === "done") {
    if (storedFingerprint(state.response) !== fingerprint) {
      deps.store.recordAudit({
        requestId: auth.requestId,
        caller: auth.callerId,
        action: "SMARTSHEET_BATCH_UPSERT",
        resource,
        decision: "DENY",
        result: "REJECTED",
        errorCode: "IDEMPOTENCY_CONFLICT",
        latencyMs: Date.now() - started,
        detail: { reason: "idempotency_key_reused_with_different_payload" },
      });
      throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键已用于不同的请求内容");
    }
    const actionId = storedActionId(state.response);
    const existing = actionId ? deps.store.getPendingAction(actionId) : undefined;
    if (existing) {
      return replayExistingAction(deps.store, auth, existing, started, "SMARTSHEET_BATCH_UPSERT", {
        items: items.length,
      });
    }
    // 幂等记录存在但操作已随清理消失：释放后按新请求创建
    deps.store.releaseIdempotency(idempotencyScope, idempotencyKey);
  } else if (state.state === "in_progress") {
    throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键的请求正在处理中");
  }

  const expiresAt = isoAfter(pendingActionTtlMs(deps.config));
  let row: PendingActionRow;
  try {
    row = deps.store.createPendingAction({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "SMARTSHEET_BATCH_UPSERT",
      resource,
      payload: {
        doc_id: docId,
        ...(target.docUrl ? { doc_url: target.docUrl } : {}),
        plane: target.plane,
        sheet_title: sheetTitle,
        items,
      } satisfies StoredBatchPayload,
      expiresAt,
    });
    deps.store.completeIdempotency(idempotencyScope, idempotencyKey, { fingerprint, action_id: row.id });
  } catch (err) {
    deps.store.releaseIdempotency(idempotencyScope, idempotencyKey);
    throw err instanceof ServiceError ? err : new ServiceError("INTERNAL_ERROR", String(err));
  }

  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "SMARTSHEET_BATCH_UPSERT",
    resource,
    decision: "PENDING",
    result: "SUCCESS",
    latencyMs: Date.now() - started,
    detail: {
      action_id: row.id,
      items: items.length,
      expires_at: expiresAt,
      docid_masked: maskIdentifier(docId),
      plane: target.plane,
    },
  });
  await notifyPendingAction({ config: deps.config, store: deps.store, client: deps.client }, row);
  throw confirmationRequired(row, "批量写入属于高风险操作，需要人工确认后才会执行");
}

// --------------------------------------------------------- message push
// L2 主动推送：与批量写入共用 pending_action，确认后才会真正发送。

export const PUSH_TEXT_MAX_BYTES = 8 * 1024;
export const PUSH_RECIPIENTS_MAX = 100;
export const PUSH_CHATS_MAX = 20;
const PUSH_ID_MAX_LENGTH = 128;

export type MessagePushInput = {
  users?: unknown;
  departments?: unknown;
  tags?: unknown;
  chatIds?: unknown;
  text?: unknown;
  markdown?: unknown;
  idempotencyKey?: unknown;
};

type StoredPushPayload = {
  users: string[];
  departments: string[];
  tags: string[];
  chat_ids: string[];
  text: string;
  markdown: boolean;
};

type PushDeliveryResult = {
  target: string;
  chunks: number;
};

type StoredPushResult = {
  applied: number;
  results: PushDeliveryResult[];
  delivered?: PushDeliveredSummary;
  failed_target?: string;
};

type PushCreateDeps = Pick<ToolDeps, "config" | "store" | "client">;
type PushConfirmDeps = Pick<ToolDeps, "config" | "store" | "client">;

function normalizeRecipientIds(value: unknown, field: string, max: number): string[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value)) {
    throw new ServiceError("INVALID_REQUEST", `${field} 必须是字符串数组`);
  }
  const items: string[] = [];
  const seen = new Set<string>();
  for (const raw of value) {
    const id = String(raw ?? "").trim();
    if (!id) continue;
    if (id.length > PUSH_ID_MAX_LENGTH) {
      throw new ServiceError("INVALID_REQUEST", `${field} 中的标识过长`);
    }
    if (seen.has(id)) continue;
    seen.add(id);
    items.push(id);
  }
  if (items.length > max) {
    throw new ServiceError("INVALID_REQUEST", `${field} 最多 ${max} 个`);
  }
  return items;
}

function pushFingerprint(payload: StoredPushPayload): string {
  return crypto
    .createHash("sha256")
    .update(
      JSON.stringify([
        payload.users,
        payload.departments,
        payload.tags,
        payload.chat_ids,
        payload.text,
        payload.markdown,
      ]),
    )
    .digest("hex");
}

function normalizePushInput(input: MessagePushInput): StoredPushPayload {
  const users = normalizeRecipientIds(input.users, "users", PUSH_RECIPIENTS_MAX);
  const departments = normalizeRecipientIds(input.departments, "departments", PUSH_RECIPIENTS_MAX);
  const tags = normalizeRecipientIds(input.tags, "tags", PUSH_RECIPIENTS_MAX);
  const chatIds = normalizeRecipientIds(input.chatIds, "chat_ids", PUSH_CHATS_MAX);

  if (users.length + departments.length + tags.length > PUSH_RECIPIENTS_MAX) {
    throw new ServiceError("INVALID_REQUEST", `users/departments/tags 合计最多 ${PUSH_RECIPIENTS_MAX} 个`);
  }
  if (users.length + departments.length + tags.length + chatIds.length === 0) {
    throw new ServiceError("INVALID_REQUEST", "主动推送至少需要一个接收方");
  }

  const text = String(input.text ?? "");
  if (!text.trim()) {
    throw new ServiceError("INVALID_REQUEST", "text 不能为空");
  }
  if (Buffer.byteLength(text, "utf8") > PUSH_TEXT_MAX_BYTES) {
    throw new ServiceError("INVALID_REQUEST", `text 超过 ${PUSH_TEXT_MAX_BYTES} 字节`);
  }

  return {
    users,
    departments,
    tags,
    chat_ids: chatIds,
    text,
    markdown: input.markdown === true,
  };
}

function parseStoredPushPayload(row: PendingActionRow): StoredPushPayload {
  let parsed: Partial<StoredPushPayload>;
  try {
    parsed = JSON.parse(row.payload) as Partial<StoredPushPayload>;
  } catch {
    throw new ServiceError("INTERNAL_ERROR", "待确认操作的载荷已损坏");
  }
  if (!Array.isArray(parsed.chat_ids) || typeof parsed.text !== "string") {
    throw new ServiceError("INTERNAL_ERROR", "待确认操作的载荷已损坏");
  }
  return {
    users: Array.isArray(parsed.users) ? parsed.users : [],
    departments: Array.isArray(parsed.departments) ? parsed.departments : [],
    tags: Array.isArray(parsed.tags) ? parsed.tags : [],
    chat_ids: parsed.chat_ids,
    text: parsed.text,
    markdown: parsed.markdown === true,
  };
}

function pushTargetCount(payload: StoredPushPayload): number {
  return payload.users.length + payload.departments.length + payload.tags.length + payload.chat_ids.length;
}

function maskChatId(chatId: string): string {
  if (chatId.length <= 8) return "****";
  return `${chatId.slice(0, 4)}****${chatId.slice(-4)}`;
}

/**
 * 创建主动推送的待确认操作。永远不在这里发送：
 * - 首次创建：落 pending_action，抛 409 CONFIRMATION_REQUIRED
 * - 同键重复：返回同一 action_id（已成功则回放结果）
 */
export async function createMessagePushAction(
  deps: PushCreateDeps,
  auth: AuthContext,
  input: MessagePushInput,
): Promise<ConfirmResult> {
  const started = Date.now();
  const resource = "push:multicast";

  requireScopeWithAudit(deps.store, auth, "message.push", "MESSAGE_PUSH", resource);
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }

  const payload = normalizePushInput(input);
  const idempotencyKey = String(input.idempotencyKey ?? "").trim();
  if (!idempotencyKey) {
    throw new ServiceError("INVALID_REQUEST", "主动推送必须携带 idempotency_key");
  }
  if (idempotencyKey.length > PUSH_ID_MAX_LENGTH) {
    throw new ServiceError("INVALID_REQUEST", "idempotency_key 过长");
  }

  const targets = pushTargetCount(payload);
  const idempotencyScope = `message.push:${auth.callerId}`;
  const fingerprint = pushFingerprint(payload);
  const state = deps.store.beginIdempotency(idempotencyScope, idempotencyKey);
  deps.store.expirePendingActions();

  if (state.state === "done") {
    if (storedFingerprint(state.response) !== fingerprint) {
      deps.store.recordAudit({
        requestId: auth.requestId,
        caller: auth.callerId,
        action: "MESSAGE_PUSH",
        resource,
        decision: "DENY",
        result: "REJECTED",
        errorCode: "IDEMPOTENCY_CONFLICT",
        latencyMs: Date.now() - started,
        detail: { reason: "idempotency_key_reused_with_different_payload" },
      });
      throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键已用于不同的请求内容");
    }
    const actionId = storedActionId(state.response);
    const existing = actionId ? deps.store.getPendingAction(actionId) : undefined;
    if (existing) {
      return replayExistingAction(deps.store, auth, existing, started, "MESSAGE_PUSH", { targets });
    }
    deps.store.releaseIdempotency(idempotencyScope, idempotencyKey);
  } else if (state.state === "in_progress") {
    throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键的请求正在处理中");
  }

  const expiresAt = isoAfter(pendingActionTtlMs(deps.config));
  let row: PendingActionRow;
  try {
    row = deps.store.createPendingAction({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "MESSAGE_PUSH",
      resource,
      payload,
      expiresAt,
    });
    deps.store.completeIdempotency(idempotencyScope, idempotencyKey, { fingerprint, action_id: row.id });
  } catch (err) {
    deps.store.releaseIdempotency(idempotencyScope, idempotencyKey);
    throw err instanceof ServiceError ? err : new ServiceError("INTERNAL_ERROR", String(err));
  }

  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "MESSAGE_PUSH",
    resource,
    decision: "PENDING",
    result: "SUCCESS",
    latencyMs: Date.now() - started,
    detail: {
      action_id: row.id,
      targets,
      users: payload.users.length,
      departments: payload.departments.length,
      tags: payload.tags.length,
      chats: payload.chat_ids.length,
      expires_at: expiresAt,
    },
  });
  await notifyPendingAction({ config: deps.config, store: deps.store, client: deps.client }, row);
  throw confirmationRequired(row, "主动推送属于高风险操作，需要人工确认后才会发送");
}

/** 查询待确认操作状态；不返回 payload 与幂等键 */
export function getPendingActionView(
  deps: SmartSheetDeps,
  auth: AuthContext,
  actionId: string,
): Record<string, unknown> {
  const row = deps.store.getPendingAction(actionId);
  if (!row) {
    throw new ServiceError("INVALID_REQUEST", "待确认操作不存在");
  }
  requireScopeWithAudit(deps.store, auth, "admin.manage", "ACTION_STATUS", row.resource);
  deps.store.expirePendingActions();
  const current = deps.store.getPendingAction(actionId) ?? row;
  return {
    action_id: current.id,
    status: current.status,
    action: current.action,
    resource: current.resource,
    created_at: current.created_at,
    expires_at: current.expires_at,
    confirmed_at: current.confirmed_at,
    confirmed_by: current.confirmed_by,
    error_code: current.error_code,
    result: current.result ? parseJsonOrNull(current.result) : null,
  };
}

const PENDING_ACTION_LIST_STATUSES = [
  "PENDING",
  "EXECUTING",
  "SUCCEEDED",
  "FAILED",
  "EXPIRED",
  "CANCELED",
] as const;

export type PendingActionListInput = {
  status?: unknown;
  limit?: unknown;
};

/** 管理端待确认操作列表：默认只列 PENDING，不返回 payload / result */
export function listPendingActionsView(
  deps: Pick<ToolDeps, "config" | "store">,
  auth: AuthContext,
  input: PendingActionListInput,
): { items: Record<string, unknown>[]; count: number } {
  requireScopeWithAudit(deps.store, auth, "admin.manage", "ACTION_LIST", "actions");
  deps.store.expirePendingActions();

  const rawStatus = String(input.status ?? "").trim().toUpperCase();
  let status: string | undefined = "PENDING";
  if (rawStatus === "ALL") {
    status = undefined;
  } else if (rawStatus) {
    if (!(PENDING_ACTION_LIST_STATUSES as readonly string[]).includes(rawStatus)) {
      throw new ServiceError(
        "INVALID_REQUEST",
        `status 必须是 ${PENDING_ACTION_LIST_STATUSES.join(" / ")} / ALL`,
      );
    }
    status = rawStatus;
  }

  const rawLimit = Number(input.limit ?? 50);
  const limit = Number.isFinite(rawLimit)
    ? Math.min(Math.max(Math.trunc(rawLimit), 1), 200)
    : 50;
  const rows = deps.store.listPendingActions({ status, limit });

  return {
    items: rows.map((row) => ({
      action_id: row.id,
      action: row.action,
      resource: row.resource,
      status: row.status,
      created_at: row.created_at,
      expires_at: row.expires_at,
      confirmed_at: row.confirmed_at,
      confirmed_by: row.confirmed_by,
      error_code: row.error_code,
    })),
    count: rows.length,
  };
}

function parseJsonOrNull(value: string): unknown {
  try {
    return JSON.parse(value) as unknown;
  } catch {
    return null;
  }
}

function pendingActionDetailView(row: PendingActionRow): Record<string, unknown> {
  return {
    action_id: row.id,
    status: row.status,
    action: row.action,
    resource: row.resource,
    created_at: row.created_at,
    expires_at: row.expires_at,
    confirmed_at: row.confirmed_at,
    confirmed_by: row.confirmed_by,
    error_code: row.error_code,
    result: row.result ? parseJsonOrNull(row.result) : null,
  };
}

function normalizePendingActionStatus(value: unknown): string | undefined {
  const rawStatus = String(value ?? "").trim().toUpperCase();
  if (rawStatus === "ALL") return undefined;
  if (!rawStatus) return "PENDING";
  if (!(PENDING_ACTION_LIST_STATUSES as readonly string[]).includes(rawStatus)) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `status 必须是 ${PENDING_ACTION_LIST_STATUSES.join(" / ")} / ALL`,
    );
  }
  return rawStatus;
}

function normalizePendingActionLimit(value: unknown): number {
  const rawLimit = Number(value ?? 50);
  return Number.isFinite(rawLimit) ? Math.min(Math.max(Math.trunc(rawLimit), 1), 200) : 50;
}

/** 发起方查询自己创建的待确认操作；确认/取消仍归 admin.manage */
export function listMyPendingActionsView(
  deps: Pick<ToolDeps, "config" | "store">,
  auth: AuthContext,
  input: PendingActionListInput,
): { items: Record<string, unknown>[]; count: number } {
  requireScopeWithAudit(deps.store, auth, "action.read", "ACTION_LIST_MINE", "actions:mine");
  deps.store.expirePendingActions();
  const status = normalizePendingActionStatus(input.status);
  const limit = normalizePendingActionLimit(input.limit);
  const rows = deps.store.listPendingActions({ status, caller: auth.callerId, limit });
  return {
    items: rows.map((row) => ({
      action_id: row.id,
      action: row.action,
      resource: row.resource,
      status: row.status,
      created_at: row.created_at,
      expires_at: row.expires_at,
      confirmed_at: row.confirmed_at,
      confirmed_by: row.confirmed_by,
      error_code: row.error_code,
    })),
    count: rows.length,
  };
}

/** 发起方查询自己的单个待确认操作状态 */
export function getMyPendingActionView(
  deps: Pick<ToolDeps, "config" | "store">,
  auth: AuthContext,
  actionId: string,
): Record<string, unknown> {
  requireScopeWithAudit(deps.store, auth, "action.read", "ACTION_STATUS_MINE", "actions:mine");
  const row = deps.store.getPendingAction(actionId);
  if (!row || row.caller !== auth.callerId) {
    throw new ServiceError("INVALID_REQUEST", "待确认操作不存在或不属于当前调用方");
  }
  deps.store.expirePendingActions();
  const current = deps.store.getPendingAction(actionId) ?? row;
  return pendingActionDetailView(current);
}

/** 回放已存结果；批量写入与主动推送共用同一份 result 结构 */
function successFromStored(row: PendingActionRow): ConfirmResult {
  const parsed = (parseJsonOrNull(row.result ?? "") ?? {}) as {
    applied?: unknown;
    results?: unknown;
    delivered?: unknown;
  };
  return {
    action_id: row.id,
    status: "SUCCEEDED",
    applied: typeof parsed.applied === "number" ? parsed.applied : 0,
    results: Array.isArray(parsed.results) ? parsed.results : [],
    ...(parsed.delivered && typeof parsed.delivered === "object"
      ? { delivered: parsed.delivered as PushDeliveredSummary }
      : {}),
  };
}

type ConfirmDeps = Pick<
  ToolDeps,
  "config" | "store" | "smartSheet" | "robotSmartSheet" | "client"
>;

/**
 * 确认并执行待确认操作。
 * 抢占是条件更新（PENDING 且未过期），并发确认只会有一个执行者。
 */
export async function confirmPendingAction(
  deps: ConfirmDeps,
  auth: AuthContext,
  actionId: string,
): Promise<ConfirmResult> {
  const started = Date.now();
  const row = deps.store.getPendingAction(actionId);
  if (!row) {
    throw new ServiceError("INVALID_REQUEST", "待确认操作不存在");
  }
  requireScopeWithAudit(deps.store, auth, "admin.manage", "ACTION_CONFIRM", row.resource);
  deps.store.expirePendingActions();

  const current = deps.store.getPendingAction(actionId) ?? row;
  if (current.status === "SUCCEEDED") {
    const stored = parseStoredBatchResult(current.result);
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "ACTION_CONFIRM",
      resource: current.resource,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: {
        action_id: current.id,
        applied: stored.applied,
        confirmed_by: current.confirmed_by,
        idempotent_replay: true,
      },
    });
    return successFromStored(current);
  }
  if (current.status === "EXPIRED") {
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "ACTION_CONFIRM",
      resource: current.resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: "INVALID_REQUEST",
      latencyMs: Date.now() - started,
      detail: { action_id: current.id, status: "EXPIRED" },
    });
    throw new ServiceError("INVALID_REQUEST", `待确认操作已过期（expires_at=${current.expires_at}），未执行`, {
      action_id: current.id,
      status: current.status,
      expires_at: current.expires_at,
    });
  }
  if (current.status === "FAILED") {
    const stored = parseStoredBatchResult(current.result);
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "ACTION_CONFIRM",
      resource: current.resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: "INVALID_REQUEST",
      latencyMs: Date.now() - started,
      detail: { action_id: current.id, status: "FAILED", applied: stored.applied },
    });
    throw new ServiceError("INVALID_REQUEST", `待确认操作已失败（error_code=${current.error_code ?? "UNKNOWN"}），不再执行`, {
      action_id: current.id,
      status: current.status,
      applied: stored.applied,
      error_code: current.error_code,
    });
  }
  if (current.status === "CANCELED") {
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "ACTION_CONFIRM",
      resource: current.resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: "INVALID_REQUEST",
      latencyMs: Date.now() - started,
      detail: { action_id: current.id, status: current.status },
    });
    throw new ServiceError("INVALID_REQUEST", "待确认操作已被取消，不再执行", {
      action_id: current.id,
      status: current.status,
    });
  }
  if (current.status === "EXECUTING") {
    throw new ServiceError("IDEMPOTENCY_CONFLICT", "待确认操作正在执行中，请稍后查询状态", {
      action_id: current.id,
      status: current.status,
    });
  }

  const confirmedAt = isoNow();
  if (!deps.store.claimPendingAction(actionId, auth.callerId, confirmedAt)) {
    const latest = deps.store.getPendingAction(actionId) ?? current;
    if (latest.status === "SUCCEEDED") {
      return successFromStored(latest);
    }
    throw new ServiceError("IDEMPOTENCY_CONFLICT", `待确认操作状态已变更为 ${latest.status}，未执行`, {
      action_id: latest.id,
      status: latest.status,
    });
  }

  if (current.action === "SMARTSHEET_BATCH_UPSERT") {
    return executeBatchPendingAction(deps, current, auth, started);
  }
  if (current.action === "MESSAGE_PUSH") {
    return executeMessagePush(deps, current, auth, started);
  }

  deps.store.completePendingAction(actionId, {
    status: "FAILED",
    result: { applied: 0, results: [] },
    errorCode: "INVALID_REQUEST",
  });
  throw new ServiceError("INVALID_REQUEST", `不支持的待确认操作类型：${current.action}`, {
    action_id: actionId,
    status: "FAILED",
  });
}

export type CancelResult = {
  action_id: string;
  status: "CANCELED";
};

/** 取消待确认操作：只有 PENDING 且未过期可取消，重复取消直接回放 */
export function cancelPendingAction(
  deps: Pick<ToolDeps, "config" | "store">,
  auth: AuthContext,
  actionId: string,
): CancelResult {
  const started = Date.now();
  const row = deps.store.getPendingAction(actionId);
  if (!row) {
    throw new ServiceError("INVALID_REQUEST", "待确认操作不存在");
  }
  requireScopeWithAudit(deps.store, auth, "admin.manage", "ACTION_CANCEL", row.resource);
  deps.store.expirePendingActions();

  const current = deps.store.getPendingAction(actionId) ?? row;
  if (current.status === "CANCELED") {
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "ACTION_CANCEL",
      resource: current.resource,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: { action_id: current.id, status: current.status, idempotent_replay: true },
    });
    return { action_id: current.id, status: "CANCELED" };
  }
  if (current.status === "EXECUTING") {
    throw new ServiceError("IDEMPOTENCY_CONFLICT", "待确认操作正在执行中，无法取消", {
      action_id: current.id,
      status: current.status,
    });
  }
  if (current.status !== "PENDING") {
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "ACTION_CANCEL",
      resource: current.resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: "INVALID_REQUEST",
      latencyMs: Date.now() - started,
      detail: { action_id: current.id, status: current.status },
    });
    throw new ServiceError("INVALID_REQUEST", `待确认操作当前状态为 ${current.status}，无法取消`, {
      action_id: current.id,
      status: current.status,
    });
  }

  if (!deps.store.cancelPendingAction(actionId, auth.callerId)) {
    const latest = deps.store.getPendingAction(actionId) ?? current;
    if (latest.status === "CANCELED") {
      return { action_id: latest.id, status: "CANCELED" };
    }
    throw new ServiceError("IDEMPOTENCY_CONFLICT", `待确认操作状态已变更为 ${latest.status}，未取消`, {
      action_id: latest.id,
      status: latest.status,
    });
  }

  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "ACTION_CANCEL",
    resource: current.resource,
    decision: "ALLOW",
    result: "SUCCESS",
    latencyMs: Date.now() - started,
    detail: { action_id: current.id, status: "CANCELED" },
  });
  return { action_id: current.id, status: "CANCELED" };
}

/**
 * 处理企微模板卡片按钮回调。
 * 回调已通过企微验签，且 InboundIngestor 已校验点击人属于确认人名单；
 * 这里用内部 admin 上下文执行确认/取消，审计会记录 wecom-card:<userid>。
 */
export async function handleCardAction(deps: ConfirmDeps, input: CardActionInput): Promise<void> {
  const auth: AuthContext = {
    callerId: `wecom-card:${input.fromUser}`,
    scopes: ["admin.manage"],
    requestId: input.requestId,
  };
  try {
    if (input.decision === "confirm") {
      await confirmPendingAction(deps, auth, input.actionId);
    } else {
      cancelPendingAction({ config: deps.config, store: deps.store }, auth, input.actionId);
    }
  } catch (err) {
    if (err instanceof ServiceError) return; // 业务层已写审计
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "CARD_ACTION",
      resource: `action:${input.actionId}`,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: "INTERNAL_ERROR",
      detail: { action_id: input.actionId, decision: input.decision },
    });
  }
}

async function executeBatchPendingAction(
  deps: SmartSheetDeps,
  row: PendingActionRow,
  auth: AuthContext,
  started: number,
): Promise<ConfirmResult> {
  const actionId = row.id;
  const payload = parseStoredBatchPayload(row);
  const client =
    payload.plane === "robot"
      ? deps.robotSmartSheet
      : smartSheetOf(deps);
  if (!client) {
    throw new ServiceError("SMARTSHEET_UNAVAILABLE", "robot-plane 智能表格未配置 WECOM_DOC_ROBOT_APIKEY");
  }
  const results: BatchUpsertRecordResult[] = [];
  try {
    for (const item of payload.items) {
      const written = await client.upsertRecord({
        docId: payload.doc_id,
        ...(payload.doc_url ? { docUrl: payload.doc_url } : {}),
        sheetTitle: payload.sheet_title,
        recordId: item.record_id,
        values: item.values,
      });
      results.push({ record_id: written.recordId, created: written.created });
    }
  } catch (err) {
    const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
    // 补偿回滚：删除本次新增的记录；更新类记录无法在不预读旧值的情况下还原，如实报告剩余条数
    const createdIds = results.filter((item) => item.created).map((item) => item.record_id);
    let rolledBack = 0;
    let rollbackFailed = 0;
    if (createdIds.length > 0) {
      try {
        const deleted = await client.deleteRecords({
          docId: payload.doc_id,
          ...(payload.doc_url ? { docUrl: payload.doc_url } : {}),
          sheetTitle: payload.sheet_title,
          recordIds: createdIds,
        });
        rolledBack = deleted.deleted;
        rollbackFailed = createdIds.length - deleted.deleted;
      } catch (rollbackErr) {
        rollbackFailed = createdIds.length;
        log.warn("batch upsert rollback failed", {
          action_id: actionId,
          created: createdIds.length,
          error: rollbackErr instanceof Error ? rollbackErr.message : String(rollbackErr),
        });
      }
    }
    const stored: StoredBatchResult = {
      applied: results.length,
      results,
      failed_index: results.length,
      rolled_back: rolledBack,
      rollback_failed: rollbackFailed,
    };
    deps.store.completePendingAction(actionId, {
      status: "FAILED",
      result: stored,
      errorCode: error.code,
    });
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "ACTION_CONFIRM",
      resource: row.resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: error.code,
      latencyMs: Date.now() - started,
      detail: {
        action_id: actionId,
        applied: results.length,
        rolled_back: rolledBack,
        rollback_failed: rollbackFailed,
        confirmed_by: auth.callerId,
        docid_masked: maskIdentifier(payload.doc_id),
      },
    });
    throw new ServiceError(
      error.code,
      `批量写入在第 ${results.length + 1} 条失败，已停止后续条目；已补偿删除 ${rolledBack} 条新增记录` +
        (rollbackFailed > 0 ? `，${rollbackFailed} 条回滚失败需人工处理` : "") +
        `：${error.message}`,
      {
        action_id: actionId,
        applied: results.length,
        failed_index: results.length,
        rolled_back: rolledBack,
        rollback_failed: rollbackFailed,
        results,
      },
    );
  }

  const stored: StoredBatchResult = { applied: results.length, results };
  deps.store.completePendingAction(actionId, { status: "SUCCEEDED", result: stored });
  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "ACTION_CONFIRM",
    resource: row.resource,
    decision: "ALLOW",
    result: "SUCCESS",
    latencyMs: Date.now() - started,
    detail: {
      action_id: actionId,
      applied: results.length,
      confirmed_by: auth.callerId,
      docid_masked: maskIdentifier(payload.doc_id),
    },
  });
  return { action_id: actionId, status: "SUCCEEDED", applied: results.length, results };
}

async function executeMessagePush(
  deps: PushConfirmDeps,
  row: PendingActionRow,
  auth: AuthContext,
  started: number,
): Promise<ConfirmResult> {
  const actionId = row.id;
  const payload = parseStoredPushPayload(row);
  const delivered: PushDeliveredSummary = {
    users: payload.users.length,
    departments: payload.departments.length,
    tags: payload.tags.length,
    chats: payload.chat_ids.length,
  };
  const results: PushDeliveryResult[] = [];

  try {
    for (const chatId of payload.chat_ids) {
      const sent = await deps.client.sendMessage({
        chatId,
        text: payload.text,
        markdown: payload.markdown,
      });
      results.push({ target: `chat:${maskChatId(chatId)}`, chunks: sent.chunks });
    }
    if (payload.users.length + payload.departments.length + payload.tags.length > 0) {
      const sent = await deps.client.pushMessage({
        users: payload.users,
        departments: payload.departments,
        tags: payload.tags,
        text: payload.text,
        markdown: payload.markdown,
      });
      results.push({ target: "broadcast", chunks: sent.chunks });
    }
  } catch (err) {
    const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
    // 失败发生在第 results.length + 1 个投递单元：群聊逐个发送在前，聚合群发在后
    const failedTarget =
      results.length < payload.chat_ids.length
        ? `chat:${maskChatId(payload.chat_ids[results.length]!)}`
        : "broadcast";
    const stored: StoredPushResult = { applied: results.length, results, failed_target: failedTarget };
    deps.store.completePendingAction(actionId, {
      status: "FAILED",
      result: stored,
      errorCode: error.code,
    });
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "ACTION_CONFIRM",
      resource: row.resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: error.code,
      latencyMs: Date.now() - started,
      detail: {
        action_id: actionId,
        applied: results.length,
        confirmed_by: auth.callerId,
        failed_target: failedTarget,
      },
    });
    throw new ServiceError(
      error.code,
      `主动推送在第 ${results.length + 1} 个接收方失败，已停止后续发送：${error.message}`,
      { action_id: actionId, applied: results.length, failed_target: failedTarget, results },
    );
  }

  const stored: StoredPushResult = { applied: results.length, results, delivered };
  deps.store.completePendingAction(actionId, { status: "SUCCEEDED", result: stored });
  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "ACTION_CONFIRM",
    resource: row.resource,
    decision: "ALLOW",
    result: "SUCCESS",
    latencyMs: Date.now() - started,
    detail: {
      action_id: actionId,
      applied: results.length,
      confirmed_by: auth.callerId,
      users: delivered.users,
      departments: delivered.departments,
      tags: delivered.tags,
      chats: delivered.chats,
    },
  });
  return { action_id: actionId, status: "SUCCEEDED", applied: results.length, results, delivered };
}

// ------------------------------------------------------------------ kf
// 微信客服：发消息 / 查询会话状态 / 转人工。入站回调同步尚未接入。

const KF_ID_MAX_LENGTH = 128;
const KF_TEXT_MAX_BYTES = 2048;

export type KfStateInput = {
  openKfId?: unknown;
  externalUserId?: unknown;
};

export type KfSendInput = KfStateInput & { text?: unknown; idempotencyKey?: unknown };

export type KfHandoffInput = KfStateInput & { servicerUserId?: unknown };

type KfDeps = Pick<ToolDeps, "config" | "store" | "kf">;

function kfClientOf(deps: KfDeps): KfClient {
  return deps.kf ?? createUnavailableKfClient();
}

function normalizeKfTarget(input: KfStateInput): { openKfId: string; externalUserId: string } {
  const openKfId = String(input.openKfId ?? "").trim();
  const externalUserId = String(input.externalUserId ?? "").trim();
  if (!openKfId || !externalUserId) {
    throw new ServiceError("INVALID_REQUEST", "open_kf_id 与 external_user_id 必填");
  }
  if (openKfId.length > KF_ID_MAX_LENGTH || externalUserId.length > KF_ID_MAX_LENGTH) {
    throw new ServiceError("INVALID_REQUEST", "open_kf_id 或 external_user_id 过长");
  }
  return { openKfId, externalUserId };
}

function kfResource(externalUserId: string): string {
  return `kf:${maskIdentifier(externalUserId)}`;
}

function kfSendFingerprint(
  target: { openKfId: string; externalUserId: string },
  text: string,
): string {
  return crypto
    .createHash("sha256")
    .update(JSON.stringify([target.openKfId, target.externalUserId, text]))
    .digest("hex");
}

export type KfAccountsInput = {
  limit?: unknown;
  offset?: unknown;
};

/** 客服账号发现：让调用方不必只能从回调事件里拿 open_kf_id */
export async function listKfAccounts(
  deps: KfDeps,
  auth: AuthContext,
  input: KfAccountsInput,
) {
  requireScopeWithAudit(deps.store, auth, "kf.manage", "KF_ACCOUNTS", "kf:accounts");
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }
  const rawLimit = Number(input.limit ?? 100);
  const limit = Number.isFinite(rawLimit)
    ? Math.min(Math.max(Math.trunc(rawLimit), 1), 100)
    : 100;
  const rawOffset = Number(input.offset ?? 0);
  const offset = Number.isFinite(rawOffset) ? Math.max(Math.trunc(rawOffset), 0) : 0;

  const started = Date.now();
  try {
    const accounts = await kfClientOf(deps).listAccounts({ offset, limit });
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "KF_ACCOUNTS",
      resource: "kf:accounts",
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: { count: accounts.length, offset, limit },
    });
    return {
      items: accounts.map((account) => ({
        open_kf_id: account.openKfId,
        ...(account.name ? { name: account.name } : {}),
        ...(account.avatar ? { avatar: account.avatar } : {}),
      })),
      count: accounts.length,
      offset,
      limit,
    };
  } catch (err) {
    const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "KF_ACCOUNTS",
      resource: "kf:accounts",
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: error.code,
      latencyMs: Date.now() - started,
    });
    throw error;
  }
}

export async function getKfState(
  deps: KfDeps,
  auth: AuthContext,
  input: KfStateInput,
): Promise<{ open_kf_id: string; external_user_id: string; service_state: number; servicer_user_id?: string }> {
  const target = normalizeKfTarget(input);
  const resource = kfResource(target.externalUserId);
  requireScopeWithAudit(deps.store, auth, "kf.manage", "KF_STATE", resource);
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }
  const started = Date.now();
  try {
    const state = await kfClientOf(deps).getServiceState(target);
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "KF_STATE",
      resource,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: { service_state: state.serviceState },
    });
    return {
      open_kf_id: target.openKfId,
      external_user_id: target.externalUserId,
      service_state: state.serviceState,
      ...(state.servicerUserId ? { servicer_user_id: state.servicerUserId } : {}),
    };
  } catch (err) {
    const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "KF_STATE",
      resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: error.code,
      latencyMs: Date.now() - started,
    });
    throw error;
  }
}

export async function sendKfText(
  deps: KfDeps,
  auth: AuthContext,
  input: KfSendInput,
): Promise<{ sent: true; chunks: number }> {
  const target = normalizeKfTarget(input);
  const resource = kfResource(target.externalUserId);
  requireScopeWithAudit(deps.store, auth, "kf.manage", "KF_SEND", resource);
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }
  const text = String(input.text ?? "");
  if (!text.trim()) {
    throw new ServiceError("INVALID_REQUEST", "text 不能为空");
  }
  const idempotencyKey = String(input.idempotencyKey ?? "").trim();
  if (idempotencyKey.length > 128) {
    throw new ServiceError("INVALID_REQUEST", "idempotency_key 过长");
  }

  const chunks = splitTextByBytes(text, KF_TEXT_MAX_BYTES);
  const started = Date.now();
  const idempotencyScope = `kf.send:${auth.callerId}`;
  const fingerprint = kfSendFingerprint(target, text);

  if (idempotencyKey) {
    const state = deps.store.beginIdempotency(idempotencyScope, idempotencyKey);
    if (state.state === "done") {
      if (storedFingerprint(state.response) !== fingerprint) {
        throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键已用于不同的请求内容");
      }
      const stored = (state.response as { result?: { sent: true; chunks: number } }).result;
      const result = stored ?? { sent: true as const, chunks: 0 };
      deps.store.recordAudit({
        requestId: auth.requestId,
        caller: auth.callerId,
        action: "KF_SEND",
        resource,
        decision: "ALLOW",
        result: "SUCCESS",
        latencyMs: Date.now() - started,
        detail: { chunks: result.chunks, idempotent_replay: true },
      });
      return result;
    }
    if (state.state === "in_progress") {
      throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键的请求正在处理中");
    }
    if (state.state === "failed") {
      if (storedFingerprint(state.response) !== fingerprint) {
        throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键已用于不同的请求内容");
      }
      const failure = (state.response as { error?: { code?: ErrorCode; message?: string } }).error;
      const code = failure?.code ?? "WECOM_API_ERROR";
      deps.store.recordAudit({
        requestId: auth.requestId,
        caller: auth.callerId,
        action: "KF_SEND",
        resource,
        decision: "ALLOW",
        result: "FAILURE",
        errorCode: code,
        latencyMs: Date.now() - started,
        detail: { idempotent_replay: true },
      });
      throw new ServiceError(code, failure?.message ?? "上一次发送失败，请使用新的幂等键重试");
    }
  }

  try {
    const client = kfClientOf(deps);
    for (const chunk of chunks) {
      await client.sendText({ ...target, text: chunk });
    }
    deps.store.ensureConversation({
      conversationKey: `wecom:${deps.config.corpId}:kf:${target.openKfId}:${target.externalUserId}`,
      corpId: deps.config.corpId,
      externalUserId: target.externalUserId,
      channel: "wecom_kf",
    });
    const result = { sent: true as const, chunks: chunks.length };
    if (idempotencyKey) {
      deps.store.completeIdempotency(idempotencyScope, idempotencyKey, { fingerprint, result });
    }
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "KF_SEND",
      resource,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: { chunks: chunks.length },
    });
    return result;
  } catch (err) {
    const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
    if (idempotencyKey) {
      if (
        error.code === "INVALID_REQUEST" ||
        error.code === "KF_UNAVAILABLE" ||
        error.code === "WECOM_DISABLED"
      ) {
        // 明确未发出：释放幂等键，允许原样重试
        deps.store.releaseIdempotency(idempotencyScope, idempotencyKey);
      } else {
        // 可能已发出（含分片中途失败）：缓存失败，避免同键重试重复发送
        deps.store.failIdempotency(idempotencyScope, idempotencyKey, {
          fingerprint,
          error: { code: error.code, message: error.message },
        });
      }
    }
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "KF_SEND",
      resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: error.code,
      latencyMs: Date.now() - started,
    });
    throw error;
  }
}

export type KfMediaSendInput = KfStateInput & {
  mediaId?: unknown;
  mediaType?: unknown;
  title?: unknown;
  description?: unknown;
  idempotencyKey?: unknown;
};

/** 客服发送图片/语音/视频/文件（L1 单发，不分片）；media_id 由 /v1/media/upload 或官方接口提供 */
export async function sendKfMedia(
  deps: KfDeps,
  auth: AuthContext,
  input: KfMediaSendInput,
): Promise<{ sent: true; media_type: string; media_id: string; msg_id?: string }> {
  const target = normalizeKfTarget(input);
  const resource = kfResource(target.externalUserId);
  requireScopeWithAudit(deps.store, auth, "kf.manage", "KF_SEND_MEDIA", resource);
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }
  const mediaId = String(input.mediaId ?? "").trim();
  if (!mediaId) {
    throw new ServiceError("INVALID_REQUEST", "media_id 不能为空；先调用 /v1/media/upload 上传");
  }
  if (mediaId.length > 512) {
    throw new ServiceError("INVALID_REQUEST", "media_id 过长");
  }
  const mediaType = normalizeMediaType(input.mediaType);
  const idempotencyKey = String(input.idempotencyKey ?? "").trim();
  if (idempotencyKey.length > 128) {
    throw new ServiceError("INVALID_REQUEST", "idempotency_key 过长");
  }
  const title = String(input.title ?? "").trim();
  const description = String(input.description ?? "").trim();
  const started = Date.now();
  const idempotencyScope = `kf.send.media:${auth.callerId}`;
  const fingerprint = crypto
    .createHash("sha256")
    .update(JSON.stringify([target.openKfId, target.externalUserId, mediaType, mediaId, title, description]))
    .digest("hex");
  type Result = { sent: true; media_type: string; media_id: string; msg_id?: string };

  if (idempotencyKey) {
    const state = deps.store.beginIdempotency(idempotencyScope, idempotencyKey);
    if (state.state === "done") {
      if (storedFingerprint(state.response) !== fingerprint) {
        throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键已用于不同的请求内容");
      }
      const stored = (state.response as { result?: Result }).result;
      const result = stored ?? { sent: true as const, media_type: mediaType, media_id: mediaId };
      deps.store.recordAudit({
        requestId: auth.requestId,
        caller: auth.callerId,
        action: "KF_SEND_MEDIA",
        resource,
        decision: "ALLOW",
        result: "SUCCESS",
        latencyMs: Date.now() - started,
        detail: { media_type: mediaType, idempotent_replay: true },
      });
      return result;
    }
    if (state.state === "in_progress") {
      throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键的请求正在处理中");
    }
    if (state.state === "failed") {
      if (storedFingerprint(state.response) !== fingerprint) {
        throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键已用于不同的请求内容");
      }
      const failure = (state.response as { error?: { code?: ErrorCode; message?: string } }).error;
      throw new ServiceError(failure?.code ?? "WECOM_API_ERROR", failure?.message ?? "上一次发送失败，请使用新的幂等键重试");
    }
  }

  try {
    const sent = await kfClientOf(deps).sendMedia({
      ...target,
      mediaType,
      mediaId,
      ...(title ? { title } : {}),
      ...(description ? { description } : {}),
    });
    deps.store.ensureConversation({
      conversationKey: `wecom:${deps.config.corpId}:kf:${target.openKfId}:${target.externalUserId}`,
      corpId: deps.config.corpId,
      externalUserId: target.externalUserId,
      channel: "wecom_kf",
    });
    const result: Result = {
      sent: true as const,
      media_type: mediaType,
      media_id: mediaId,
      ...(sent.msgId ? { msg_id: sent.msgId } : {}),
    };
    if (idempotencyKey) {
      deps.store.completeIdempotency(idempotencyScope, idempotencyKey, { fingerprint, result });
    }
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "KF_SEND_MEDIA",
      resource,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: { media_type: mediaType },
    });
    return result;
  } catch (err) {
    const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
    if (idempotencyKey) {
      if (error.code === "INVALID_REQUEST" || error.code === "KF_UNAVAILABLE" || error.code === "WECOM_DISABLED") {
        deps.store.releaseIdempotency(idempotencyScope, idempotencyKey);
      } else {
        deps.store.failIdempotency(idempotencyScope, idempotencyKey, {
          fingerprint,
          error: { code: error.code, message: error.message },
        });
      }
    }
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "KF_SEND_MEDIA",
      resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: error.code,
      latencyMs: Date.now() - started,
      detail: { media_type: mediaType },
    });
    throw error;
  }
}

export async function handoffKf(
  deps: KfDeps,
  auth: AuthContext,
  input: KfHandoffInput,
): Promise<{ service_state: number; servicer_user_id?: string }> {
  const target = normalizeKfTarget(input);
  const resource = kfResource(target.externalUserId);
  requireScopeWithAudit(deps.store, auth, "kf.manage", "KF_HANDOFF", resource);
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }
  const servicerUserId = String(input.servicerUserId ?? "").trim();
  if (servicerUserId.length > KF_ID_MAX_LENGTH) {
    throw new ServiceError("INVALID_REQUEST", "servicer_user_id 过长");
  }
  const serviceState = servicerUserId ? 3 : 2;
  const started = Date.now();
  try {
    const state = await kfClientOf(deps).transfer({
      ...target,
      serviceState,
      ...(servicerUserId ? { servicerUserId } : {}),
    });
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "KF_HANDOFF",
      resource,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: { service_state: state.serviceState, has_servicer: Boolean(servicerUserId) },
    });
    return {
      service_state: state.serviceState,
      ...(state.servicerUserId ? { servicer_user_id: state.servicerUserId } : {}),
    };
  } catch (err) {
    const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "KF_HANDOFF",
      resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: error.code,
      latencyMs: Date.now() - started,
    });
    throw error;
  }
}

// ---------------------------------------------------------------- bot
const BOT_TEXT_MAX_BYTES = 4096;

export type BotSendDeps = Pick<ToolDeps, "config" | "store" | "bot">;

export type BotSendKernelInput = {
  chatType?: unknown;
  chatId?: unknown;
  text?: unknown;
  markdown?: unknown;
  /** 模板卡片内容（对象）；提供时忽略 text/markdown，整卡发送不分片 */
  card?: unknown;
  idempotencyKey?: unknown;
};

function botClientOf(deps: BotSendDeps): BotClient {
  return deps.bot ?? createUnavailableBotClient();
}

function botResource(chatId: string): string {
  return `bot:${maskIdentifier(chatId)}`;
}

function botSendFingerprint(input: {
  chatType: string;
  chatId: string;
  markdown: boolean;
  text: string;
  card: string;
}): string {
  return crypto
    .createHash("sha256")
    .update(JSON.stringify([input.chatType, input.chatId, input.markdown, input.text, input.card]))
    .digest("hex");
}

/**
 * 智能机器人主动发送内核（REST 与 MCP 共用）。
 * 通道为企微智能机器人 WebSocket（aibot_send_msg）；超过 4096 字节自动分片。
 */
export async function sendBotMessage(
  deps: BotSendDeps,
  auth: AuthContext,
  input: BotSendKernelInput,
): Promise<{ sent: true; chunks: number; req_id?: string; task_id?: string }> {
  const chatType = String(input.chatType ?? "single").trim().toLowerCase();
  const chatId = String(input.chatId ?? "").trim();
  const resource = botResource(chatId);
  requireScopeWithAudit(deps.store, auth, "message.send", "BOT_SEND", resource);
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }
  if (chatType !== "single" && chatType !== "group") {
    throw new ServiceError("INVALID_REQUEST", "chat_type 必须是 single 或 group");
  }
  if (!chatId) {
    throw new ServiceError("INVALID_REQUEST", "chat_id 不能为空");
  }
  const card =
    input.card !== undefined && input.card !== null
      ? input.card && typeof input.card === "object" && !Array.isArray(input.card)
        ? ({ ...(input.card as Record<string, unknown>) } as Record<string, unknown>)
        : undefined
      : undefined;
  if (input.card !== undefined && input.card !== null && !card) {
    throw new ServiceError("INVALID_REQUEST", "card 必须是对象");
  }
  if (card && !String(card.card_type ?? "").trim()) {
    throw new ServiceError("INVALID_REQUEST", "card.card_type 不能为空");
  }
  const taskId = card && !String(card.task_id ?? "").trim() ? `card_${crypto.randomUUID().replace(/-/g, "")}` : "";
  if (card && taskId) {
    card.task_id = taskId;
  }
  const text = String(input.text ?? "");
  if (!card && !text.trim()) {
    throw new ServiceError("INVALID_REQUEST", "text 与 card 至少提供一个");
  }
  const markdown = input.markdown !== false;
  const idempotencyKey = String(input.idempotencyKey ?? "").trim();
  if (idempotencyKey.length > 128) {
    throw new ServiceError("INVALID_REQUEST", "idempotency_key 过长");
  }

  const chunks = card ? [] : splitTextByBytes(text, BOT_TEXT_MAX_BYTES);
  const started = Date.now();
  const idempotencyScope = `bot.send:${auth.callerId}`;
  const fingerprint = botSendFingerprint({
    chatType,
    chatId,
    markdown,
    text,
    card: card ? JSON.stringify(card) : "",
  });

  if (idempotencyKey) {
    const state = deps.store.beginIdempotency(idempotencyScope, idempotencyKey);
    if (state.state === "done") {
      if (storedFingerprint(state.response) !== fingerprint) {
        throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键已用于不同的请求内容");
      }
      const stored = (state.response as { result?: { sent: true; chunks: number; req_id?: string; task_id?: string } }).result;
      const result = stored ?? { sent: true as const, chunks: 0 };
      deps.store.recordAudit({
        requestId: auth.requestId,
        caller: auth.callerId,
        action: "BOT_SEND",
        resource,
        decision: "ALLOW",
        result: "SUCCESS",
        latencyMs: Date.now() - started,
        detail: { chunks: result.chunks, idempotent_replay: true },
      });
      return result;
    }
    if (state.state === "in_progress") {
      throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键的请求正在处理中");
    }
    if (state.state === "failed") {
      if (storedFingerprint(state.response) !== fingerprint) {
        throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键已用于不同的请求内容");
      }
      const failure = (state.response as { error?: { code?: ErrorCode; message?: string } }).error;
      const code = failure?.code ?? "WECOM_API_ERROR";
      deps.store.recordAudit({
        requestId: auth.requestId,
        caller: auth.callerId,
        action: "BOT_SEND",
        resource,
        decision: "ALLOW",
        result: "FAILURE",
        errorCode: code,
        latencyMs: Date.now() - started,
        detail: { idempotent_replay: true },
      });
      throw new ServiceError(code, failure?.message ?? "上一次发送失败，请使用新的幂等键重试");
    }
  }

  try {
    const client = botClientOf(deps);
    let reqId: string | undefined;
    if (card) {
      const sent = await client.sendMessage({ chatId, chatType: chatType as "single" | "group", content: "", markdown, card });
      reqId = sent.reqId ?? reqId;
    } else {
      for (const chunk of chunks) {
        const sent = await client.sendMessage({ chatId, chatType: chatType as "single" | "group", content: chunk, markdown });
        reqId = sent.reqId ?? reqId;
      }
    }
    deps.store.ensureConversation({
      conversationKey: `wecom:${deps.config.corpId}:${chatType === "group" ? "chat" : "user"}:${chatId}`,
      corpId: deps.config.corpId,
      externalUserId: chatType === "single" ? chatId : "",
      externalChatId: chatType === "group" ? chatId : null,
      channel: "wecom_bot",
    });
    const result = {
      sent: true as const,
      chunks: card ? 1 : chunks.length,
      ...(reqId ? { req_id: reqId } : {}),
      ...(card ? { task_id: String(card.task_id ?? "") } : {}),
    };
    if (idempotencyKey) {
      deps.store.completeIdempotency(idempotencyScope, idempotencyKey, { fingerprint, result });
    }
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "BOT_SEND",
      resource,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: {
        chunks: card ? 1 : chunks.length,
        chat_type: chatType,
        ...(card ? { card_type: String(card.card_type), task_id: String(card.task_id ?? "") } : {}),
      },
    });
    return result;
  } catch (err) {
    const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
    if (idempotencyKey) {
      if (
        error.code === "INVALID_REQUEST" ||
        error.code === "BOT_UNAVAILABLE" ||
        error.code === "WECOM_DISABLED"
      ) {
        // 明确未发出：释放幂等键，允许原样重试
        deps.store.releaseIdempotency(idempotencyScope, idempotencyKey);
      } else {
        // 可能已发出（含分片中途失败）：缓存失败，避免同键重试重复发送
        deps.store.failIdempotency(idempotencyScope, idempotencyKey, {
          fingerprint,
          error: { code: error.code, message: error.message },
        });
      }
    }
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "BOT_SEND",
      resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: error.code,
      latencyMs: Date.now() - started,
    });
    throw error;
  }
}

export type BotMediaSendKernelInput = {
  chatType?: unknown;
  chatId?: unknown;
  mediaType?: unknown;
  fileName?: unknown;
  contentBase64?: unknown;
  title?: unknown;
  description?: unknown;
  idempotencyKey?: unknown;
};

function botMediaFingerprint(input: {
  chatType: string;
  chatId: string;
  mediaType: BotMediaType;
  fileName: string;
  contentHash: string;
  title: string;
  description: string;
}): string {
  return crypto
    .createHash("sha256")
    .update(
      JSON.stringify([
        input.chatType,
        input.chatId,
        input.mediaType,
        input.fileName,
        input.contentHash,
        input.title,
        input.description,
      ]),
    )
    .digest("hex");
}

/**
 * 智能机器人媒体发送内核（REST 与 MCP 共用）。
 *
 * aibot 的媒体消息必须使用机器人通道自己上传的临时 media_id，因此调用方传
 * base64 内容，服务先 uploadMedia 再 sendMediaMessage；大小限制与 app 媒体一致。
 */
export async function sendBotMedia(
  deps: BotSendDeps,
  auth: AuthContext,
  input: BotMediaSendKernelInput,
): Promise<{ sent: true; media_type: BotMediaType; req_id?: string }> {
  const chatType = String(input.chatType ?? "single").trim().toLowerCase();
  const chatId = String(input.chatId ?? "").trim();
  const resource = botResource(chatId);
  requireScopeWithAudit(deps.store, auth, "message.send", "BOT_SEND_MEDIA", resource);
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }
  if (chatType !== "single" && chatType !== "group") {
    throw new ServiceError("INVALID_REQUEST", "chat_type 必须是 single 或 group");
  }
  if (!chatId) {
    throw new ServiceError("INVALID_REQUEST", "chat_id 不能为空");
  }
  const mediaType = normalizeMediaType(input.mediaType);
  const fileName = safeFileName(String(input.fileName ?? ""), mediaType);
  const encoded = String(input.contentBase64 ?? "").trim();
  if (!encoded) {
    throw new ServiceError("INVALID_REQUEST", "content_base64 不能为空");
  }
  if (!/^[A-Za-z0-9+/=\s]+$/.test(encoded)) {
    throw new ServiceError("INVALID_REQUEST", "content_base64 不是合法 Base64");
  }
  const buffer = Buffer.from(encoded, "base64");
  if (buffer.length === 0) {
    throw new ServiceError("INVALID_REQUEST", "媒体内容为空");
  }
  const maxBytes = MEDIA_MAX_BYTES[mediaType];
  if (buffer.length > maxBytes) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `${mediaType} 超过 ${maxBytes} 字节上限（当前 ${buffer.length} 字节）；请改用 file 类型或压缩后重试`,
    );
  }
  const title = mediaType === "video" ? String(input.title ?? "").trim() : "";
  const description = mediaType === "video" ? String(input.description ?? "").trim() : "";
  const idempotencyKey = String(input.idempotencyKey ?? "").trim();
  if (idempotencyKey.length > 128) {
    throw new ServiceError("INVALID_REQUEST", "idempotency_key 过长");
  }
  const fingerprint = botMediaFingerprint({
    chatType,
    chatId,
    mediaType,
    fileName,
    contentHash: crypto.createHash("sha256").update(buffer).digest("hex"),
    title,
    description,
  });

  const started = Date.now();
  const idempotencyScope = `bot.send.media:${auth.callerId}`;

  if (idempotencyKey) {
    const state = deps.store.beginIdempotency(idempotencyScope, idempotencyKey);
    if (state.state === "done") {
      if (storedFingerprint(state.response) !== fingerprint) {
        throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键已用于不同的请求内容");
      }
      const stored = (
        state.response as { result?: { sent: true; media_type: BotMediaType; req_id?: string } }
      ).result;
      const result = stored ?? { sent: true as const, media_type: mediaType };
      deps.store.recordAudit({
        requestId: auth.requestId,
        caller: auth.callerId,
        action: "BOT_SEND_MEDIA",
        resource,
        decision: "ALLOW",
        result: "SUCCESS",
        latencyMs: Date.now() - started,
        detail: { media_type: mediaType, idempotent_replay: true },
      });
      return result;
    }
    if (state.state === "in_progress") {
      throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键的请求正在处理中");
    }
    if (state.state === "failed") {
      if (storedFingerprint(state.response) !== fingerprint) {
        throw new ServiceError("IDEMPOTENCY_CONFLICT", "相同幂等键已用于不同的请求内容");
      }
      const failure = (state.response as { error?: { code?: ErrorCode; message?: string } }).error;
      const code = failure?.code ?? "WECOM_API_ERROR";
      deps.store.recordAudit({
        requestId: auth.requestId,
        caller: auth.callerId,
        action: "BOT_SEND_MEDIA",
        resource,
        decision: "ALLOW",
        result: "FAILURE",
        errorCode: code,
        latencyMs: Date.now() - started,
        detail: { media_type: mediaType, idempotent_replay: true },
      });
      throw new ServiceError(code, failure?.message ?? "上一次发送失败，请使用新的幂等键重试");
    }
  }

  try {
    const client = botClientOf(deps);
    const sent = await client.sendMedia({
      chatId,
      chatType: chatType as "single" | "group",
      mediaType,
      buffer,
      fileName,
      ...(title ? { title } : {}),
      ...(description ? { description } : {}),
    });
    deps.store.ensureConversation({
      conversationKey: `wecom:${deps.config.corpId}:${chatType === "group" ? "chat" : "user"}:${chatId}`,
      corpId: deps.config.corpId,
      externalUserId: chatType === "single" ? chatId : "",
      externalChatId: chatType === "group" ? chatId : null,
      channel: "wecom_bot",
    });
    const result = {
      sent: true as const,
      media_type: mediaType,
      ...(sent.reqId ? { req_id: sent.reqId } : {}),
    };
    if (idempotencyKey) {
      deps.store.completeIdempotency(idempotencyScope, idempotencyKey, { fingerprint, result });
    }
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "BOT_SEND_MEDIA",
      resource,
      decision: "ALLOW",
      result: "SUCCESS",
      latencyMs: Date.now() - started,
      detail: {
        chat_type: chatType,
        media_type: mediaType,
        size: buffer.length,
        file_name: fileName,
      },
    });
    return result;
  } catch (err) {
    const error = err instanceof ServiceError ? err : new ServiceError("WECOM_API_ERROR", describeError(err));
    if (idempotencyKey) {
      if (
        error.code === "INVALID_REQUEST" ||
        error.code === "BOT_UNAVAILABLE" ||
        error.code === "WECOM_DISABLED"
      ) {
        deps.store.releaseIdempotency(idempotencyScope, idempotencyKey);
      } else {
        deps.store.failIdempotency(idempotencyScope, idempotencyKey, {
          fingerprint,
          error: { code: error.code, message: error.message },
        });
      }
    }
    deps.store.recordAudit({
      requestId: auth.requestId,
      caller: auth.callerId,
      action: "BOT_SEND_MEDIA",
      resource,
      decision: "ALLOW",
      result: "FAILURE",
      errorCode: error.code,
      latencyMs: Date.now() - started,
      detail: { media_type: mediaType, size: buffer.length },
    });
    throw error;
  }
}

function directoryClientOf(deps: ToolDeps): DirectoryClient {
  return deps.directory ?? createUnavailableDirectoryClient();
}

/** 通讯录搜索：姓名 / userid → 候选成员（供智能体消歧后发消息） */
export async function searchDirectoryUsers(
  deps: ToolDeps,
  auth: AuthContext,
  input: { query?: unknown; limit?: unknown; departmentId?: unknown },
): Promise<{ items: DirectoryUser[]; count: number }> {
  requireScope(auth, "directory.read");
  const query = String(input.query ?? "").trim();
  const rawLimit = Number(input.limit ?? 20);
  const limit = Math.min(Math.max(Number.isFinite(rawLimit) ? Math.trunc(rawLimit) : 20, 1), 50);
  let departmentId: number | undefined;
  if (input.departmentId !== undefined && input.departmentId !== null && input.departmentId !== "") {
    const parsed = Number(input.departmentId);
    if (!Number.isFinite(parsed)) {
      throw new ServiceError("INVALID_REQUEST", "department_id 必须是数字");
    }
    departmentId = parsed;
  }
  const items = await directoryClientOf(deps).searchUsers(query, limit, departmentId);
  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "DIRECTORY_SEARCH",
    resource: null,
    decision: "ALLOW",
    result: "SUCCESS",
    detail: { query_length: query.length, count: items.length },
  });
  return { items, count: items.length };
}

/** 通讯录成员详情（手机号/邮箱已脱敏） */
export async function getDirectoryUser(
  deps: ToolDeps,
  auth: AuthContext,
  input: { userid?: unknown },
) {
  requireScope(auth, "directory.read");
  const userid = String(input.userid ?? "").trim();
  if (!userid) {
    throw new ServiceError("INVALID_REQUEST", "userid 不能为空");
  }
  const user = await directoryClientOf(deps).getUser(userid);
  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "DIRECTORY_GET_USER",
    resource: null,
    decision: "ALLOW",
    result: "SUCCESS",
    detail: { found: true },
  });
  return user;
}

export async function listDirectoryDepartments(deps: ToolDeps, auth: AuthContext) {
  requireScope(auth, "directory.read");
  const items = await directoryClientOf(deps).listDepartments();
  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "DIRECTORY_DEPARTMENTS",
    resource: null,
    decision: "ALLOW",
    result: "SUCCESS",
    detail: { count: items.length },
  });
  return { items, count: items.length };
}

export async function listDirectoryTags(deps: ToolDeps, auth: AuthContext) {
  requireScope(auth, "directory.read");
  const items = await directoryClientOf(deps).listTags();
  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "DIRECTORY_TAGS",
    resource: null,
    decision: "ALLOW",
    result: "SUCCESS",
    detail: { count: items.length },
  });
  return { items, count: items.length };
}

function conversationKindOf(row: ConversationRow): ConversationKind {
  if (row.conversation_key.includes(":kf:")) return "kf";
  return row.external_chat_id ? "chat" : "user";
}

/** 客服会话键形如 wecom:{corp}:kf:{open_kf_id}:{external_user_id} */
function openKfIdOf(conversationKey: string): string | null {
  const parts = conversationKey.split(":");
  return parts[2] === "kf" ? parts[3] ?? null : null;
}

/**
 * 会话目录（L0 只读）。
 *
 * 出站接口都要求调用方先有 chatid / open_kf_id / userid，而它们过去只能从
 * 入站事件里偶然获得。这里把服务已经记录过的会话显式暴露出来，支持按类型
 * 与关键字过滤、分页，作为“ID 发现”的入口。
 */
export async function listConversations(
  deps: Pick<ToolDeps, "store">,
  auth: AuthContext,
  input: { kind?: unknown; channel?: unknown; keyword?: unknown; limit?: unknown; offset?: unknown },
) {
  requireScope(auth, "directory.read");
  const rawKind = String(input.kind ?? "").trim().toLowerCase();
  if (rawKind && !["user", "chat", "kf"].includes(rawKind)) {
    throw new ServiceError("INVALID_REQUEST", "kind 必须是 user / chat / kf");
  }
  const rawChannel = String(input.channel ?? "").trim().toLowerCase();
  if (rawChannel && !["app", "wecom_bot", "wecom_kf"].includes(rawChannel)) {
    throw new ServiceError("INVALID_REQUEST", "channel 必须是 app / wecom_bot / wecom_kf");
  }
  const keyword = String(input.keyword ?? "").trim();
  if (keyword.length > 128) {
    throw new ServiceError("INVALID_REQUEST", "keyword 不能超过 128 字符");
  }
  const rawLimit = Number(input.limit ?? 50);
  const rawOffset = Number(input.offset ?? 0);
  const limit = Math.min(Math.max(Number.isFinite(rawLimit) ? Math.trunc(rawLimit) : 50, 1), 200);
  const offset = Math.min(
    Math.max(Number.isFinite(rawOffset) ? Math.trunc(rawOffset) : 0, 0),
    1_000_000,
  );
  const { items, total } = deps.store.listConversations({
    ...(rawKind ? { kind: rawKind as ConversationKind } : {}),
    ...(rawChannel ? { channel: rawChannel as ConversationChannel } : {}),
    ...(keyword ? { keyword } : {}),
    limit,
    offset,
  });
  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "CONVERSATION_LIST",
    resource: null,
    decision: "ALLOW",
    result: "SUCCESS",
    detail: {
      kind: rawKind || "all",
      channel: rawChannel || "all",
      keyword_length: keyword.length,
      count: items.length,
      total,
    },
  });
  return {
    items: items.map((row) => {
      const kind = conversationKindOf(row);
      const openKfId = openKfIdOf(row.conversation_key);
      const aliasExternalId =
        kind === "chat" ? row.external_chat_id : kind === "user" ? row.external_user_id : openKfId;
      const alias = aliasExternalId
        ? deps.store.getConversationAliasByExternalId({
            aliasType: kind,
            externalId: aliasExternalId,
            corpId: row.corp_id,
          })
        : undefined;
      return {
        conversation_key: row.conversation_key,
        kind,
        channel: row.channel ?? (kind === "kf" ? "wecom_kf" : null),
        external_user_id: row.external_user_id,
        external_chat_id: row.external_chat_id,
        open_kf_id: openKfId,
        display_name: alias?.display_name ?? null,
        created_at: row.created_at,
        last_active_at: row.last_active_at,
      };
    }),
    total,
    limit,
    offset,
  };
}

// ---------------------------------------------------------- app resource

export type AppResourceListInput = {
  plane?: unknown;
  type?: unknown;
  parentId?: unknown;
  keyword?: unknown;
  caller?: unknown;
  limit?: unknown;
  offset?: unknown;
};

/**
 * 应用资源台账查询：解决「当前应用下有哪些资源」。
 *
 * 默认跨调用方共享（自建应用与智能机器人拆成两个智能体时仍能互相看到）；
 * `caller=me` 只看自己创建的资源。服务端配置 `WECOM_RESOURCE_LEDGER_SHARED=false`
 * 时恢复按 caller 隔离，此时 `caller=all` 需要 admin.manage。
 */
export function listAppResourcesView(
  deps: Pick<ToolDeps, "store">,
  auth: AuthContext,
  input: AppResourceListInput,
  options: { shared?: boolean } = {},
) {
  requireScopeWithAudit(deps.store, auth, "directory.read", "RESOURCE_LIST", "app_resource");

  const shared = options.shared !== false;

  const rawPlane = String(input.plane ?? "").trim().toLowerCase();
  if (rawPlane && !(APP_RESOURCE_PLANES as readonly string[]).includes(rawPlane)) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `不支持的 plane：${rawPlane}；可选：${APP_RESOURCE_PLANES.join(" / ")}`,
    );
  }
  const rawType = String(input.type ?? "").trim().toLowerCase();
  if (rawType && !(APP_RESOURCE_TYPES as readonly string[]).includes(rawType)) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `不支持的 type：${rawType}；可选：${APP_RESOURCE_TYPES.join(" / ")}`,
    );
  }
  const rawCaller = String(input.caller ?? "").trim().toLowerCase() || (shared ? "all" : "me");
  if (!["me", "all"].includes(rawCaller)) {
    throw new ServiceError("INVALID_REQUEST", "caller 必须是 me 或 all");
  }
  if (!shared && rawCaller === "all") {
    requireScopeWithAudit(deps.store, auth, "admin.manage", "RESOURCE_LIST", "app_resource");
  }
  const parentId = String(input.parentId ?? "").trim();
  const keyword = String(input.keyword ?? "").trim();
  if (keyword.length > 128) {
    throw new ServiceError("INVALID_REQUEST", "keyword 不能超过 128 字符");
  }
  const rawLimit = Number(input.limit ?? 50);
  const rawOffset = Number(input.offset ?? 0);
  const limit = Math.min(Math.max(Number.isFinite(rawLimit) ? Math.trunc(rawLimit) : 50, 1), 200);
  const offset = Math.min(
    Math.max(Number.isFinite(rawOffset) ? Math.trunc(rawOffset) : 0, 0),
    1_000_000,
  );

  const { items, total } = deps.store.findAppResources({
    ...(rawPlane ? { plane: rawPlane as AppResourcePlane } : {}),
    ...(rawType ? { resourceType: rawType as AppResourceType } : {}),
    ...(parentId ? { parentId } : {}),
    ...(rawCaller === "me" ? { caller: auth.callerId } : {}),
    ...(keyword ? { keyword } : {}),
    limit,
    offset,
  });

  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "RESOURCE_LIST",
    resource: "app_resource",
    decision: "ALLOW",
    result: "SUCCESS",
    detail: {
      plane: rawPlane || "all",
      type: rawType || "all",
      caller: rawCaller,
      has_parent: Boolean(parentId),
      keyword_length: keyword.length,
      count: items.length,
      total,
    },
  });

  return {
    items: items.map(appResourceView),
    total,
    limit,
    offset,
  };
}

function appResourceView(row: AppResourceRow) {
  return {
    plane: row.plane,
    resource_type: row.resource_type,
    external_id: row.external_id,
    parent_id: row.parent_id,
    title: row.title,
    url: row.url,
    caller: row.caller,
    source_action: row.source_action,
    created_at: row.created_at,
    updated_at: row.updated_at,
  };
}

// ------------------------------------------------------- conversation alias

export type ConversationAliasInput = {
  aliasType?: unknown;
  externalId?: unknown;
  displayName?: unknown;
};

function normalizeAliasType(value: unknown): ConversationAliasType {
  const text = String(value ?? "").trim().toLowerCase();
  if (!["chat", "user", "kf"].includes(text)) {
    throw new ServiceError("INVALID_REQUEST", "alias_type 必须是 chat / user / kf");
  }
  return text as ConversationAliasType;
}

export function setConversationAlias(
  deps: Pick<ToolDeps, "config" | "store">,
  auth: AuthContext,
  input: ConversationAliasInput,
) {
  requireScopeWithAudit(deps.store, auth, "admin.manage", "CONVERSATION_ALIAS_SET", "alias");
  const aliasType = normalizeAliasType(input.aliasType);
  const externalId = String(input.externalId ?? "").trim();
  const displayName = String(input.displayName ?? "").trim();
  if (!externalId) throw new ServiceError("INVALID_REQUEST", "external_id 不能为空");
  if (!displayName) throw new ServiceError("INVALID_REQUEST", "display_name 不能为空");
  if (displayName.length > 128) throw new ServiceError("INVALID_REQUEST", "display_name 过长");

  const row = deps.store.upsertConversationAlias({
    aliasType,
    externalId,
    displayName,
    ...(deps.config.corpId ? { corpId: deps.config.corpId } : {}),
  });
  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "CONVERSATION_ALIAS_SET",
    resource: "alias",
    decision: "ALLOW",
    result: "SUCCESS",
    detail: { alias_type: aliasType, display_name: displayName.slice(0, 64) },
  });
  return {
    id: row.id,
    alias_type: row.alias_type,
    external_id: row.external_id,
    display_name: row.display_name,
  };
}

export function listConversationAliasesView(
  deps: Pick<ToolDeps, "store">,
  auth: AuthContext,
  input: { aliasType?: unknown; limit?: unknown },
) {
  requireScopeWithAudit(deps.store, auth, "directory.read", "CONVERSATION_ALIAS_LIST", "alias");
  const aliasType = input.aliasType ? normalizeAliasType(input.aliasType) : undefined;
  const rawLimit = Number(input.limit ?? 100);
  const limit = Number.isFinite(rawLimit)
    ? Math.min(Math.max(Math.trunc(rawLimit), 1), 200)
    : 100;
  const rows = deps.store.listConversationAliases({
    ...(aliasType ? { aliasType } : {}),
    limit,
  });
  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "CONVERSATION_ALIAS_LIST",
    resource: "alias",
    decision: "ALLOW",
    result: "SUCCESS",
    detail: { alias_type: aliasType ?? "all", count: rows.length },
  });
  return {
    items: rows.map((row) => ({
      id: row.id,
      alias_type: row.alias_type,
      external_id: row.external_id,
      display_name: row.display_name,
      updated_at: row.updated_at,
    })),
    count: rows.length,
  };
}

export function deleteConversationAlias(
  deps: Pick<ToolDeps, "store">,
  auth: AuthContext,
  aliasId: string,
) {
  requireScopeWithAudit(deps.store, auth, "admin.manage", "CONVERSATION_ALIAS_DELETE", "alias");
  const deleted = deps.store.deleteConversationAlias(aliasId);
  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "CONVERSATION_ALIAS_DELETE",
    resource: "alias",
    decision: "ALLOW",
    result: deleted ? "SUCCESS" : "FAILURE",
    ...(deleted ? {} : { errorCode: "INVALID_REQUEST" as const }),
  });
  if (!deleted) throw new ServiceError("INVALID_REQUEST", "别名不存在");
  return { deleted: true };
}

/**
 * 按群名解析 chatid。别名表由机器人入站时自动登记（群名登记句式或报文自带群名），
 * 也可通过 wecom-resource 的 alias_set 动作手工写入。
 */
export function resolveChatIdByGroupName(
  deps: Pick<ToolDeps, "config" | "store">,
  groupName: string,
): string {
  const corpId = deps.config.corpId ?? "";
  const exact = deps.store.getConversationAlias({
    aliasType: "chat",
    displayName: groupName,
    corpId,
  });
  if (exact) return exact.external_id;

  const candidates = deps.store
    .listConversationAliases({ aliasType: "chat", limit: 200 })
    .filter((row) => row.corp_id === corpId && row.display_name.includes(groupName));
  if (candidates.length === 1) return candidates[0]!.external_id;
  if (candidates.length > 1) {
    throw new ServiceError(
      "AMBIGUOUS_ALIAS",
      `群名「${groupName}」匹配到多个群，请改用 chat_id 明确目标`,
      {
        candidates: candidates.map((row) => ({
          chat_id: row.external_id,
          display_name: row.display_name,
        })),
      },
    );
  }
  throw new ServiceError(
    "ALIAS_NOT_FOUND",
    `找不到名为「${groupName}」的群`,
    {
      next_action: `在该群里 @智能机器人 发送「本群叫：${groupName}」即可完成登记`,
      suggested_tool: "wecom-resource",
    },
  );
}

/**
 * 出站事件：把「已向谁发出什么」回传给订阅方，供外部平台同步到接收方的空间。
 * 复用 inbound_job 作为事件队列（共享重试、死信与订阅分发），payload 自带 direction=outbound。
 * client_message_id 作为去重键，保证重试或平台重放不产生第二条事件。
 */
export function emitOutboundEvent(
  deps: Pick<ToolDeps, "config" | "store">,
  auth: Pick<AuthContext, "callerId" | "actAs">,
  params: {
    conversationKey: string;
    channel: ConversationChannel;
    text: string;
    targetUserId?: string;
    targetChatId?: string;
    msgType: string;
    clientMessageId?: string;
    origin?: string;
    causationId?: string;
    hop?: number;
  },
): void {
  const eventId = `out_${crypto.randomUUID().replace(/-/g, "")}`;
  const dedupeKey = params.clientMessageId
    ? `out:sent:${deps.config.corpId}:${params.conversationKey}:${params.clientMessageId}`
    : `out:${eventId}`;
  const targetSubject = params.targetUserId
    ? deps.store.getBinding(params.targetUserId)?.subject_id ?? null
    : null;
  const payload = {
    event_type: "wecom.message.sent",
    event_id: eventId,
    direction: "outbound",
    conversation_key: params.conversationKey,
    channel: params.channel,
    actor_subject_id: auth.actAs ?? null,
    caller: auth.callerId,
    target_subject_id: targetSubject,
    external_user_id: params.targetUserId ?? null,
    external_chat_id: params.targetChatId ?? null,
    msg_type: params.msgType,
    text: params.text,
    client_message_id: params.clientMessageId ?? null,
    origin: params.origin ?? "api",
    causation_id: params.causationId ?? null,
    hop: params.hop ?? 1,
    sent_at: new Date().toISOString(),
  };
  deps.store.insertInboundJob({
    dedupeKey,
    corpId: deps.config.corpId,
    externalUserId: params.targetUserId ?? "",
    externalChatId: params.targetChatId ?? null,
    conversationKey: params.conversationKey,
    msgType: payload.event_type,
    payload: JSON.stringify(payload),
    maxAttempts: deps.config.subscriptionMaxAttempts,
  });
}

/**
 * 发送前预检（preflight=true 时启用）：
 * - 目标企微用户必须已绑定内部主体，否则消息无法回传到对方空间；
 * - 智能机器人只能在已建立的会话内发送，未建会话直接给出可读错误；
 * - 以他人身份（act_as）发给另一个主体时，需要 message.send.cross_user 权限。
 */
export function preflightOutboundTarget(
  deps: Pick<ToolDeps, "config" | "store">,
  auth: Pick<AuthContext, "scopes" | "actAs">,
  params: {
    userId: string;
    chatId: string;
    conversationKey: string;
    channel: ConversationChannel;
  },
): void {
  if (!params.userId) return; // 群聊目标不做绑定/会话预检
  const targetBinding = deps.store.getBinding(params.userId);
  if (!targetBinding) {
    throw new ServiceError(
      "TARGET_UNBOUND",
      `目标企微用户 ${params.userId} 尚未绑定内部主体，消息无法回传到对方空间`,
      {
        next_action:
          "先让该用户在企微给应用或机器人发一条消息完成绑定，或调用 POST /v1/bindings 手工绑定",
      },
    );
  }
  if (
    auth.actAs &&
    targetBinding.subject_id !== auth.actAs &&
    !auth.scopes.includes("message.send.cross_user")
  ) {
    throw new ServiceError(
      "CROSS_USER_FORBIDDEN",
      "以其他主体身份向另一主体发送消息需要 message.send.cross_user 权限",
      { actor_subject_id: auth.actAs, target_subject_id: targetBinding.subject_id },
    );
  }
  if (params.channel === "wecom_bot" && !deps.store.getConversation(params.conversationKey)) {
    throw new ServiceError(
      "TARGET_UNREACHABLE",
      `用户 ${params.userId} 尚未与智能机器人建立会话，机器人无法主动发起单聊`,
      { next_action: "先让该用户私聊一次机器人，再发送" },
    );
  }
}

/**
 * 智能机器人单聊只能在已建立的会话内发送。
 * 该检查始终生效（不依赖 preflight），否则会退化为超时而非可读错误。
 */
function assertBotSession(
  deps: Pick<ToolDeps, "store">,
  params: { userId: string; conversationKey: string },
): void {
  if (deps.store.getConversation(params.conversationKey)) return;
  throw new ServiceError(
    "TARGET_UNREACHABLE",
    `用户 ${params.userId} 尚未与智能机器人建立会话，机器人无法主动发起单聊`,
    { next_action: "先让该用户私聊一次机器人，再发送" },
  );
}

/**
 * 批量可达性探测：发送前先确认每个目标能否收到、能否回传到对方空间。
 * 只读，不产生消息，也不会写出站事件。
 */
export function checkReachability(
  deps: Pick<ToolDeps, "config" | "store">,
  auth: Pick<AuthContext, "scopes">,
  input: { channel?: unknown; userIds?: unknown; groupNames?: unknown },
) {
  if (!auth.scopes.includes("message.send")) {
    throw new ServiceError("FORBIDDEN_SCOPE", "调用方缺少权限：message.send");
  }
  const channel: ConversationChannel = input.channel === "wecom_bot" ? "wecom_bot" : "app";
  const userIds = Array.isArray(input.userIds)
    ? input.userIds.map((item) => String(item).trim()).filter(Boolean)
    : [];
  const groupNames = Array.isArray(input.groupNames)
    ? input.groupNames.map((item) => String(item).trim()).filter(Boolean)
    : [];
  if (userIds.length === 0 && groupNames.length === 0) {
    throw new ServiceError("INVALID_REQUEST", "user_ids 与 group_names 至少提供一个");
  }
  if (userIds.length + groupNames.length > 200) {
    throw new ServiceError("INVALID_REQUEST", "单次最多探测 200 个目标");
  }
  const items = userIds.map((userId) => {
    const binding = deps.store.getBinding(userId);
    const conversationKey = `wecom:${deps.config.corpId}:user:${userId}`;
    const hasSession = Boolean(deps.store.getConversation(conversationKey));
    const reachable = channel === "wecom_bot" ? hasSession : true;
    return {
      kind: "user",
      id: userId,
      bound: Boolean(binding),
      subject_id: binding?.subject_id ?? null,
      reachable,
      ...(reachable ? {} : { reason: "NO_BOT_SESSION" }),
    };
  });
  const groups = groupNames.map((groupName) => {
    try {
      const chatId = resolveChatIdByGroupName(deps, groupName);
      return { kind: "group", id: groupName, chat_id: chatId, bound: true, reachable: true };
    } catch (error) {
      const code = error instanceof ServiceError ? error.code : "ALIAS_NOT_FOUND";
      return {
        kind: "group",
        id: groupName,
        chat_id: null,
        bound: false,
        reachable: false,
        reason: code,
      };
    }
  });
  return { channel, items: [...items, ...groups] };
}

/**
 * 按目标发送（主动消息）：user_id 或 chat_id 二选一。
 * 服务端负责拼 conversation_key，调用方不需要知道 corpId。
 */
export async function sendToTarget(
  deps: ToolDeps,
  auth: AuthContext,
  input: {
    userId?: unknown;
    chatId?: unknown;
    groupName?: unknown;
    text?: unknown;
    markdown?: unknown;
    channel?: unknown;
    idempotencyKey?: unknown;
    clientMessageId?: unknown;
    origin?: unknown;
    causationId?: unknown;
    preflight?: unknown;
    hop?: unknown;
  },
) {
  requireScope(auth, "message.send");
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }
  const userId = String(input.userId ?? "").trim();
  const rawChatId = String(input.chatId ?? "").trim();
  const groupName = String(input.groupName ?? "").trim();
  const chatId = rawChatId || (groupName ? resolveChatIdByGroupName(deps, groupName) : "");
  if (Boolean(userId) === Boolean(chatId)) {
    throw new ServiceError("INVALID_REQUEST", "user_id 与 chat_id/group_name 必须二选一");
  }
  const text = String(input.text ?? "");
  if (!text.trim()) {
    throw new ServiceError("INVALID_REQUEST", "text 不能为空");
  }
  const channel = input.channel === "wecom_bot" ? "wecom_bot" : "app";
  const hop = normalizeHop(input.hop);
  if (hop > MAX_LOOP_HOPS) {
    throw new ServiceError(
      "LOOP_DETECTED",
      `消息传递跳数 ${hop} 超过上限 ${MAX_LOOP_HOPS}，疑似回环，已拒绝发送`,
      { next_action: "检查平台侧是否会因收到出站事件而自动再发消息；如属正常链路可调大 hop 上限常量" },
    );
  }
  const clientMessageId = outboundClientMessageId(input);
  const effectiveIdempotencyKey =
    String(input.idempotencyKey ?? "").trim() ||
    (clientMessageId ? `cmid:${clientMessageId}` : undefined);
  const conversationKey = userId
    ? `wecom:${deps.config.corpId}:user:${userId}`
    : `wecom:${deps.config.corpId}:chat:${chatId}`;
  if (input.preflight === true) {
    preflightOutboundTarget(deps, auth, { userId, chatId, conversationKey, channel });
  }
  if (channel === "wecom_bot" && userId) {
    assertBotSession(deps, { userId, conversationKey });
  }
  deps.store.ensureConversation({
    conversationKey,
    corpId: deps.config.corpId,
    externalUserId: userId || "",
    externalChatId: chatId || null,
    channel,
  });
  if (channel === "wecom_bot") {
    const result = await sendBotMessage(deps, auth, {
      chatId: userId || chatId,
      chatType: userId ? "single" : "group",
      text,
      markdown: input.markdown === true,
      idempotencyKey: effectiveIdempotencyKey,
    });
    emitOutboundEvent(deps, auth, {
      conversationKey,
      channel,
      text,
      ...(userId ? { targetUserId: userId } : { targetChatId: chatId }),
      msgType: input.markdown === true ? "markdown" : "text",
      clientMessageId,
      origin: outboundOrigin(input),
      causationId: outboundCausationId(input),
      hop,
    });
    return {
      conversation_key: conversationKey,
      channel,
      sent: true as const,
      chunks: result.chunks,
      ...(result.req_id ? { req_id: result.req_id } : {}),
    };
  }
  const result = await sendConversationMessage(deps, auth, {
    conversationKey,
    text,
    markdown: input.markdown === true,
    idempotencyKey: effectiveIdempotencyKey,
  });
  emitOutboundEvent(deps, auth, {
    conversationKey,
    channel,
    text,
    ...(userId ? { targetUserId: userId } : { targetChatId: chatId }),
    msgType: input.markdown === true ? "markdown" : "text",
    clientMessageId,
    origin: outboundOrigin(input),
    causationId: outboundCausationId(input),
    hop,
  });
  return { ...result, channel };
}

/** 单条消息允许的最大传递跳数；超过即判定为回环，拒绝发送 */
export const MAX_LOOP_HOPS = 10;

function normalizeHop(raw: unknown): number {
  if (raw === undefined || raw === null || raw === "") return 1;
  const value = Number(raw);
  if (!Number.isInteger(value) || value < 1) {
    throw new ServiceError("INVALID_REQUEST", "hop 必须是正整数");
  }
  return value;
}

function outboundClientMessageId(input: {
  clientMessageId?: unknown;
  idempotencyKey?: unknown;
}): string | undefined {
  const value = String(input.clientMessageId ?? input.idempotencyKey ?? "").trim();
  return value || undefined;
}

function outboundOrigin(input: { origin?: unknown }): string {
  return String(input.origin ?? "").trim() || "api";
}

function outboundCausationId(input: { causationId?: unknown }): string | undefined {
  const value = String(input.causationId ?? "").trim();
  return value || undefined;
}

/**
 * 统一回复：根据 conversation_key 前缀自动选择通道。
 * - wecom:{corp}:kf:{open_kf_id}:{external_user_id} → 微信客服
 * - wecom:{corp}:user:{userid} / chat:{chatid} → 应用消息或智能机器人（channel=wecom_bot）
 */
export async function replyToConversation(
  deps: ToolDeps,
  auth: AuthContext,
  input: { conversationKey?: unknown; text?: unknown; channel?: unknown; idempotencyKey?: unknown },
) {
  requireScope(auth, "message.send");
  if (!deps.config.enabled) {
    throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
  }
  const key = String(input.conversationKey ?? "").trim();
  const text = String(input.text ?? "");
  if (!key) {
    throw new ServiceError("INVALID_REQUEST", "conversation_key 不能为空");
  }
  if (!text.trim()) {
    throw new ServiceError("INVALID_REQUEST", "text 不能为空");
  }
  const parts = key.split(":");
  if (parts[0] !== "wecom" || parts.length < 4) {
    throw new ServiceError("INVALID_REQUEST", "conversation_key 格式非法");
  }
  const kind = parts[2];
  const target = parts.slice(3).join(":");
  const idempotencyKey = input.idempotencyKey ? String(input.idempotencyKey) : undefined;

  if (kind === "kf") {
    const openKfId = parts[3] ?? "";
    const externalUserId = parts.slice(4).join(":");
    if (!openKfId || !externalUserId) {
      throw new ServiceError("INVALID_REQUEST", "客服会话键缺少 open_kf_id 或 external_user_id");
    }
    const result = await sendKfText(
      { config: deps.config, store: deps.store, kf: deps.kf },
      auth,
      { openKfId, externalUserId, text, idempotencyKey },
    );
    return { conversation_key: key, channel: "wecom_kf", sent: true as const, chunks: result.chunks };
  }
  if (kind !== "user" && kind !== "chat") {
    throw new ServiceError("INVALID_REQUEST", "conversation_key 类型不支持（仅 user/chat/kf）");
  }
  if (!target) {
    throw new ServiceError("INVALID_REQUEST", "conversation_key 缺少目标 ID");
  }
  const explicitChannel =
    input.channel === "wecom_bot" || input.channel === "app" ? input.channel : undefined;
  const storedChannel = deps.store.getConversation(key)?.channel;
  const channel = explicitChannel ?? (storedChannel === "wecom_bot" ? "wecom_bot" : "app");
  deps.store.ensureConversation({
    conversationKey: key,
    corpId: deps.config.corpId,
    externalUserId: kind === "user" ? target : "",
    externalChatId: kind === "chat" ? target : null,
    channel,
  });
  if (channel === "wecom_bot") {
    const result = await sendBotMessage(deps, auth, {
      chatId: target,
      chatType: kind === "chat" ? "group" : "single",
      text,
      idempotencyKey,
    });
    return {
      conversation_key: key,
      channel,
      sent: true as const,
      chunks: result.chunks,
      ...(result.req_id ? { req_id: result.req_id } : {}),
    };
  }
  const result = await sendConversationMessage(deps, auth, {
    conversationKey: key,
    text,
    idempotencyKey,
  });
  return { ...result, channel: "app" };
}

const SMARTSHEET_DOC_PROPERTIES = {
  doc_id: { type: "string", description: "智能表格文档 ID" },
  docid: { type: "string", description: "doc_id 的别名" },
  doc_url: { type: "string", description: "智能表格链接；与 doc_id 二选一" },
};

type SmartSheetOperationSpec = {
  operation: SmartSheetOperation;
  description: string;
  /** 是否需要解析文档目标（import_query 等任务级操作不需要） */
  doc: boolean;
  properties: Record<string, unknown>;
  required: string[];
  /** 需要校验数量上限的数组参数 */
  arrayKey?: string;
};

/**
 * 与官方「智能机器人 - 智能表格」工具一一对应的扩展操作。
 * 基础增删改查走 app-smartsheet/bot-smartsheet 的 query_records/describe/upsert_record，这里只补结构、视图、
 * 图表、导入、SQL 与上传能力。
 */
const SMARTSHEET_OPERATION_SPECS: SmartSheetOperationSpec[] = [
  {
    operation: "get",
    description: "获取智能表格基本信息（L0 只读）：文档名称、链接与子表列表（含行列数与字段预览）。",
    doc: true,
    properties: {},
    required: [],
  },
  {
    operation: "sheets_add",
    description:
      "新增子表或仪表盘（L1 单写）。可传 sheet_type=smartsheet/dashboard；fields 可在建表时一次性初始化列。",
    doc: true,
    properties: {
      sheet_title: { type: "string", description: "新子表名称" },
      sheet_type: { type: "string", enum: ["smartsheet", "dashboard"], description: "子表类型，默认 smartsheet" },
      fields: {
        type: "array",
        items: { type: "object" },
        description: "初始化字段列表：field_title + field_type + property_xxx",
      },
    },
    required: ["sheet_title"],
  },
  {
    operation: "sheets_update",
    description: "修改子表名称（L1 单写）。sheet_title 定位子表，new_sheet_title 为新名称。",
    doc: true,
    properties: {
      sheet_title: { type: "string", description: "当前子表名称" },
      new_sheet_title: { type: "string", description: "新子表名称" },
    },
    required: ["sheet_title", "new_sheet_title"],
  },
  {
    operation: "sheets_delete",
    description: "删除子表（L2 高风险写）。不可逆；智能表格至少保留一个子表。",
    doc: true,
    properties: { sheet_title: { type: "string", description: "要删除的子表名称" } },
    required: ["sheet_title"],
  },
  {
    operation: "fields_add",
    description: "新增字段（L1 单写）。fields 每项需 field_title + field_type + 对应 property_xxx。",
    doc: true,
    properties: {
      sheet_title: { type: "string", description: "目标子表名称" },
      fields: { type: "array", items: { type: "object" }, description: "新增字段列表" },
    },
    required: ["sheet_title", "fields"],
  },
  {
    operation: "fields_update",
    description: "修改字段（L1 单写）。fields 每项需 field_title + field_type，可用 new_field_title 改名。",
    doc: true,
    properties: {
      sheet_title: { type: "string", description: "目标子表名称" },
      fields: { type: "array", items: { type: "object" }, description: "待修改字段列表" },
    },
    required: ["sheet_title", "fields"],
  },
  {
    operation: "fields_delete",
    description: "删除字段（L2 高风险写）。不可逆；至少保留一个文本字段。",
    doc: true,
    properties: {
      sheet_title: { type: "string", description: "目标子表名称" },
      fields: {
        type: "array",
        items: { type: "object", properties: { field_title: { type: "string" } } },
        description: "待删除字段：仅需 field_title",
      },
    },
    required: ["sheet_title", "fields"],
  },
  {
    operation: "records_add",
    description:
      "批量新增记录（L1 批量写，单次最多 200 条）。records 每项为 {values}；需要人工确认的大批量写入请用 app-smartsheet/bot-smartsheet 的 batch_upsert。",
    doc: true,
    properties: {
      sheet_title: { type: "string", description: "目标子表名称" },
      records: {
        type: "array",
        items: { type: "object", properties: { values: { type: "object" } }, required: ["values"] },
        description: "待新增记录",
      },
    },
    required: ["sheet_title", "records"],
    arrayKey: "records",
  },
  {
    operation: "records_update",
    description:
      "批量更新记录（L1 批量写，单次最多 200 条）。records 每项为 {record_id, values}。",
    doc: true,
    properties: {
      sheet_title: { type: "string", description: "目标子表名称" },
      records: {
        type: "array",
        items: {
          type: "object",
          properties: { record_id: { type: "string" }, values: { type: "object" } },
          required: ["record_id", "values"],
        },
        description: "待更新记录",
      },
    },
    required: ["sheet_title", "records"],
    arrayKey: "records",
  },
  {
    operation: "records_delete",
    description: "批量删除记录（L2 高风险写，单次最多 200 条）。records 每项仅需 record_id。",
    doc: true,
    properties: {
      sheet_title: { type: "string", description: "目标子表名称" },
      records: {
        type: "array",
        items: { type: "object", properties: { record_id: { type: "string" } }, required: ["record_id"] },
        description: "待删除记录",
      },
    },
    required: ["sheet_title", "records"],
    arrayKey: "records",
  },
  {
    operation: "views_list",
    description: "拉取子表视图列表（L0 只读），支持 limit 与 cursor 分页。",
    doc: true,
    properties: {
      sheet_title: { type: "string", description: "目标子表名称" },
      limit: { type: "integer", minimum: 1, maximum: 1000, description: "分页条数" },
      cursor: { type: "string", description: "上一次响应的 next_cursor" },
    },
    required: ["sheet_title"],
  },
  {
    operation: "views_add",
    description: "新增视图（L1 单写）。views 结构以官方 view 定义为准。",
    doc: true,
    properties: {
      sheet_title: { type: "string", description: "目标子表名称" },
      views: { type: "array", items: { type: "object" }, description: "视图定义列表" },
    },
    required: ["sheet_title", "views"],
    arrayKey: "views",
  },
  {
    operation: "views_update",
    description: "更新视图配置（L1 单写）。通常会同时用于调整列宽，views 需带 view_id。",
    doc: true,
    properties: {
      sheet_title: { type: "string", description: "目标子表名称" },
      views: { type: "array", items: { type: "object" }, description: "视图定义列表" },
    },
    required: ["sheet_title", "views"],
    arrayKey: "views",
  },
  {
    operation: "views_delete",
    description: "删除视图（L2 高风险写）。不可逆；至少保留一个视图。",
    doc: true,
    properties: {
      sheet_title: { type: "string", description: "目标子表名称" },
      views: { type: "array", items: { type: "object" }, description: "视图列表，需带 view_id" },
    },
    required: ["sheet_title", "views"],
    arrayKey: "views",
  },
  {
    operation: "charts_list",
    description: "拉取仪表盘图表列表（L0 只读），支持 limit 与 cursor 分页。",
    doc: true,
    properties: {
      sheet_title: { type: "string", description: "仪表盘子表名称" },
      limit: { type: "integer", minimum: 1, maximum: 1000, description: "分页条数" },
      cursor: { type: "string", description: "上一次响应的 next_cursor" },
    },
    required: ["sheet_title"],
  },
  {
    operation: "charts_add",
    description: "新增图表（L1 单写）。charts 结构以官方 chart 定义为准。",
    doc: true,
    properties: {
      sheet_title: { type: "string", description: "仪表盘子表名称" },
      charts: { type: "array", items: { type: "object" }, description: "图表定义列表" },
    },
    required: ["sheet_title", "charts"],
    arrayKey: "charts",
  },
  {
    operation: "charts_update",
    description: "更新图表配置（L1 单写）。必须带全量属性，官方不支持局部合并。",
    doc: true,
    properties: {
      sheet_title: { type: "string", description: "仪表盘子表名称" },
      charts: { type: "array", items: { type: "object" }, description: "图表定义列表，需带 id" },
    },
    required: ["sheet_title", "charts"],
    arrayKey: "charts",
  },
  {
    operation: "charts_delete",
    description: "删除图表（L1 单写）。charts 每项仅需 id。",
    doc: true,
    properties: {
      sheet_title: { type: "string", description: "仪表盘子表名称" },
      charts: {
        type: "array",
        items: { type: "object", properties: { id: { type: "string" } }, required: ["id"] },
        description: "待删除图表",
      },
    },
    required: ["sheet_title", "charts"],
    arrayKey: "charts",
  },
  {
    operation: "import_submit",
    description:
      "提交「文件导入为智能表格」异步任务（L1 单写）。media_id 需先通过 app-message 的 upload_media 动作或上游接口获得。",
    doc: false,
    properties: {
      name: { type: "string", description: "文件名（含后缀），用于判断类型" },
      media_id: { type: "string", description: "已上传文件的 media_id" },
      passwd: { type: "string", description: "加密 office 文件的密码" },
    },
    required: ["name", "media_id"],
  },
  {
    operation: "import_query",
    description: "查询导入任务状态与结果（L0 只读）。task_status：processing/succ/fail。",
    doc: false,
    properties: { task_id: { type: "string", description: "提交导入时返回的 task_id" } },
    required: ["task_id"],
  },
  {
    operation: "records_query_submit",
    description:
      "提交 SQL 只读查询任务（L0 只读）。sql 仅允许 SELECT，可传多条；字段名与子表名用反引号包裹。",
    doc: true,
    properties: {
      sql: {
        type: "array",
        items: { type: "string" },
        minItems: 1,
        description: "一条或多条只读 SELECT 语句",
      },
    },
    required: ["sql"],
  },
  {
    operation: "records_query_query",
    description: "查询 SQL 查询任务的结果（L0 只读）。",
    doc: false,
    properties: { task_id: { type: "string", description: "提交查询时返回的 task_id" } },
    required: ["task_id"],
  },
  {
    operation: "files_upload",
    description: "上传文件到智能表格（L1 单写），返回可写入附件字段的 URL。",
    doc: true,
    properties: {
      file_name: { type: "string", description: "文件名（含后缀）" },
      content_base64: { type: "string", description: "文件内容 Base64" },
    },
    required: ["file_name", "content_base64"],
  },
  {
    operation: "images_upload",
    description: "上传图片到智能表格（L1 单写），返回可写入图片字段的 URL。",
    doc: true,
    properties: {
      file_name: { type: "string", description: "图片文件名（含后缀）" },
      content_base64: { type: "string", description: "图片内容 Base64" },
    },
    required: ["file_name", "content_base64"],
  },
];

function docToolBridges(deps: ToolDeps): DocToolBridges {
  const smartSheetDeps = {
    config: deps.config,
    store: deps.store,
    smartSheet: deps.smartSheet,
    robotSmartSheet: deps.robotSmartSheet,
  };
  return {
    querySmartSheet: (input, ctx) =>
      querySmartSheet(smartSheetDeps, ctx.auth, input as QuerySmartSheetInput),
    upsertSmartSheet: (input, ctx) =>
      upsertSmartSheet(smartSheetDeps, ctx.auth, input as UpsertSmartSheetInput),
    describeSmartSheet: (input, ctx) =>
      describeSmartSheet(smartSheetDeps, ctx.auth, input as DescribeSmartSheetInput),
    batchUpsertSmartSheet: (input, ctx) =>
      createBatchUpsertAction(
        { ...smartSheetDeps, client: deps.client },
        ctx.auth,
        input as never,
      ),
  };
}

function kfToolBridges(deps: ToolDeps): KfBridges {
  return {
    listAccounts: (payload, ctx) =>
      listKfAccounts(deps, ctx.auth, { limit: payload.limit, offset: payload.offset }),
    getState: (payload, ctx) =>
      getKfState(deps, ctx.auth, {
        openKfId: payload.open_kf_id,
        externalUserId: payload.external_user_id,
      }),
    sendText: (payload, ctx) =>
      sendKfText(deps, ctx.auth, {
        openKfId: payload.open_kf_id,
        externalUserId: payload.external_user_id,
        text: payload.text,
        idempotencyKey: payload.idempotency_key,
      }),
    sendMedia: (payload, ctx) =>
      sendKfMedia(deps, ctx.auth, {
        openKfId: payload.open_kf_id,
        externalUserId: payload.external_user_id,
        mediaId: payload.media_id,
        mediaType: payload.media_type,
        title: payload.title,
        description: payload.description,
        idempotencyKey: payload.idempotency_key,
      }),
    handoff: (payload, ctx) =>
      handoffKf(deps, ctx.auth, {
        openKfId: payload.open_kf_id,
        externalUserId: payload.external_user_id,
        servicerUserId: payload.servicer_user_id,
      }),
  };
}

function messageToolBridges(deps: ToolDeps): MessageBridges {
  return {
    send: (payload, ctx) =>
      sendConversationMessage(deps, ctx.auth, {
        conversationKey: String(payload.conversation_key ?? ""),
        text: String(payload.text ?? ""),
        markdown: payload.markdown === true,
        idempotencyKey: payload.idempotency_key
          ? String(payload.idempotency_key)
          : undefined,
      }),
    reply: (payload, ctx) =>
      replyToConversation(deps, ctx.auth, {
        conversationKey: payload.conversation_key,
        text: payload.text,
        channel: payload.channel,
        idempotencyKey: payload.idempotency_key,
      }),
    sendToUser: (payload, ctx) =>
      sendToTarget(deps, ctx.auth, {
        userId: payload.user_id,
        text: payload.text,
        markdown: payload.markdown,
        channel: payload.channel,
        idempotencyKey: payload.idempotency_key,
        clientMessageId: payload.client_message_id,
        origin: payload.origin,
        causationId: payload.causation_id,
        preflight: payload.preflight,
        hop: payload.hop,
      }),
    sendToChat: (payload, ctx) =>
      sendToTarget(deps, ctx.auth, {
        chatId: payload.chat_id,
        groupName: payload.group_name,
        text: payload.text,
        markdown: payload.markdown,
        channel: payload.channel,
        idempotencyKey: payload.idempotency_key,
        clientMessageId: payload.client_message_id,
        origin: payload.origin,
        causationId: payload.causation_id,
        preflight: payload.preflight,
        hop: payload.hop,
      }),
    reachabilityCheck: async (payload, ctx) =>
      checkReachability(deps, ctx.auth, {
        channel: payload.channel,
        userIds: payload.user_ids,
        groupNames: payload.group_names,
      }),
    sendMedia: (payload, ctx) =>
      sendConversationMessage(deps, ctx.auth, {
        conversationKey: String(payload.conversation_key ?? ""),
        mediaId: String(payload.media_id ?? ""),
        mediaType: normalizeMediaType(payload.media_type),
        idempotencyKey: payload.idempotency_key
          ? String(payload.idempotency_key)
          : undefined,
      }),
    sendCard: (payload, ctx) =>
      sendCardMessage(deps, ctx.auth, {
        conversationKey: String(payload.conversation_key ?? ""),
        templateCard: asRecord(payload.template_card),
        idempotencyKey: payload.idempotency_key
          ? String(payload.idempotency_key)
          : undefined,
      }),
    uploadMedia: (payload, ctx) =>
      uploadMedia(deps, ctx.auth, {
        mediaType: String(payload.media_type ?? ""),
        fileName: String(payload.file_name ?? ""),
        contentBase64: String(payload.content_base64 ?? ""),
      }),
    push: (payload, ctx) =>
      createMessagePushAction(deps, ctx.auth, {
        users: payload.users,
        departments: payload.departments,
        tags: payload.tags,
        chatIds: payload.chat_ids,
        text: payload.text,
        markdown: payload.markdown,
        idempotencyKey: payload.idempotency_key,
      }),
    botSend: (payload, ctx) =>
      sendBotMessage(deps, ctx.auth, {
        chatType: payload.chat_type,
        chatId: payload.chat_id,
        text: payload.text,
        card: payload.card,
        markdown: payload.markdown,
        idempotencyKey: payload.idempotency_key,
      }),
    botSendMedia: (payload, ctx) =>
      sendBotMedia(deps, ctx.auth, {
        chatType: payload.chat_type,
        chatId: payload.chat_id,
        mediaType: payload.media_type,
        fileName: payload.file_name,
        contentBase64: payload.content_base64,
        title: payload.title,
        description: payload.description,
        idempotencyKey: payload.idempotency_key,
      }),
  };
}

function platformToolBridges(deps: ToolDeps): PlatformBridges {
  return {
    resolve: (payload, ctx) =>
      resolveResourceTool(deps, ctx.auth, {
        docId: payload.doc_id ?? payload.docid,
        docUrl: payload.doc_url,
        keyword: payload.keyword,
        title: payload.title,
        aliasType: payload.alias_type,
        aliasName: payload.alias_name,
        type: payload.type,
        plane: payload.plane,
        limit: payload.limit,
      }),
    resourceList: async (payload, ctx) =>
      listAppResourcesView(
        deps,
        ctx.auth,
        {
          plane: payload.plane,
          type: payload.type,
          parentId: payload.parent_id ?? payload.parentId,
          keyword: payload.keyword,
          caller: payload.caller,
          limit: payload.limit,
          offset: payload.offset,
        },
        { shared: deps.config.resourceLedgerShared !== false },
      ),
    conversationsList: (payload, ctx) =>
      listConversations(deps, ctx.auth, {
        kind: payload.kind,
        channel: payload.channel,
        keyword: payload.keyword,
        limit: payload.limit,
        offset: payload.offset,
      }),
    aliasSet: async (payload, ctx) =>
      setConversationAlias(deps, ctx.auth, {
        aliasType: payload.alias_type,
        externalId: payload.external_id,
        displayName: payload.display_name,
      }),
    aliasList: async (payload, ctx) =>
      listConversationAliasesView(deps, ctx.auth, {
        aliasType: payload.alias_type,
        limit: payload.limit,
      }),
    aliasDelete: async (payload, ctx) =>
      deleteConversationAlias(deps, ctx.auth, String(payload.id ?? "").trim()),
    actionList: async (payload, ctx) =>
      listPendingActionsView(deps, ctx.auth, {
        status: payload.status,
        limit: payload.limit,
      }),
    actionMine: async (payload, ctx) =>
      listMyPendingActionsView(deps, ctx.auth, {
        status: payload.status,
        limit: payload.limit,
      }),
    actionMineStatus: async (payload, ctx) =>
      getMyPendingActionView(deps, ctx.auth, String(payload.action_id ?? "").trim()),
    actionConfirm: async (payload, ctx) =>
      confirmPendingAction(deps, ctx.auth, String(payload.action_id ?? "").trim()),
    actionCancel: async (payload, ctx) =>
      cancelPendingAction(deps, ctx.auth, String(payload.action_id ?? "").trim()),
    capabilityGet: async (_payload, ctx) => getCapabilities(deps, ctx.auth),
  };
}

export function createTools(deps: ToolDeps): ToolDefinition[] {
  return [
    ...createDocCategoryTools(
      {
        config: deps.config,
        store: deps.store,
        ...(deps.wedocApp ? { wedocApp: deps.wedocApp } : {}),
        ...(deps.doc ? { doc: deps.doc } : {}),
        ...(deps.robotSmartSheet ? { robotSmartSheet: deps.robotSmartSheet } : {}),
      },
      docToolBridges(deps),
    ),
    ...createEmailCategoryTools({
      store: deps.store,
      ...(deps.emailApp ? { emailApp: deps.emailApp } : {}),
    }),
    ...createBotEmailCategoryTools({
      store: deps.store,
      ...(deps.botMail ? { botMail: deps.botMail } : {}),
    }),
    ...createBotScheduleCategoryTools({
      store: deps.store,
      ...(deps.botSchedule ? { botSchedule: deps.botSchedule } : {}),
    }),
    ...createScheduleCategoryTools({
      store: deps.store,
      ...(deps.scheduleApp ? { scheduleApp: deps.scheduleApp } : {}),
      ...(deps.config.defaultCalId ? { defaultCalId: deps.config.defaultCalId } : {}),
    }),
    ...createMeetingCategoryTools({
      store: deps.store,
      ...(deps.meetingApp ? { meetingApp: deps.meetingApp } : {}),
      ...(deps.botMeeting ? { botMeeting: deps.botMeeting } : {}),
      ...(deps.config.defaultMeetingAdminUserid
        ? { defaultAdminUserid: deps.config.defaultMeetingAdminUserid }
        : {}),
    }),
    ...createMeetingRoomCategoryTools({
      store: deps.store,
      ...(deps.meetingroomApp ? { meetingroomApp: deps.meetingroomApp } : {}),
    }),
    ...createContactsCategoryTools({
      store: deps.store,
      ...(deps.contactsApp ? { contactsApp: deps.contactsApp } : {}),
    }),
    ...createKfCategoryTools(
      { store: deps.store, ...(deps.kf ? { kf: deps.kf } : {}) },
      kfToolBridges(deps),
    ),
    ...createTodoCategoryTools({
      store: deps.store,
      ...(deps.todoApp ? { todoApp: deps.todoApp } : {}),
    }),
    ...createApprovalCategoryTools({
      store: deps.store,
      ...(deps.approvalApp ? { approvalApp: deps.approvalApp } : {}),
    }),
    ...createCheckinCategoryTools({
      store: deps.store,
      ...(deps.checkinApp ? { checkinApp: deps.checkinApp } : {}),
    }),
    ...createReportCategoryTools({
      store: deps.store,
      ...(deps.reportApp ? { reportApp: deps.reportApp } : {}),
    }),
    ...createHrCategoryTools({
      store: deps.store,
      ...(deps.hrApp ? { hrApp: deps.hrApp } : {}),
    }),
    ...createBotTodoCategoryTools({
      store: deps.store,
      ...(deps.botTodo ? { botTodo: deps.botTodo } : {}),
    }),
    ...createBotMeetingCategoryTools({
      store: deps.store,
      ...(deps.botMeeting ? { botMeeting: deps.botMeeting } : {}),
    }),
    ...createBotContactsCategoryTools({
      store: deps.store,
      ...(deps.botContact ? { botContact: deps.botContact } : {}),
    }),
    ...createMessageCategoryTools(messageToolBridges(deps)),
    ...createPlatformCategoryTools(platformToolBridges(deps)),
    ...(deps.setup ? createSetupTools(deps.setup) : []),
  ];
}
