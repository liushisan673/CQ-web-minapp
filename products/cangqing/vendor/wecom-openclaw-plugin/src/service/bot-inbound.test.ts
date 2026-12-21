import { WecomCrypto } from "@wecom/aibot-node-sdk";
import { describe, expect, test } from "vitest";
import { BotInboundIngestor, type BotInboundOptions } from "./bot-inbound.js";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { Store } from "./store.js";

const CORP_ID = "ww_bot_corp";
const BOT_TOKEN = "bot_callback_token";
const BOT_AES_KEY = "b".repeat(43);
const BOT_ID = "aibot_001";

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
    botCallbackToken: BOT_TOKEN,
    botEncodingAESKey: BOT_AES_KEY,
    ...overrides,
  };
}

function encryptedBotCallback(message: Record<string, unknown>) {
  const wc = new WecomCrypto(BOT_TOKEN, BOT_AES_KEY, CORP_ID);
  const timestamp = String(Math.floor(Date.now() / 1000));
  const nonce = "nonce_bot";
  const { encrypt, signature } = wc.encrypt(JSON.stringify(message), timestamp, nonce);
  const body = JSON.stringify({ encrypt });
  const query = new URLSearchParams({ msg_signature: signature, timestamp, nonce });
  return { body, query, timestamp, nonce };
}

function singleTextMessage(msgId: string, from = "zhangsan", overrides: Record<string, unknown> = {}) {
  return {
    msgtype: "text",
    msgid: msgId,
    aibotid: BOT_ID,
    chattype: "single",
    from: { userid: from },
    text: { content: "帮我查一下本周记录" },
    ...overrides,
  };
}

function setup(overrides: Partial<ServiceConfig> = {}, options: BotInboundOptions = {}) {
  const config = makeConfig(overrides);
  const store = new Store(openDatabase(":memory:"));
  const ingestor = new BotInboundIngestor(config, store, options);
  return { config, store, ingestor };
}

describe("bot 入站回调", () => {
  test("URL 校验返回明文 echostr", () => {
    const { ingestor } = setup();
    const wc = new WecomCrypto(BOT_TOKEN, BOT_AES_KEY, CORP_ID);
    const timestamp = String(Math.floor(Date.now() / 1000));
    const nonce = "nonce_echo";
    const { encrypt, signature } = wc.encrypt("echo-bot", timestamp, nonce);
    const query = new URLSearchParams({ msg_signature: signature, timestamp, nonce, echostr: encrypt });
    const result = ingestor.verifyUrl(query);
    expect(result.status).toBe(200);
    expect(result.body).toBe("echo-bot");
  });

  test("已绑定单聊用户入队 wecom.bot.message.received 事件", () => {
    const { store, ingestor } = setup();
    store.createBinding("zhangsan", "user_1");
    const { body, query } = encryptedBotCallback(singleTextMessage("BOT_MSG_1"));
    const result = ingestor.handleCallback(body, query);

    expect(result.status).toBe(200);
    expect(store.stats().inbound).toEqual({ PENDING: 1 });
    const conversation = store.getConversation(`wecom:${CORP_ID}:user:zhangsan`);
    expect(conversation?.external_user_id).toBe("zhangsan");
    expect(conversation?.channel).toBe("wecom_bot");

    const [job] = store.claimInboundJobs(10, 60_000);
    const payload = JSON.parse(job!.payload) as Record<string, unknown>;
    expect(payload.event_type).toBe("wecom.bot.message.received");
    expect(payload.channel).toBe("wecom_bot");
    expect(payload.aibot_id).toBe(BOT_ID);
    expect(payload.chat_type).toBe("single");
    expect(payload.text).toBe("帮我查一下本周记录");
    expect(payload.external_message_id).toBe("BOT_MSG_1");
    expect(payload.subject_id).toBe("user_1");
  });

  test("auto 模式首次消息自动绑定，payload 带派生 subject_id", () => {
    const { store, ingestor } = setup({ bindingMode: "auto", bindingSubjectTemplate: "{corpId}:{userid}" });
    const { body, query } = encryptedBotCallback(singleTextMessage("BOT_MSG_AUTO"));
    ingestor.handleCallback(body, query);

    expect(store.stats().inbound).toEqual({ PENDING: 1 });
    expect(store.getBinding("zhangsan")?.subject_id).toBe(`${CORP_ID}:zhangsan`);
    const [job] = store.claimInboundJobs(10, 60_000);
    expect((JSON.parse(job!.payload) as Record<string, unknown>).subject_id).toBe(`${CORP_ID}:zhangsan`);
  });

  test("POST 应答为加密 JSON 包装", () => {
    const { store, ingestor } = setup();
    store.createBinding("zhangsan", "user_1");
    const { body, query, timestamp, nonce } = encryptedBotCallback(singleTextMessage("BOT_MSG_2"));
    const result = ingestor.handleCallback(body, query);

    const parsed = JSON.parse(result.body) as { encrypt: string; msgsignature: string; timestamp: string; nonce: string };
    expect(parsed.encrypt).toBeTruthy();
    expect(parsed.msgsignature).toBeTruthy();
    expect(parsed.timestamp).toBe(timestamp);
    expect(parsed.nonce).toBe(nonce);
    const wc = new WecomCrypto(BOT_TOKEN, BOT_AES_KEY, CORP_ID);
    expect(wc.decrypt(parsed.encrypt)).toBe("{}");
  });

  test("重复 msgid 不会重复入队", () => {
    const { store, ingestor } = setup();
    store.createBinding("zhangsan", "user_1");
    const { body, query } = encryptedBotCallback(singleTextMessage("BOT_MSG_3"));
    ingestor.handleCallback(body, query);
    ingestor.handleCallback(body, query);
    expect(store.stats().inbound).toEqual({ PENDING: 1 });
  });

  test("群聊消息使用 chatid 会话键并剥离 @机器人", () => {
    const { store, ingestor } = setup();
    store.createBinding("zhangsan", "user_1");
    const { body, query } = encryptedBotCallback(
      singleTextMessage("BOT_MSG_4", "zhangsan", {
        chattype: "group",
        chatid: "chat_001",
        text: { content: "@企微助手 群里帮忙查一下" },
      }),
    );
    ingestor.handleCallback(body, query);

    expect(store.stats().inbound).toEqual({ PENDING: 1 });
    const conversation = store.getConversation(`wecom:${CORP_ID}:chat:chat_001`);
    expect(conversation?.external_user_id).toBe("zhangsan");
    const [groupJob] = store.claimInboundJobs(10, 60_000);
    const payload = JSON.parse(groupJob!.payload) as Record<string, unknown>;
    expect(payload.chat_type).toBe("group");
    expect(payload.text).toBe("群里帮忙查一下");
  });

  test("回调带群名时自动登记群别名并写入事件", () => {
    const { store, ingestor } = setup();
    store.createBinding("zhangsan", "user_1");
    const { body, query } = encryptedBotCallback(
      singleTextMessage("BOT_MSG_CHATNAME", "zhangsan", {
        chattype: "group",
        chatid: "chat_named",
        chat_name: "大家庭群",
        text: { content: "@企微助手 帮忙查一下" },
      }),
    );
    ingestor.handleCallback(body, query);

    const alias = store.getConversationAlias({
      aliasType: "chat",
      displayName: "大家庭群",
      corpId: CORP_ID,
    });
    expect(alias).toMatchObject({ external_id: "chat_named", display_name: "大家庭群" });

    const [job] = store.claimInboundJobs(10, 60_000);
    const payload = JSON.parse(job!.payload) as Record<string, unknown>;
    expect(payload.chat_name).toBe("大家庭群");
  });

  test("群内「本群叫：X」自动登记群别名（报文不带群名时）", () => {
    const { store, ingestor } = setup();
    store.createBinding("zhangsan", "user_1");
    const { body, query } = encryptedBotCallback(
      singleTextMessage("BOT_MSG_GROUP_DECLARE", "zhangsan", {
        chattype: "group",
        chatid: "chat_hahaha",
        text: { content: "@企微助手 本群叫：哈哈哈" },
      }),
    );
    ingestor.handleCallback(body, query);

    const alias = store.getConversationAlias({
      aliasType: "chat",
      displayName: "哈哈哈",
      corpId: CORP_ID,
    });
    expect(alias).toMatchObject({ external_id: "chat_hahaha", display_name: "哈哈哈" });

    const [job] = store.claimInboundJobs(10, 60_000);
    const payload = JSON.parse(job!.payload) as Record<string, unknown>;
    expect(payload.chat_name).toBe("哈哈哈");
    expect(payload.needs_group_name).toBe(false);
  });

  test("群内未带群名时事件标记 needs_group_name", () => {
    const { store, ingestor } = setup();
    store.createBinding("zhangsan", "user_1");
    const { body, query } = encryptedBotCallback(
      singleTextMessage("BOT_MSG_GROUP_NAMED", "zhangsan", {
        chattype: "group",
        chatid: "chat_unknown",
        text: { content: "@企微助手 帮忙查一下" },
      }),
    );
    ingestor.handleCallback(body, query);

    const [job] = store.claimInboundJobs(10, 60_000);
    const payload = JSON.parse(job!.payload) as Record<string, unknown>;
    expect(payload.chat_name).toBeNull();
    expect(payload.needs_group_name).toBe(true);
  });

  test("sys 发送者与缺失发送者被忽略", () => {
    const { store, ingestor } = setup();
    store.createBinding("zhangsan", "user_1");
    const sys = encryptedBotCallback(singleTextMessage("BOT_MSG_5", "sys"));
    ingestor.handleCallback(sys.body, sys.query);
    const anonymous = encryptedBotCallback(singleTextMessage("BOT_MSG_6", ""));
    ingestor.handleCallback(anonymous.body, anonymous.query);
    expect(store.stats().inbound).toEqual({});
  });

  test("群聊缺 chatid 被忽略", () => {
    const { store, ingestor } = setup();
    store.createBinding("zhangsan", "user_1");
    const { body, query } = encryptedBotCallback(
      singleTextMessage("BOT_MSG_7", "zhangsan", { chattype: "group", chatid: "" }),
    );
    ingestor.handleCallback(body, query);
    expect(store.stats().inbound).toEqual({});
  });

  test("aibotid 白名单不匹配被拒绝", () => {
    const { store, ingestor } = setup({ botIds: [BOT_ID] });
    store.createBinding("zhangsan", "user_1");
    const { body, query } = encryptedBotCallback(singleTextMessage("BOT_MSG_8", "zhangsan", { aibotid: "aibot_other" }));
    ingestor.handleCallback(body, query);
    expect(store.stats().inbound).toEqual({});
    expect(store.listAudit({ limit: 10 }).map((row) => row.action)).toContain("BOT_ID_MISMATCH");
  });

  test("aibotid 白名单匹配正常入队", () => {
    const { store, ingestor } = setup({ botIds: [BOT_ID] });
    store.createBinding("zhangsan", "user_1");
    const { body, query } = encryptedBotCallback(singleTextMessage("BOT_MSG_9"));
    ingestor.handleCallback(body, query);
    expect(store.stats().inbound).toEqual({ PENDING: 1 });
  });

  test("未绑定用户被拒绝且只落一条任务", () => {
    const { store, ingestor } = setup();
    const { body, query } = encryptedBotCallback(singleTextMessage("BOT_MSG_10"));
    ingestor.handleCallback(body, query);
    expect(store.stats().inbound).toEqual({ REJECTED: 1 });
  });

  test("未绑定机器人用户触发一次回执，重复消息不重复触发", () => {
    const received: unknown[] = [];
    const { ingestor } = setup(
      {},
      {
        onUnbound: (input) => {
          received.push(input);
        },
      },
    );
    const { body, query } = encryptedBotCallback(singleTextMessage("BOT_MSG_UNBOUND"));
    ingestor.handleCallback(body, query);
    ingestor.handleCallback(body, query);

    expect(received).toHaveLength(1);
    expect(received[0]).toMatchObject({
      channel: "wecom_bot",
      externalUserId: "zhangsan",
      externalChatId: null,
    });
  });

  test("dmPolicy=disabled 时单聊被拒绝", () => {
    const { store, ingestor } = setup({ dmPolicy: "disabled" });
    store.createBinding("zhangsan", "user_1");
    const { body, query } = encryptedBotCallback(singleTextMessage("BOT_MSG_11"));
    ingestor.handleCallback(body, query);
    expect(store.stats().inbound).toEqual({});
    expect(store.listAudit({ limit: 10 }).map((row) => row.action)).toContain("BOT_MESSAGE_RECEIVED");
  });

  test("缺少 encrypt 字段被拒绝", () => {
    const { ingestor } = setup();
    const timestamp = String(Math.floor(Date.now() / 1000));
    const query = new URLSearchParams({ msg_signature: "x", timestamp, nonce: "n" });
    expect(() => ingestor.handleCallback(JSON.stringify({}), query)).toThrow(/encrypt/);
  });

  test("签名错误被拒绝", () => {
    const { ingestor } = setup();
    const { body, query } = encryptedBotCallback(singleTextMessage("BOT_MSG_12"));
    query.set("msg_signature", "0".repeat(40));
    expect(() => ingestor.handleCallback(body, query)).toThrow(/验签/);
  });

  test("事件回调被忽略并返回加密应答", () => {
    const { store, ingestor } = setup();
    store.createBinding("zhangsan", "user_1");
    const { body, query } = encryptedBotCallback({
      msgtype: "event",
      aibotid: BOT_ID,
      from: { userid: "zhangsan" },
      event: { eventtype: "enter_chat" },
    });
    const result = ingestor.handleCallback(body, query);
    expect(result.status).toBe(200);
    expect(store.stats().inbound).toEqual({});
    expect(store.listAudit({ limit: 10 }).map((row) => row.action)).toContain("BOT_EVENT_IGNORED");
  });

  test("template_card_event 已绑定用户入队 wecom.bot.template_card.event", () => {
    const { store, ingestor } = setup();
    store.createBinding("zhangsan", "user_1");
    const cardEventMessage = {
      msgtype: "event",
      aibotid: BOT_ID,
      chattype: "single",
      from: { userid: "zhangsan" },
      event: {
        eventtype: "template_card_event",
        template_card_event: {
          task_id: "task_in_1",
          card_type: "button_selection",
          selected_items: { selected_item: [{ question_key: "q1", option_ids: { option_id: ["opt_1"] } }] },
        },
      },
    };
    const { body, query } = encryptedBotCallback(cardEventMessage);
    const result = ingestor.handleCallback(body, query);
    expect(result.status).toBe(200);
    expect(store.stats().inbound).toEqual({ PENDING: 1 });

    const [job] = store.claimInboundJobs(10, 60_000);
    const payload = JSON.parse(job!.payload) as Record<string, unknown>;
    expect(payload.event_type).toBe("wecom.bot.template_card.event");
    expect(payload.channel).toBe("wecom_bot");
    expect(payload.msg_type).toBe("event");
    expect(payload.subject_id).toBe("user_1");
    expect(payload.task_id).toBe("task_in_1");
    expect(payload.template_card_event).toEqual(cardEventMessage.event.template_card_event);
    expect(store.listAudit({ limit: 10 }).map((row) => row.action)).toContain("BOT_MESSAGE_RECEIVED");
  });

  test("template_card_event 未绑定用户被拒绝", () => {
    const { store, ingestor } = setup();
    const { body, query } = encryptedBotCallback({
      msgtype: "event",
      aibotid: BOT_ID,
      chattype: "single",
      from: { userid: "zhangsan" },
      event: { eventtype: "template_card_event", template_card_event: { task_id: "task_in_2" } },
    });
    ingestor.handleCallback(body, query);
    expect(store.stats().inbound).toEqual({ REJECTED: 1 });
  });

  test("template_card_event 重复投递去重", () => {
    const { store, ingestor } = setup();
    store.createBinding("zhangsan", "user_1");
    const message = {
      msgtype: "event",
      aibotid: BOT_ID,
      chattype: "single",
      from: { userid: "zhangsan" },
      event: { eventtype: "template_card_event", template_card_event: { task_id: "task_in_3" } },
    };
    const { body, query } = encryptedBotCallback(message);
    ingestor.handleCallback(body, query);
    ingestor.handleCallback(body, query);
    expect(store.stats().inbound).toEqual({ PENDING: 1 });
  });
});
