import { describe, expect, test, vi } from "vitest";
import { BotInboundIngestor } from "./bot-inbound.js";
import type { BotWsEventSource } from "./bot-ws-inbound.js";
import { WsBotInbound } from "./bot-ws-inbound.js";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { Store } from "./store.js";

const CORP_ID = "ww_bot_ws_corp";
const BOT_ID = "aibot_ws_001";

function makeConfig(overrides: Partial<ServiceConfig> = {}): ServiceConfig {
  return {
    enabled: true,
    host: "127.0.0.1",
    port: 0,
    dbPath: ":memory:",
    callbackPath: "/wecom/callback",
    tenantId: "tenant_1",
    corpId: CORP_ID,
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
    botMode: "ws",
    botId: BOT_ID,
    botSecret: "bot_secret",
    ...overrides,
  };
}

/** 桩 WS：记录监听器，可手动触发帧 */
function fakeSource() {
  const handlers = new Map<string, ((...args: unknown[]) => void)[]>();
  const connect = vi.fn();
  const disconnect = vi.fn();
  const source: BotWsEventSource = {
    isConnected: false,
    connect,
    disconnect,
    on(event, listener) {
      const list = handlers.get(event) ?? [];
      list.push(listener);
      handlers.set(event, list);
      return source;
    },
  };
  function emit(event: string, payload: unknown) {
    for (const handler of handlers.get(event) ?? []) handler(payload);
  }
  return { source, emit, connect, disconnect };
}

function textFrame(msgId: string, from = "zhangsan", overrides: Record<string, unknown> = {}) {
  return {
    cmd: "aibot_msg_callback",
    headers: { req_id: `req_${msgId}` },
    body: {
      msgtype: "text",
      msgid: msgId,
      aibotid: BOT_ID,
      chattype: "single",
      from: { userid: from },
      text: { content: "你好" },
      ...overrides,
    },
  };
}

function setup(overrides: Partial<ServiceConfig> = {}) {
  const config = makeConfig(overrides);
  const store = new Store(openDatabase(":memory:"));
  const ingestor = new BotInboundIngestor(config, store);
  const fake = fakeSource();
  const inbound = new WsBotInbound({ source: fake.source, ingestor });
  return { config, store, ingestor, inbound, ...fake };
}

describe("智能机器人 WS 长连接入站", () => {
  test("已绑定用户的消息入队，并建立连接", () => {
    const { store, inbound, emit, connect } = setup();
    store.createBinding("zhangsan", "user_1");

    inbound.start();
    expect(connect).toHaveBeenCalledTimes(1);
    emit("message", textFrame("MSG_1"));

    expect(store.stats().inbound).toEqual({ PENDING: 1 });
    const conversation = store.getConversation(`wecom:${CORP_ID}:user:zhangsan`);
    expect(conversation?.external_user_id).toBe("zhangsan");
  });

  test("未绑定用户被拒绝", () => {
    const { store, inbound, emit } = setup();
    inbound.start();
    emit("message", textFrame("MSG_2", "lisi"));

    expect(store.stats().inbound).toEqual({ REJECTED: 1 });
    const actions = store.listAudit({ limit: 20 }).map((row) => row.action);
    expect(actions).toContain("BOT_IDENTITY_UNBOUND");
  });

  test("重复 msgid 只入队一次", () => {
    const { store, inbound, emit } = setup();
    store.createBinding("zhangsan", "user_1");
    inbound.start();

    emit("message", textFrame("MSG_3"));
    emit("message", textFrame("MSG_3"));
    emit("message", textFrame("MSG_3"));

    expect(store.stats().inbound).toEqual({ PENDING: 1 });
    const actions = store.listAudit({ limit: 20 }).map((row) => row.action);
    expect(actions).toContain("BOT_MESSAGE_DUPLICATE");
  });

  test("群聊帧使用 chat 会话键", () => {
    const { store, inbound, emit } = setup();
    store.createBinding("zhangsan", "user_1");
    inbound.start();

    emit(
      "message",
      textFrame("MSG_4", "zhangsan", { chattype: "group", chatid: "chat_001" }),
    );

    expect(store.getConversation(`wecom:${CORP_ID}:chat:chat_001`)).toBeTruthy();
    expect(store.stats().inbound).toEqual({ PENDING: 1 });
  });

  test("事件帧补 msgtype=event，模板卡片点击入队", () => {
    const { store, inbound, emit } = setup();
    store.createBinding("zhangsan", "user_1");
    inbound.start();

    emit("event", {
      cmd: "aibot_msg_callback",
      headers: { req_id: "req_card" },
      body: {
        msgid: "CARD_1",
        aibotid: BOT_ID,
        chattype: "single",
        from: { userid: "zhangsan" },
        event: {
          eventtype: "template_card_event",
          template_card_event: { task_id: "task_1", card_type: "button_interaction" },
        },
      },
    });

    expect(store.stats().inbound).toEqual({ PENDING: 1 });
    const actions = store.listAudit({ limit: 20 }).map((row) => row.action);
    expect(actions).toContain("BOT_MESSAGE_RECEIVED");
  });

  test("非对象帧被忽略且不抛错", () => {
    const { store, inbound, emit } = setup();
    inbound.start();

    emit("message", undefined);
    emit("message", { headers: {} });

    expect(store.stats().inbound).toEqual({});
  });

  test("start 幂等，stop 断开连接", () => {
    const { inbound, connect, disconnect } = setup();
    inbound.start();
    inbound.start();
    expect(connect).toHaveBeenCalledTimes(1);
    inbound.stop();
    expect(disconnect).toHaveBeenCalledTimes(1);
  });
});
