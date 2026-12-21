import { describe, expect, test } from "vitest";
import type { BotClient } from "./bot.js";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { Store } from "./store.js";
import { sendUnboundNotice } from "./unbound-notice.js";
import type { WeComClient } from "./wecom-client.js";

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
    unboundNotice: "dm",
    unboundNoticeIntervalSeconds: 3600,
    ...overrides,
  };
}

function setup(overrides: Partial<ServiceConfig> = {}) {
  const config = makeConfig(overrides);
  const store = new Store(openDatabase(":memory:"));
  const appCalls: unknown[] = [];
  const botCalls: unknown[] = [];
  const client = {
    sendMessage: async (params: unknown) => {
      appCalls.push(params);
      return { chunks: 1 };
    },
  } as unknown as WeComClient;
  const bot = {
    sendMessage: async (params: unknown) => {
      botCalls.push(params);
      return { reqId: "req_1" };
    },
  } as unknown as BotClient;
  return { config, store, client, bot, appCalls, botCalls };
}

describe("unbound notice", () => {
  test("单聊回执只发一次，后续消息被频控跳过", async () => {
    const { config, store, client, bot, appCalls } = setup();
    const input = {
      requestId: "req_1",
      channel: "app" as const,
      externalUserId: "zhangsan",
    };

    await expect(sendUnboundNotice({ config, store, client, bot }, input)).resolves.toBe("sent");
    await expect(sendUnboundNotice({ config, store, client, bot }, input)).resolves.toBe("skipped");

    expect(appCalls).toHaveLength(1);
    expect(appCalls[0]).toMatchObject({ toUser: "zhangsan" });
    const audits = store.listAudit({ action: "CHANNEL_UNBOUND_NOTICE", limit: 10 });
    expect(audits).toHaveLength(1);
    expect(audits[0]).toMatchObject({ result: "SUCCESS" });
  });

  test("默认不向群聊回执，all 模式下才发送", async () => {
    const dm = setup();
    await expect(
      sendUnboundNotice(
        { config: dm.config, store: dm.store, client: dm.client, bot: dm.bot },
        { requestId: "req_dm", channel: "app", externalUserId: "zhangsan", externalChatId: "chat_1" },
      ),
    ).resolves.toBe("skipped");
    expect(dm.appCalls).toHaveLength(0);

    const all = setup({ unboundNotice: "all" });
    await expect(
      sendUnboundNotice(
        { config: all.config, store: all.store, client: all.client, bot: all.bot },
        { requestId: "req_all", channel: "app", externalUserId: "zhangsan", externalChatId: "chat_1" },
      ),
    ).resolves.toBe("sent");
    expect(all.appCalls[0]).toMatchObject({ chatId: "chat_1" });
  });

  test("机器人通道走单聊 chat_id=userid", async () => {
    const { config, store, client, bot, botCalls } = setup({ unboundNotice: "all" });
    await expect(
      sendUnboundNotice(
        { config, store, client, bot },
        { requestId: "req_bot", channel: "wecom_bot", externalUserId: "zhangsan" },
      ),
    ).resolves.toBe("sent");
    expect(botCalls[0]).toMatchObject({ chatId: "zhangsan", chatType: "single" });
  });

  test("关闭开关后不回执", async () => {
    const { config, store, client, bot, appCalls } = setup({ unboundNotice: "off" });
    await expect(
      sendUnboundNotice(
        { config, store, client, bot },
        { requestId: "req_off", channel: "app", externalUserId: "zhangsan" },
      ),
    ).resolves.toBe("skipped");
    expect(appCalls).toHaveLength(0);
  });

  test("发送失败返回 failed 并落失败审计", async () => {
    const { config, store, bot } = setup();
    const client = {
      sendMessage: async () => {
        throw new Error("chat not allowed");
      },
    } as unknown as WeComClient;
    await expect(
      sendUnboundNotice(
        { config, store, client, bot },
        { requestId: "req_fail", channel: "app", externalUserId: "zhangsan" },
      ),
    ).resolves.toBe("failed");
    const audits = store.listAudit({ action: "CHANNEL_UNBOUND_NOTICE", limit: 10 });
    expect(audits[0]).toMatchObject({ result: "FAILURE", error_code: "WECOM_API_ERROR" });
  });
});
