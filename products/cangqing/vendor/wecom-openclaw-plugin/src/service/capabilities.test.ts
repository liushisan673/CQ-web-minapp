import { describe, expect, test } from "vitest";
import type { AuthContext } from "./auth.js";
import { buildCapabilitiesReport } from "./capabilities.js";
import type { ServiceConfig } from "./config.js";
import { ALL_SCOPES } from "./scopes.js";

function makeConfig(overrides: Partial<ServiceConfig> = {}): ServiceConfig {
  return {
    enabled: true,
    host: "127.0.0.1",
    port: 0,
    dbPath: ":memory:",
    callbackPath: "/wecom/callback",
    tenantId: "tenant_1",
    corpId: "ww_test_corp",
    agentId: 1000002,
    appSecret: "app_secret",
    callbackToken: "token",
    encodingAESKey: "a".repeat(43),
    dedupeTtlHours: 72,
    callbackMaxSkewSeconds: 300,
    maxInboundPerMinute: 30,
    subscriptionMaxAttempts: 5,
    subscriptionTimeoutMs: 2000,
    allowInsecureSubscriptions: true,
    callers: [],
    mcpStdioCaller: "local",
    ...overrides,
  };
}

function authWith(scopes: string[]): AuthContext {
  return { callerId: "ai-platform", scopes, requestId: "req_cap" };
}

describe("capabilities report", () => {
  test("全部能力配置齐全时各通道可用", () => {
    const config = makeConfig({
      botId: "bot_1",
      botSecret: "bot_secret",
      botMode: "ws",
      kfSecret: "kf_secret",
      kfCallbackToken: "kf_token",
      kfEncodingAESKey: "e".repeat(43),
      docRobotApiKey: "doc_key",
      confirmApprovers: ["approver1"],
      pendingActionTtlSeconds: 600,
    });
    const report = buildCapabilitiesReport(
      config,
      authWith([
        "message.send",
        "message.push",
        "media.read",
        "media.write",
        "directory.read",
        "directory.write",
        "smartsheet.read",
        "smartsheet.write",
        "doc.read",
        "doc.write",
        "email.read",
        "email.write",
        "schedule.read",
        "schedule.write",
        "meeting.read",
        "meeting.write",
        "meetingroom.read",
        "meetingroom.write",
        "todo.read",
        "todo.write",
        "approval.read",
        "approval.write",
        "checkin.read",
        "checkin.write",
        "report.read",
        "hr.read",
        "hr.write",
        "kf.manage",
        "admin.manage",
        "action.read",
        "audit.read",
        "identity.act_as",
      ]),
    );

    expect(report.schema_version).toBe(1);
    expect(report.service).toMatchObject({ enabled: true, tenant_id: "tenant_1" });
    expect(report.channels.app).toMatchObject({ available: true, inbound: true, allowed: true });
    expect(report.channels.wecom_bot).toMatchObject({
      available: true,
      inbound: true,
      outbound: true,
      mode: "ws",
    });
    expect(report.channels.wecom_kf).toMatchObject({ available: true, inbound: true });
    expect(report.channels.directory.available).toBe(true);
    expect(report.channels.contacts).toMatchObject({
      available: true,
      outbound: true,
      allowed: true,
    });
    expect(report.channels.smartsheet.available).toBe(true);
    expect(report.channels.doc).toMatchObject({ available: true, link_parsing: true });
    expect(report.channels.email).toMatchObject({ available: true, outbound: true, allowed: true });
    expect(report.channels.bot_email).toMatchObject({ available: true, outbound: true });
    expect(report.channels.schedule).toMatchObject({ available: true, outbound: true, allowed: true });
    expect(report.channels.meeting).toMatchObject({ available: true, outbound: true, allowed: true });
    expect(report.channels.meetingroom).toMatchObject({
      available: true,
      outbound: true,
      allowed: true,
    });
    expect(report.channels.todo).toMatchObject({ available: true, outbound: true, allowed: true });
    expect(report.channels.approval).toMatchObject({
      available: true,
      outbound: true,
      allowed: true,
    });
    expect(report.channels.checkin).toMatchObject({
      available: true,
      outbound: true,
      allowed: true,
    });
    expect(report.channels.report).toMatchObject({
      available: true,
      outbound: true,
      allowed: true,
    });
    expect(report.channels.hr).toMatchObject({
      available: true,
      outbound: true,
      allowed: true,
    });
    expect(report.channels.bot_todo).toMatchObject({ available: true, outbound: true, allowed: true });
    expect(report.channels.bot_meeting).toMatchObject({ available: true, outbound: true, allowed: true });
    expect(report.channels.bot_schedule).toMatchObject({
      available: true,
      outbound: true,
      allowed: true,
    });
    expect(report.capabilities.every((item) => item.available && item.allowed)).toBe(true);
    // 新增能力时必须同步维护 scopes.ts，避免 "*" 漏授权
    expect(
      report.capabilities.every((item) => (ALL_SCOPES as readonly string[]).includes(item.scope)),
    ).toBe(true);
    expect(report.confirmation).toMatchObject({
      approvers_configured: true,
      approver_count: 1,
      ttl_seconds: 600,
    });
  });

  test("未配置的通道给出原因，且 scope 匹配单独返回", () => {
    const report = buildCapabilitiesReport(
      makeConfig(),
      authWith(["message.send", "directory.read"]),
    );

    expect(report.channels.app.available).toBe(true);
    expect(report.channels.wecom_bot.available).toBe(false);
    expect(report.channels.wecom_bot.reason).toContain("WECOM_BOT_ID");
    expect(report.channels.doc.available).toBe(true);
    expect(report.channels.doc.reason).toBeUndefined();
    expect(report.channels.email.available).toBe(true);
    const emailWrite = report.capabilities.find((item) => item.name === "email.write")!;
    expect(emailWrite).toMatchObject({ allowed: false, available: true });
    expect(report.channels.schedule.available).toBe(true);
    expect(report.channels.meeting.available).toBe(true);
    expect(report.channels.meetingroom.available).toBe(true);
    expect(report.channels.todo.available).toBe(true);
    expect(report.channels.bot_todo.available).toBe(false);
    expect(report.channels.bot_todo.reason).toContain("WECOM_BOT_TODO_APIKEY");
    expect(report.channels.bot_meeting.available).toBe(false);
    expect(report.channels.bot_meeting.reason).toContain("WECOM_BOT_MEETING_APIKEY");
    expect(report.channels.bot_schedule.available).toBe(false);
    expect(report.channels.bot_schedule.reason).toContain("WECOM_BOT_SCHEDULE_APIKEY");
    const scheduleWrite = report.capabilities.find((item) => item.name === "schedule.write")!;
    expect(scheduleWrite).toMatchObject({ allowed: false, available: true });
    expect(report.channels.wecom_kf.reason).toContain("WECOM_KF_SECRET");

    const messageSend = report.capabilities.find((item) => item.name === "message.send")!;
    expect(messageSend).toMatchObject({ allowed: true, available: true });
    const docRead = report.capabilities.find((item) => item.name === "doc.read")!;
    expect(docRead).toMatchObject({ allowed: false, available: true });
    const admin = report.capabilities.find((item) => item.name === "admin.manage")!;
    expect(admin).toMatchObject({ allowed: false, available: true });
    expect(report.confirmation.approvers_configured).toBe(false);
  });

  test("缺少自建应用与机器人凭据时文档通道不可用", () => {
    const report = buildCapabilitiesReport(
      makeConfig({ corpId: "", appSecret: "" }),
      authWith([]),
    );
    expect(report.channels.doc.available).toBe(false);
    expect(report.channels.doc.reason).toContain("WECOM_DOC_ROBOT_APIKEY");
  });

  test("客服已配置 secret 但未配置回调时只能出站", () => {
    const report = buildCapabilitiesReport(
      makeConfig({ kfSecret: "kf_secret" }),
      authWith(["kf.manage"]),
    );
    expect(report.channels.wecom_kf).toMatchObject({
      available: true,
      outbound: true,
      inbound: false,
      allowed: true,
    });
  });

  test("服务关闭时企微通道不可用，治理能力仍可用", () => {
    const report = buildCapabilitiesReport(
      makeConfig({ enabled: false }),
      authWith(["message.send", "admin.manage"]),
    );
    expect(report.service.enabled).toBe(false);
    expect(report.channels.app).toMatchObject({
      available: false,
      reason: "WECOM_ENABLED=false",
    });
    expect(report.capabilities.find((item) => item.name === "message.send")?.available).toBe(false);
    expect(report.capabilities.find((item) => item.name === "admin.manage")?.available).toBe(true);
  });
});
