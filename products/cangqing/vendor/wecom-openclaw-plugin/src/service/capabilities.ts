import type { AuthContext } from "./auth.js";
import type { ServiceConfig } from "./config.js";
import type { Store } from "./store.js";

/**
 * 能力清单。
 *
 * 外部系统在接入前需要知道：当前服务有没有启用、哪些通道真的可用、自己的
 * 调用方凭据是否具备对应 scope。这里只输出“是否存在 / 是否可用”的布尔与
 * 配置项名称，不回显任何密钥，也不跨租户暴露数据。
 */

export const CAPABILITIES_SCHEMA_VERSION = 1;

export type CapabilityChannelName =
  | "app"
  | "wecom_bot"
  | "wecom_kf"
  | "directory"
  | "contacts"
  | "smartsheet"
  | "doc"
  | "email"
  | "bot_email"
  | "bot_schedule"
  | "bot_todo"
  | "bot_meeting"
  | "bot_contact"
  | "schedule"
  | "meeting"
  | "meetingroom"
  | "todo"
  | "approval"
  | "checkin"
  | "report"
  | "hr";

export type ChannelCapability = {
  available: boolean;
  allowed: boolean;
  scope: string;
  inbound?: boolean;
  outbound?: boolean;
  media?: boolean;
  mode?: string;
  callback_path?: string;
  link_parsing?: boolean;
  reason?: string;
};

export type CapabilityItem = {
  name: string;
  scope: string;
  allowed: boolean;
  available: boolean;
  reason?: string;
};

export type CapabilitiesReport = {
  schema_version: number;
  service: {
    name: string;
    version: string;
    enabled: boolean;
    tenant_id: string;
  };
  caller: {
    id: string;
    scopes: string[];
  };
  channels: Record<CapabilityChannelName, ChannelCapability>;
  capabilities: CapabilityItem[];
  confirmation: {
    approvers_configured: boolean;
    approver_count: number;
    ttl_seconds: number;
  };
};

export function buildCapabilitiesReport(
  config: ServiceConfig,
  auth: AuthContext,
): CapabilitiesReport {
  const scopes = new Set(auth.scopes);
  const allowed = (scope: string) => scopes.has(scope);
  const enabled = config.enabled;

  const appConfigured = Boolean(config.corpId && config.agentId && config.appSecret);
  const appReady = enabled && appConfigured;
  const appInbound = appReady && Boolean(config.callbackToken && config.encodingAESKey);
  const directoryReady = enabled && Boolean(config.corpId && (config.contactsSecret || config.appSecret));
  const smartSheetReady = directoryReady;
  const botConfigured = Boolean(config.botId && config.botSecret);
  const botReady = enabled && botConfigured;
  const botInbound =
    botReady &&
    (config.botMode === "ws" || Boolean(config.botCallbackToken && config.botEncodingAESKey));
  const kfConfigured = Boolean(config.corpId && config.kfSecret);
  const kfReady = enabled && kfConfigured;
  const kfInbound = kfReady && Boolean(config.kfCallbackToken && config.kfEncodingAESKey);
  // 文档能力：自建应用可覆盖官方五类接口，robot-doc 补齐搜索/导入等
  const docReady = enabled && Boolean(config.docRobotApiKey || (config.corpId && config.appSecret));
  // 邮件能力：自建应用凭据即可出站，另需管理员把应用加入「协作-邮件-可调用接口的应用」
  const emailReady = enabled && Boolean(config.corpId && config.appSecret);
  // 机器人邮件：使用机器人 apikey，需在机器人后台授权「邮件」能力
  const botMailReady = enabled && Boolean(config.botMailApiKey || config.docRobotApiKey);
  // 日程能力：自建应用凭据即可出站，另需管理员把应用加入「协作-日程-可调用接口的应用」
  const scheduleReady = enabled && Boolean(config.corpId && config.appSecret);
  // 会议能力：自建应用凭据即可出站，另需管理员把应用加入「协作-会议-API-可调用接口的应用」
  const meetingReady = enabled && Boolean(config.corpId && config.appSecret);
  // 会议室能力：自建应用凭据即可出站，另需加入「应用管理-会议室-可调用接口的应用」
  const meetingroomReady = enabled && Boolean(config.corpId && config.appSecret);
  // 待办能力：自建应用凭据即可出站，但应用可见范围必须包含根部门
  const todoReady = enabled && Boolean(config.corpId && config.appSecret);
  // 审批能力：自建应用凭据即可出站，另需管理员把应用加入「审批-可调用接口的应用」
  const approvalReady = enabled && Boolean(config.corpId && config.appSecret);
  // 打卡能力：自建应用凭据即可出站，另需管理员把应用加入「打卡-可调用接口的应用」
  const checkinReady = enabled && Boolean(config.corpId && config.appSecret);
  // 汇报能力：自建应用凭据即可出站，另需管理员把应用加入「汇报-可调用接口的应用」
  const reportReady = enabled && Boolean(config.corpId && config.appSecret);
  // 人事助手能力：自建应用凭据即可出站，另需管理员把应用加入「人事助手-可调用接口的应用」
  const hrReady = enabled && Boolean(config.corpId && config.appSecret);
  // 机器人日程：使用机器人 apikey，需在机器人后台授权「日程」能力
  const botScheduleReady = enabled && Boolean(config.botScheduleApiKey || config.docRobotApiKey);
  // 机器人待办：使用机器人 apikey，需在机器人后台授权「待办」能力
  const botTodoReady = enabled && Boolean(config.botTodoApiKey || config.docRobotApiKey);
  // 机器人会议：使用机器人 apikey，需在机器人后台授权「会议」能力
  const botMeetingReady = enabled && Boolean(config.botMeetingApiKey || config.docRobotApiKey);
  const botContactReady = enabled && Boolean(config.botContactApiKey || config.docRobotApiKey);

  const disabledReason = "WECOM_ENABLED=false";
  const reasonWhenDisabled = enabled ? undefined : disabledReason;

  const appReason = reasonWhenDisabled ?? (appConfigured ? undefined : "缺少 WECOM_CORP_ID / WECOM_AGENT_ID / WECOM_APP_SECRET");
  const directoryReason =
    reasonWhenDisabled ?? (config.corpId && config.appSecret ? undefined : "缺少 WECOM_CORP_ID / WECOM_APP_SECRET");
  const botReason = reasonWhenDisabled ?? (botConfigured ? undefined : "缺少 WECOM_BOT_ID / WECOM_BOT_SECRET");
  const kfReason = reasonWhenDisabled ?? (kfConfigured ? undefined : "缺少 WECOM_KF_SECRET");
  const docReason =
    reasonWhenDisabled ??
    (config.docRobotApiKey || (config.corpId && config.appSecret)
      ? undefined
      : "缺少 WECOM_CORP_ID / WECOM_APP_SECRET 或 WECOM_DOC_ROBOT_APIKEY");

  const channels: Record<CapabilityChannelName, ChannelCapability> = {
    app: {
      available: appReady,
      allowed: allowed("message.send"),
      scope: "message.send",
      inbound: appInbound,
      outbound: appReady,
      media: appReady,
      callback_path: config.callbackPath,
      ...(appReason ? { reason: appReason } : {}),
    },
    wecom_bot: {
      available: botReady,
      allowed: allowed("message.send"),
      scope: "message.send",
      inbound: botInbound,
      outbound: botReady,
      media: botReady,
      mode: config.botMode ?? "callback",
      callback_path: config.botCallbackPath,
      ...(botReason ? { reason: botReason } : {}),
    },
    wecom_kf: {
      available: kfReady,
      allowed: allowed("kf.manage"),
      scope: "kf.manage",
      inbound: kfInbound,
      outbound: kfReady,
      media: kfReady,
      callback_path: config.kfCallbackPath,
      ...(kfReason ? { reason: kfReason } : {}),
    },
    directory: {
      available: directoryReady,
      allowed: allowed("directory.read"),
      scope: "directory.read",
      ...(directoryReason ? { reason: directoryReason } : {}),
    },
    contacts: {
      available: directoryReady,
      allowed: allowed("directory.read") || allowed("directory.write"),
      scope: "directory.read",
      outbound: directoryReady,
      ...(directoryReason ? { reason: directoryReason } : {}),
    },
    smartsheet: {
      available: smartSheetReady,
      allowed: allowed("smartsheet.read") || allowed("smartsheet.write"),
      scope: "smartsheet.read",
      ...(directoryReason ? { reason: directoryReason } : {}),
    },
    doc: {
      available: docReady,
      allowed: allowed("doc.read"),
      scope: "doc.read",
      link_parsing: true,
      ...(docReason ? { reason: docReason } : {}),
    },
    email: {
      available: emailReady,
      allowed: allowed("email.read") || allowed("email.write"),
      scope: "email.read",
      outbound: emailReady,
      ...(directoryReason ? { reason: directoryReason } : {}),
    },
    bot_email: {
      available: botMailReady,
      allowed: allowed("email.read") || allowed("email.write"),
      scope: "email.read",
      outbound: botMailReady,
      ...(botMailReady
        ? {}
        : {
            reason:
              reasonWhenDisabled ?? "缺少 WECOM_BOT_MAIL_APIKEY 或 WECOM_DOC_ROBOT_APIKEY",
          }),
    },
    schedule: {
      available: scheduleReady,
      allowed: allowed("schedule.read") || allowed("schedule.write"),
      scope: "schedule.read",
      outbound: scheduleReady,
      ...(directoryReason ? { reason: directoryReason } : {}),
    },
    meeting: {
      available: meetingReady,
      allowed: allowed("meeting.read") || allowed("meeting.write"),
      scope: "meeting.read",
      outbound: meetingReady,
      ...(directoryReason ? { reason: directoryReason } : {}),
    },
    meetingroom: {
      available: meetingroomReady,
      allowed: allowed("meetingroom.read") || allowed("meetingroom.write"),
      scope: "meetingroom.read",
      outbound: meetingroomReady,
      ...(directoryReason ? { reason: directoryReason } : {}),
    },
    bot_schedule: {
      available: botScheduleReady,
      allowed: allowed("schedule.read") || allowed("schedule.write"),
      scope: "schedule.read",
      outbound: botScheduleReady,
      ...(botScheduleReady
        ? {}
        : {
            reason:
              reasonWhenDisabled ?? "缺少 WECOM_BOT_SCHEDULE_APIKEY 或 WECOM_DOC_ROBOT_APIKEY",
          }),
    },
    todo: {
      available: todoReady,
      allowed: allowed("todo.read") || allowed("todo.write"),
      scope: "todo.read",
      outbound: todoReady,
      ...(directoryReason ? { reason: directoryReason } : {}),
    },
    approval: {
      available: approvalReady,
      allowed: allowed("approval.read") || allowed("approval.write"),
      scope: "approval.read",
      outbound: approvalReady,
      ...(directoryReason ? { reason: directoryReason } : {}),
    },
    checkin: {
      available: checkinReady,
      allowed: allowed("checkin.read") || allowed("checkin.write"),
      scope: "checkin.read",
      outbound: checkinReady,
      ...(directoryReason ? { reason: directoryReason } : {}),
    },
    report: {
      available: reportReady,
      allowed: allowed("report.read"),
      scope: "report.read",
      outbound: reportReady,
      ...(directoryReason ? { reason: directoryReason } : {}),
    },
    hr: {
      available: hrReady,
      allowed: allowed("hr.read") || allowed("hr.write"),
      scope: "hr.read",
      outbound: hrReady,
      ...(directoryReason ? { reason: directoryReason } : {}),
    },
    bot_todo: {
      available: botTodoReady,
      allowed: allowed("todo.read") || allowed("todo.write"),
      scope: "todo.read",
      outbound: botTodoReady,
      ...(botTodoReady
        ? {}
        : {
            reason: reasonWhenDisabled ?? "缺少 WECOM_BOT_TODO_APIKEY 或 WECOM_DOC_ROBOT_APIKEY",
          }),
    },
    bot_meeting: {
      available: botMeetingReady,
      allowed: allowed("meeting.read") || allowed("meeting.write"),
      scope: "meeting.read",
      outbound: botMeetingReady,
      ...(botMeetingReady
        ? {}
        : {
            reason: reasonWhenDisabled ?? "缺少 WECOM_BOT_MEETING_APIKEY 或 WECOM_DOC_ROBOT_APIKEY",
          }),
    },
    bot_contact: {
      available: botContactReady,
      allowed: allowed("directory.read"),
      scope: "directory.read",
      outbound: botContactReady,
      ...(botContactReady
        ? {}
        : {
            reason: reasonWhenDisabled ?? "缺少 WECOM_BOT_CONTACT_APIKEY 或 WECOM_DOC_ROBOT_APIKEY",
          }),
    },
  };

  const capability = (
    name: string,
    scope: string,
    available: boolean,
    reason?: string,
  ): CapabilityItem => ({
    name,
    scope,
    allowed: allowed(scope),
    available,
    ...(reason ? { reason } : {}),
  });

  const messageAvailable = appReady || botReady;
  const messageReason = messageAvailable
    ? undefined
    : reasonWhenDisabled ?? "应用消息与智能机器人都未配置";

  const todoAvailable = todoReady || botTodoReady;
  const todoReason = todoAvailable
    ? undefined
    : reasonWhenDisabled ??
      "缺少 WECOM_CORP_ID / WECOM_APP_SECRET，或 WECOM_BOT_TODO_APIKEY / WECOM_DOC_ROBOT_APIKEY";

  const capabilities: CapabilityItem[] = [
    capability("message.send", "message.send", messageAvailable, messageReason),
    capability("message.push", "message.push", appReady, appReason),
    capability("media.read", "media.read", appReady, appReason),
    capability("media.write", "media.write", appReady, appReason),
    capability("directory.read", "directory.read", directoryReady, directoryReason),
    capability("directory.write", "directory.write", directoryReady, directoryReason),
    capability("smartsheet.read", "smartsheet.read", smartSheetReady, directoryReason),
    capability("smartsheet.write", "smartsheet.write", smartSheetReady, directoryReason),
    capability("doc.read", "doc.read", docReady, docReason),
    capability("doc.write", "doc.write", docReady, docReason),
    capability("email.read", "email.read", emailReady, directoryReason),
    capability("email.write", "email.write", emailReady, directoryReason),
    capability("schedule.read", "schedule.read", scheduleReady, directoryReason),
    capability("schedule.write", "schedule.write", scheduleReady, directoryReason),
    capability("meeting.read", "meeting.read", meetingReady, directoryReason),
    capability("meeting.write", "meeting.write", meetingReady, directoryReason),
    capability("meetingroom.read", "meetingroom.read", meetingroomReady, directoryReason),
    capability("meetingroom.write", "meetingroom.write", meetingroomReady, directoryReason),
    capability("todo.read", "todo.read", todoAvailable, todoReason),
    capability("todo.write", "todo.write", todoAvailable, todoReason),
    capability("approval.read", "approval.read", approvalReady, directoryReason),
    capability("approval.write", "approval.write", approvalReady, directoryReason),
    capability("checkin.read", "checkin.read", checkinReady, directoryReason),
    capability("checkin.write", "checkin.write", checkinReady, directoryReason),
    capability("report.read", "report.read", reportReady, directoryReason),
    capability("hr.read", "hr.read", hrReady, directoryReason),
    capability("hr.write", "hr.write", hrReady, directoryReason),
    capability("kf.manage", "kf.manage", kfReady, kfReason),
    // 治理能力不依赖企微开关，只要服务进程在就可用
    capability("admin.manage", "admin.manage", true),
    capability("action.read", "action.read", true),
    capability("audit.read", "audit.read", true),
    capability("identity.act_as", "identity.act_as", true),
  ];

  const approvers = config.confirmApprovers ?? [];

  return {
    schema_version: CAPABILITIES_SCHEMA_VERSION,
    service: {
      name: "wecom-capability-service",
      version: "0.1.0",
      enabled,
      tenant_id: config.tenantId,
    },
    caller: {
      id: auth.callerId,
      scopes: [...auth.scopes],
    },
    channels,
    capabilities,
    confirmation: {
      approvers_configured: approvers.length > 0,
      approver_count: approvers.length,
      ttl_seconds: config.pendingActionTtlSeconds ?? 900,
    },
  };
}

export function getCapabilities(
  deps: { config: ServiceConfig; store: Store },
  auth: AuthContext,
): CapabilitiesReport {
  const report = buildCapabilitiesReport(deps.config, auth);
  deps.store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: "CAPABILITIES_QUERY",
    resource: null,
    decision: "ALLOW",
    result: "SUCCESS",
    detail: {
      available_channels: (Object.entries(report.channels) as [string, ChannelCapability][])
        .filter(([, value]) => value.available)
        .map(([name]) => name),
    },
  });
  return report;
}
