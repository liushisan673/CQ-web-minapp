import { describe, expect, test } from "vitest";
import type { ServiceConfig } from "./config.js";
import { evaluateInboundPolicy, stripGroupMention } from "./policy.js";

function config(overrides: Partial<ServiceConfig> = {}): ServiceConfig {
  return {
    enabled: true,
    host: "127.0.0.1",
    port: 0,
    dbPath: ":memory:",
    callbackPath: "/wecom/callback",
    tenantId: "tenant_1",
    corpId: "ww_test",
    agentId: 1,
    appSecret: "secret",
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
    dmPolicy: "open",
    allowFrom: [],
    groupPolicy: "open",
    groupAllowFrom: [],
    groupSenderAllowFrom: {},
    ...overrides,
  };
}

describe("inbound policy", () => {
  test("默认 open：单聊与群聊都放行", () => {
    expect(evaluateInboundPolicy(config(), { externalUserId: "u1" }).allowed).toBe(true);
    expect(
      evaluateInboundPolicy(config(), { externalUserId: "u1", externalChatId: "chat1" }).allowed,
    ).toBe(true);
  });

  test("单聊 disabled 拒绝", () => {
    const decision = evaluateInboundPolicy(config({ dmPolicy: "disabled" }), {
      externalUserId: "u1",
    });
    expect(decision).toEqual({ allowed: false, reason: "dm_disabled" });
  });

  test("单聊 allowlist 只放行名单内用户", () => {
    const cfg = config({ dmPolicy: "allowlist", allowFrom: ["u1"] });
    expect(evaluateInboundPolicy(cfg, { externalUserId: "u1" }).allowed).toBe(true);
    expect(evaluateInboundPolicy(cfg, { externalUserId: "u2" })).toEqual({
      allowed: false,
      reason: "dm_not_allowed",
    });
  });

  test("群聊 allowlist 与群内发送者白名单叠加", () => {
    const cfg = config({
      groupPolicy: "allowlist",
      groupAllowFrom: ["chat1"],
      groupSenderAllowFrom: { chat1: ["u1"] },
    });
    expect(evaluateInboundPolicy(cfg, { externalUserId: "u1", externalChatId: "chat1" }).allowed).toBe(true);
    expect(evaluateInboundPolicy(cfg, { externalUserId: "u2", externalChatId: "chat1" })).toEqual({
      allowed: false,
      reason: "group_sender_not_allowed",
    });
    expect(evaluateInboundPolicy(cfg, { externalUserId: "u1", externalChatId: "chat2" })).toEqual({
      allowed: false,
      reason: "group_not_allowed",
    });
  });

  test("群聊 disabled 拒绝", () => {
    expect(
      evaluateInboundPolicy(config({ groupPolicy: "disabled" }), {
        externalUserId: "u1",
        externalChatId: "chat1",
      }),
    ).toEqual({ allowed: false, reason: "group_disabled" });
  });

  test("群聊只剥离开头 mention", () => {
    expect(stripGroupMention("@企微助手 帮我查一下")).toBe("帮我查一下");
    expect(stripGroupMention("@企微助手@另一个 你好")).toBe("你好");
    expect(stripGroupMention("正文里的 @某人 保留")).toBe("正文里的 @某人 保留");
  });
});
