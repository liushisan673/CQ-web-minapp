import { afterEach, describe, expect, test } from "vitest";
import { WecomCrypto } from "@wecom/aibot-node-sdk";
import { signToken } from "./token.js";
import { openDatabase } from "./db.js";
import type { BotClient } from "./bot.js";
import type { DirectoryClient } from "./directory.js";
import { InboundIngestor } from "./inbound.js";
import { KfInboundIngestor } from "./kf-inbound.js";
import { createRestServer } from "./rest.js";
import { Store } from "./store.js";
import { createTools } from "./tools.js";
import type { WeComClient } from "./wecom-client.js";
import type { ServiceConfig } from "./config.js";

const caller = {
  id: "ai-platform",
  secret: "0123456789abcdef0123456789abcdef",
  scopes: ["message.send", "admin.manage", "audit.read", "kf.manage", "identity.act_as", "directory.read"],
  apiKey: "api_key_1234567890",
  mtlsSubject: "ai-platform.example.com",
};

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
    callers: [caller],
    mcpStdioCaller: "local",
    kfCallbackToken: "kf_token",
    kfEncodingAESKey: "e".repeat(43),
    kfCallbackPath: "/wecom/kf/callback",
    ...overrides,
  };
}

const closers: (() => Promise<void>)[] = [];
afterEach(async () => {
  await Promise.all(closers.splice(0).map((close) => close()));
});

async function setup(
  overrides: Partial<ServiceConfig> = {},
  extra: { directory?: DirectoryClient } = {},
) {
  const config = makeConfig(overrides);
  const store = new Store(openDatabase(":memory:"));
  const ingestor = new InboundIngestor(config, store);
  const calls: unknown[] = [];
  const client = {
    sendMessage: async (params: unknown) => {
      calls.push(params);
      return { chunks: 1 };
    },
  } as unknown as WeComClient;
  const kfCalls: unknown[] = [];
  const kf = {
    getServiceState: async (params: unknown) => {
      kfCalls.push(params);
      return { serviceState: 2 };
    },
    sendText: async (params: unknown) => {
      kfCalls.push(params);
      return { msgId: "msg_1" };
    },
    transfer: async (params: unknown) => {
      kfCalls.push(params);
      return { serviceState: 3, servicerUserId: "servicer1" };
    },
    syncMessages: async () => ({ messages: [], nextCursor: "", hasMore: false }),
  };
  const botCalls: unknown[] = [];
  const bot = {
    connected: true,
    sendMessage: async (params: unknown) => {
      botCalls.push(params);
      return { reqId: "req_1" };
    },
    sendMedia: async () => ({ reqId: "req_media" }),
    updateTemplateCard: async () => undefined,
  } as unknown as BotClient;
  const tools = createTools({
    config,
    store,
    client,
    kf,
    bot,
    ...(extra.directory ? { directory: extra.directory } : {}),
  });
  const kfIngestor = new KfInboundIngestor(config, store, kf);
  const server = createRestServer({
    config,
    store,
    ingestor,
    kfIngestor,
    tools,
    client,
    kf,
    bot,
    ...(extra.directory ? { directory: extra.directory } : {}),
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  closers.push(
    () =>
      new Promise<void>((resolve) => {
        server.close(() => resolve());
      }),
  );
  const address = server.address();
  const port = typeof address === "object" && address ? address.port : 0;
  const token = signToken(caller, { ttlSeconds: 300 });
  return { store, calls, kfCalls, botCalls, base: `http://127.0.0.1:${port}`, token, config };
}

describe("rest api", () => {
  test("未认证请求返回 401", async () => {
    const { base } = await setup();
    const res = await fetch(`${base}/v1/bindings`);
    expect(res.status).toBe(401);
    const body = (await res.json()) as { code: string };
    expect(body.code).toBe("UNAUTHENTICATED");
  });

  test("通用 Webhook 回写适配把 peerId 映射为 conversation_key", async () => {
    const { base, token, calls } = await setup();
    const res = await fetch(`${base}/v1/adapters/z-torque/reply`, {
      method: "POST",
      headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
      body: JSON.stringify({
        accountId: "zhangsan",
        peerId: "wecom:ww_test_corp:user:zhangsan",
        text: "已处理",
        contextToken: "in_1",
      }),
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as { conversation_key: string; sent: boolean };
    expect(body.conversation_key).toBe("wecom:ww_test_corp:user:zhangsan");
    expect(body.sent).toBe(true);
    expect(calls).toHaveLength(1);
  });

  test("台账默认跨调用方共享，caller=me 只看自己", async () => {
    const { base, token, store } = await setup();
    store.upsertAppResource({
      resourceType: "calendar",
      externalId: "cal_1",
      caller: caller.id,
      sourceAction: "calendar_create",
    });
    store.upsertAppResource({
      resourceType: "calendar",
      externalId: "cal_2",
      caller: "other-caller",
      sourceAction: "calendar_create",
    });

    const shared = await fetch(`${base}/v1/resources?type=calendar`, {
      headers: { authorization: `Bearer ${token}` },
    });
    expect(shared.status).toBe(200);
    expect(((await shared.json()) as { total: number }).total).toBe(2);

    const mine = await fetch(`${base}/v1/resources?caller=me`, {
      headers: { authorization: `Bearer ${token}` },
    });
    const mineBody = (await mine.json()) as { total: number; items: { external_id: string }[] };
    expect(mineBody.total).toBe(1);
    expect(mineBody.items[0]?.external_id).toBe("cal_1");
  });

  test("事件流返回最近入站消息", async () => {
    const { base, token, store } = await setup();
    store.insertInboundJob({
      dedupeKey: "wecom:ww_test_corp:msg_1",
      corpId: "ww_test_corp",
      externalUserId: "zhangsan",
      conversationKey: "wecom:ww_test_corp:user:zhangsan",
      msgType: "text",
      payload: JSON.stringify({
        event_id: "in_test",
        event_type: "wecom.message.received",
        conversation_key: "wecom:ww_test_corp:user:zhangsan",
        external_user_id: "zhangsan",
        msg_type: "text",
        text: "帮我查一下本周报销",
      }),
      maxAttempts: 3,
    });

    const res = await fetch(`${base}/v1/events/recent?limit=10`, {
      headers: { authorization: `Bearer ${token}` },
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as {
      items: { conversation_key: string; msg_type: string; event: { text: string } }[];
    };
    expect(body.items).toHaveLength(1);
    expect(body.items[0]).toMatchObject({
      conversation_key: "wecom:ww_test_corp:user:zhangsan",
      msg_type: "text",
      event: { text: "帮我查一下本周报销" },
    });
  });

  test("事件流按 direction 与 subject 过滤", async () => {
    const { base, token, store } = await setup();
    store.insertInboundJob({
      dedupeKey: "wecom:ww_test_corp:msg_in",
      corpId: "ww_test_corp",
      externalUserId: "zhangsan",
      conversationKey: "wecom:ww_test_corp:user:zhangsan",
      msgType: "text",
      payload: JSON.stringify({
        event_id: "in_1",
        event_type: "wecom.message.received",
        subject_id: "acme:ww_test_corp:zhangsan",
        conversation_key: "wecom:ww_test_corp:user:zhangsan",
        external_user_id: "zhangsan",
        msg_type: "text",
        text: "入站消息",
      }),
      maxAttempts: 3,
    });
    store.insertInboundJob({
      dedupeKey: "out:sent:1",
      corpId: "ww_test_corp",
      externalUserId: "lisi",
      conversationKey: "wecom:ww_test_corp:user:lisi",
      msgType: "wecom.message.sent",
      payload: JSON.stringify({
        event_id: "out_1",
        event_type: "wecom.message.sent",
        direction: "outbound",
        actor_subject_id: "acme:ww_test_corp:zhangsan",
        target_subject_id: "acme:ww_test_corp:lisi",
        conversation_key: "wecom:ww_test_corp:user:lisi",
        external_user_id: "lisi",
        text: "出站消息",
      }),
      maxAttempts: 3,
    });

    const outboundRes = await fetch(`${base}/v1/events/recent?direction=outbound`, {
      headers: { authorization: `Bearer ${token}` },
    });
    const outbound = (await outboundRes.json()) as {
      items: { direction: string; event: { event_type: string } }[];
    };
    expect(outbound.items).toHaveLength(1);
    expect(outbound.items[0]).toMatchObject({
      direction: "outbound",
      event: { event_type: "wecom.message.sent" },
    });

    const subjectRes = await fetch(
      `${base}/v1/events/recent?subject_id=${encodeURIComponent("acme:ww_test_corp:lisi")}`,
      { headers: { authorization: `Bearer ${token}` } },
    );
    const bySubject = (await subjectRes.json()) as { items: { direction: string }[] };
    expect(bySubject.items).toHaveLength(1);
    expect(bySubject.items[0]?.direction).toBe("outbound");

    const badRes = await fetch(`${base}/v1/events/recent?direction=sideways`, {
      headers: { authorization: `Bearer ${token}` },
    });
    expect(badRes.status).toBe(400);
  });

  test("通讯录搜索、成员详情与按目标发送", async () => {
    const directory: DirectoryClient = {
      searchUsers: async () => [{ userid: "LiuJiaHui", name: "刘佳辉", department_ids: [1] }],
      getUser: async (userid) => ({
        userid,
        name: "刘佳辉",
        department_ids: [1],
        mobile: "138****5678",
      }),
      listDepartments: async () => [{ id: 1, name: "总部", parent_id: 0 }],
      listTags: async () => [{ id: 7, name: "管理层" }],
    };
    const { base, token, calls, store } = await setup({}, { directory });
    const headers = { authorization: `Bearer ${token}`, "content-type": "application/json" };

    const search = await fetch(`${base}/v1/directory/users?query=${encodeURIComponent("刘")}`, { headers });
    expect(search.status).toBe(200);
    const searchBody = (await search.json()) as { items: { userid: string; name: string }[]; count: number };
    expect(searchBody.items[0]).toMatchObject({ userid: "LiuJiaHui", name: "刘佳辉" });
    expect(searchBody.count).toBe(1);

    const detail = await fetch(`${base}/v1/directory/users/LiuJiaHui`, { headers });
    expect(detail.status).toBe(200);
    const detailBody = (await detail.json()) as { mobile: string };
    expect(detailBody.mobile).toBe("138****5678");

    const departments = await fetch(`${base}/v1/directory/departments`, { headers });
    expect(departments.status).toBe(200);
    const tags = await fetch(`${base}/v1/directory/tags`, { headers });
    expect(tags.status).toBe(200);

    const send = await fetch(`${base}/v1/messages`, {
      method: "POST",
      headers,
      body: JSON.stringify({ to_user_id: "LiuJiaHui", text: "明天开会" }),
    });
    expect(send.status).toBe(200);
    const sendBody = (await send.json()) as { sent: boolean; conversation_key: string };
    expect(sendBody.sent).toBe(true);
    expect(sendBody.conversation_key).toBe("wecom:ww_test_corp:user:LiuJiaHui");
    expect(calls).toHaveLength(1);
    expect(calls[0]).toMatchObject({ toUser: "LiuJiaHui", text: "明天开会" });

    // 出站事件：平台发送成功后应回传 wecom.message.sent，供接收方空间同步
    const outbound = store
      .listRecentInboundJobs(50)
      .map((row) => JSON.parse(row.payload) as Record<string, unknown>)
      .filter((event) => event.event_type === "wecom.message.sent");
    expect(outbound).toHaveLength(1);
    expect(outbound[0]).toMatchObject({
      direction: "outbound",
      channel: "app",
      external_user_id: "LiuJiaHui",
      conversation_key: "wecom:ww_test_corp:user:LiuJiaHui",
      text: "明天开会",
      origin: "api",
      hop: 1,
    });
  });

  test("出站事件按 client_message_id 去重", async () => {
    const { base, token, store } = await setup();
    const headers = {
      authorization: `Bearer ${token}`,
      "content-type": "application/json",
      "idempotency-key": "idem_out_1",
    };
    for (let i = 0; i < 2; i += 1) {
      const res = await fetch(`${base}/v1/messages`, {
        method: "POST",
        headers,
        body: JSON.stringify({
          to_user_id: "LiuJiaHui",
          text: "明天开会",
          client_message_id: "client_1",
        }),
      });
      expect(res.status).toBe(200);
    }
    const outbound = store
      .listRecentInboundJobs(50)
      .map((row) => JSON.parse(row.payload) as Record<string, unknown>)
      .filter((event) => event.event_type === "wecom.message.sent");
    expect(outbound).toHaveLength(1);
  });

  test("机器人通道向无会话用户发送时返回 TARGET_UNREACHABLE", async () => {
    const { base, token, calls } = await setup();
    const res = await fetch(`${base}/v1/messages`, {
      method: "POST",
      headers: {
        authorization: `Bearer ${token}`,
        "content-type": "application/json",
        "idempotency-key": "idem_bot_reach_1",
      },
      body: JSON.stringify({ to_user_id: "WangWu", text: "你好", channel: "wecom_bot" }),
    });
    expect(res.status).toBe(409);
    const body = (await res.json()) as { code: string };
    expect(body.code).toBe("TARGET_UNREACHABLE");
    expect(calls).toHaveLength(0);
  });

  test("批量可达性探测返回用户与群的状态", async () => {
    const { base, token, store } = await setup();
    store.createBinding("LiuJiaHui", "acme:ww_test_corp:LiuJiaHui");
    const res = await fetch(`${base}/v1/reachability`, {
      method: "POST",
      headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
      body: JSON.stringify({
        channel: "wecom_bot",
        user_ids: ["LiuJiaHui", "WangWu"],
        group_names: ["不存在的群"],
      }),
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as { items: Array<Record<string, unknown>> };
    expect(body.items).toHaveLength(3);
    expect(body.items[0]).toMatchObject({
      kind: "user",
      id: "LiuJiaHui",
      bound: true,
      subject_id: "acme:ww_test_corp:LiuJiaHui",
      reachable: false,
      reason: "NO_BOT_SESSION",
    });
    expect(body.items[1]).toMatchObject({ kind: "user", id: "WangWu", bound: false });
    expect(body.items[2]).toMatchObject({
      kind: "group",
      id: "不存在的群",
      reachable: false,
      reason: "ALIAS_NOT_FOUND",
    });
  });

  test("回环防护：hop 超上限时拒绝发送", async () => {
    const { base, token, calls } = await setup();
    const res = await fetch(`${base}/v1/messages`, {
      method: "POST",
      headers: {
        authorization: `Bearer ${token}`,
        "content-type": "application/json",
        "idempotency-key": "idem_loop_1",
      },
      body: JSON.stringify({ to_user_id: "LiuJiaHui", text: "你好", hop: 11 }),
    });
    expect(res.status).toBe(409);
    const body = (await res.json()) as { code: string };
    expect(body.code).toBe("LOOP_DETECTED");
    expect(calls).toHaveLength(0);
  });

  test("按 subject_id 反查绑定", async () => {
    const { base, token, store } = await setup();
    store.createBinding("LiuJiaHui", "acme:ww_test_corp:LiuJiaHui");
    const res = await fetch(
      `${base}/v1/bindings?subject_id=${encodeURIComponent("acme:ww_test_corp:LiuJiaHui")}`,
      { headers: { authorization: `Bearer ${token}` } },
    );
    expect(res.status).toBe(200);
    const body = (await res.json()) as { items: Array<Record<string, unknown>> };
    expect(body.items).toHaveLength(1);
    expect(body.items[0]).toMatchObject({
      external_user_id: "LiuJiaHui",
      subject_id: "acme:ww_test_corp:LiuJiaHui",
    });
  });

  test("preflight 拦截未绑定的目标且不发送", async () => {
    const { base, token, calls } = await setup();
    const res = await fetch(`${base}/v1/messages`, {
      method: "POST",
      headers: {
        authorization: `Bearer ${token}`,
        "content-type": "application/json",
        "idempotency-key": "idem_preflight_1",
      },
      body: JSON.stringify({ to_user_id: "WangWu", text: "你好", preflight: true }),
    });
    expect(res.status).toBe(409);
    const body = (await res.json()) as { code: string; message: string };
    expect(body.code).toBe("TARGET_UNBOUND");
    expect(calls).toHaveLength(0);
  });

  test("能力清单返回通道可用性与调用方权限", async () => {
    const { base, token } = await setup();
    const res = await fetch(`${base}/v1/capabilities`, {
      headers: { authorization: `Bearer ${token}` },
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as {
      service: { enabled: boolean };
      caller: { id: string; scopes: string[] };
      channels: Record<string, { available: boolean; reason?: string }>;
      capabilities: { name: string; allowed: boolean; available: boolean }[];
    };
    expect(body.service.enabled).toBe(true);
    expect(body.caller.id).toBe("ai-platform");
    expect(body.channels.app?.available).toBe(true);
    expect(body.channels.wecom_bot?.available).toBe(false);
    expect(body.channels.wecom_bot?.reason).toContain("WECOM_BOT_ID");
    expect(body.channels.doc?.available).toBe(true);
    expect(body.capabilities.find((item) => item.name === "message.send")).toMatchObject({
      allowed: true,
      available: true,
    });
    expect(body.capabilities.find((item) => item.name === "doc.read")).toMatchObject({
      allowed: false,
      available: true,
    });
  });

  test("会话目录返回单聊、群聊与客服会话并支持过滤", async () => {
    const { base, token, store } = await setup();
    const headers = { authorization: `Bearer ${token}` };
    store.ensureConversation({
      conversationKey: "wecom:ww_test_corp:user:zhangsan",
      corpId: "ww_test_corp",
      externalUserId: "zhangsan",
      channel: "app",
    });
    store.ensureConversation({
      conversationKey: "wecom:ww_test_corp:chat:chat_1",
      corpId: "ww_test_corp",
      externalUserId: "zhangsan",
      externalChatId: "chat_1",
      channel: "app",
    });
    store.ensureConversation({
      conversationKey: "wecom:ww_test_corp:kf:kf_1:ext_1",
      corpId: "ww_test_corp",
      externalUserId: "ext_1",
      channel: "wecom_kf",
    });
    store.ensureConversation({
      conversationKey: "wecom:ww_test_corp:chat:bot_chat_1",
      corpId: "ww_test_corp",
      externalUserId: "",
      externalChatId: "bot_chat_1",
      channel: "wecom_bot",
    });

    const all = await fetch(`${base}/v1/conversations?limit=10`, { headers });
    expect(all.status).toBe(200);
    const allBody = (await all.json()) as {
      items: {
        conversation_key: string;
        kind: string;
        channel: string | null;
        external_chat_id: string | null;
        open_kf_id: string | null;
      }[];
      total: number;
      limit: number;
      offset: number;
    };
    expect(allBody.total).toBe(4);
    expect(allBody.items.map((item) => item.kind).sort()).toEqual(["chat", "chat", "kf", "user"]);
    expect(allBody.items.find((item) => item.kind === "kf")).toMatchObject({
      open_kf_id: "kf_1",
      channel: "wecom_kf",
    });
    expect(allBody.items.find((item) => item.external_chat_id === "bot_chat_1")?.channel).toBe(
      "wecom_bot",
    );

    const chatOnly = await fetch(`${base}/v1/conversations?kind=chat&keyword=chat_1`, { headers });
    expect(chatOnly.status).toBe(200);
    const chatBody = (await chatOnly.json()) as { items: { kind: string; channel: string }[]; total: number };
    expect(chatBody.total).toBe(2);
    expect(chatBody.items.every((item) => item.kind === "chat")).toBe(true);

    const botOnly = await fetch(`${base}/v1/conversations?channel=wecom_bot`, { headers });
    expect(botOnly.status).toBe(200);
    const botBody = (await botOnly.json()) as { items: { channel: string }[]; total: number };
    expect(botBody.total).toBe(1);
    expect(botBody.items[0]?.channel).toBe("wecom_bot");

    const invalid = await fetch(`${base}/v1/conversations?kind=unknown`, { headers });
    expect(invalid.status).toBe(400);
  });

  test("机器人会话无需手工传 channel 也能正确回复", async () => {
    const { base, token, store, calls, botCalls } = await setup();
    const headers = { authorization: `Bearer ${token}`, "content-type": "application/json" };
    const key = "wecom:ww_test_corp:chat:bot_chat_1";
    store.ensureConversation({
      conversationKey: key,
      corpId: "ww_test_corp",
      externalUserId: "",
      externalChatId: "bot_chat_1",
      channel: "wecom_bot",
    });

    const reply = await fetch(`${base}/v1/reply`, {
      method: "POST",
      headers,
      body: JSON.stringify({ conversation_key: key, text: "自动走机器人" }),
    });
    expect(reply.status).toBe(200);
    const replyBody = (await reply.json()) as { channel: string };
    expect(replyBody.channel).toBe("wecom_bot");
    expect(botCalls[0]).toMatchObject({ chatId: "bot_chat_1", chatType: "group" });
    expect(calls).toHaveLength(0);

    const send = await fetch(`${base}/v1/messages`, {
      method: "POST",
      headers,
      body: JSON.stringify({ conversation_key: key, text: "消息接口也自动分流" }),
    });
    expect(send.status).toBe(200);
    expect(botCalls).toHaveLength(2);
    expect(calls).toHaveLength(0);
  });

  test("统一回复按会话键自动选择应用通道", async () => {
    const { base, token, calls } = await setup();
    const headers = { authorization: `Bearer ${token}`, "content-type": "application/json" };

    const reply = await fetch(`${base}/v1/reply`, {
      method: "POST",
      headers,
      body: JSON.stringify({
        conversation_key: "wecom:ww_test_corp:user:LiuJiaHui",
        text: "收到，明早发",
        idempotency_key: "evt_1",
      }),
    });

    expect(reply.status).toBe(200);
    const body = (await reply.json()) as { sent: boolean; channel: string; chunks: number };
    expect(body).toMatchObject({ sent: true, channel: "app", chunks: 1 });
    expect(calls).toHaveLength(1);
    expect(calls[0]).toMatchObject({ toUser: "LiuJiaHui", text: "收到，明早发" });
  });

  test("绑定、发送消息并保持幂等", async () => {
    const { base, token, store, calls } = await setup();
    const auth = { authorization: `Bearer ${token}`, "content-type": "application/json" };

    const bindRes = await fetch(`${base}/v1/bindings`, {
      method: "POST",
      headers: auth,
      body: JSON.stringify({ external_user_id: "zhangsan", subject_id: "user_1" }),
    });
    expect(bindRes.status).toBe(201);

    store.ensureConversation({
      conversationKey: "wecom:ww_test_corp:user:zhangsan",
      corpId: "ww_test_corp",
      externalUserId: "zhangsan",
    });

    const payload = {
      conversation_key: "wecom:ww_test_corp:user:zhangsan",
      text: "本周有 3 条记录",
      idempotency_key: "idem_1",
    };
    const first = await fetch(`${base}/v1/messages`, {
      method: "POST",
      headers: auth,
      body: JSON.stringify(payload),
    });
    expect(first.status).toBe(200);
    const second = await fetch(`${base}/v1/messages`, {
      method: "POST",
      headers: auth,
      body: JSON.stringify(payload),
    });
    expect(second.status).toBe(200);
    expect(calls).toHaveLength(1);

    const audit = await fetch(`${base}/v1/audit?limit=20`, { headers: auth });
    const auditBody = (await audit.json()) as { items: { action: string }[] };
    expect(auditBody.items.some((item) => item.action === "MESSAGE_SEND")).toBe(true);
  });

  test("MCP 暴露同一工具并可调用", async () => {
    const { base, token, store, calls } = await setup();
    const headers = { authorization: `Bearer ${token}`, "content-type": "application/json" };
    store.ensureConversation({
      conversationKey: "wecom:ww_test_corp:user:zhangsan",
      corpId: "ww_test_corp",
      externalUserId: "zhangsan",
    });

    const init = await fetch(`${base}/mcp`, {
      method: "POST",
      headers,
      body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "initialize", params: {} }),
    });
    const initBody = (await init.json()) as { result: { serverInfo: { name: string } } };
    expect(initBody.result.serverInfo.name).toBe("wecom-capability-service");

    const list = await fetch(`${base}/mcp`, {
      method: "POST",
      headers,
      body: JSON.stringify({ jsonrpc: "2.0", id: 2, method: "tools/list" }),
    });
    const listBody = (await list.json()) as { result: { tools: { name: string }[] } };
    const toolNames = listBody.result.tools.map((tool) => tool.name);
    expect(toolNames).toContain("wecom-message");
    expect(toolNames).toContain("app-Contacts-users");
    expect(toolNames).toContain("app-Contacts-department");
    expect(toolNames).toContain("wecom-resource");
    expect(toolNames).toContain("wecom-capability");

    const capRes = await fetch(`${base}/mcp`, {
      method: "POST",
      headers,
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: 4,
        method: "tools/call",
        params: { name: "wecom-capability", arguments: { action: "get" } },
      }),
    });
    const capBody = (await capRes.json()) as { result: { content: { text: string }[] } };
    const capReport = JSON.parse(capBody.result.content[0]!.text) as {
      service: { enabled: boolean };
      caller: { id: string };
    };
    expect(capReport.service.enabled).toBe(true);
    expect(capReport.caller.id).toBe("ai-platform");

    const call = await fetch(`${base}/mcp`, {
      method: "POST",
      headers,
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: 3,
        method: "tools/call",
        params: {
          name: "wecom-message",
          arguments: {
            action: "send",
            payload: { conversation_key: "wecom:ww_test_corp:user:zhangsan", text: "来自 MCP" },
          },
        },
      }),
    });
    const callBody = (await call.json()) as { result: { isError?: boolean } };
    expect(callBody.result.isError).toBeUndefined();
    expect(calls).toHaveLength(1);
  });

  test("取消待确认操作与客服路由", async () => {
    const { base, token, store, kfCalls } = await setup();
    const headers = { authorization: `Bearer ${token}`, "content-type": "application/json" };

    const row = store.createPendingAction({
      requestId: "req_cancel",
      caller: "ai-platform",
      action: "MESSAGE_PUSH",
      resource: "push:multicast",
      payload: {},
      expiresAt: new Date(Date.now() + 60_000).toISOString(),
    });
    const cancelRes = await fetch(`${base}/v1/actions/${row.id}/cancel`, {
      method: "POST",
      headers,
    });
    expect(cancelRes.status).toBe(200);
    const canceled = (await cancelRes.json()) as { status: string };
    expect(canceled.status).toBe("CANCELED");

    const stateRes = await fetch(
      `${base}/v1/kf/state?open_kf_id=kf_1&external_user_id=ext_1`,
      { headers },
    );
    expect(stateRes.status).toBe(200);
    const state = (await stateRes.json()) as { service_state: number };
    expect(state.service_state).toBe(2);

    const sendRes = await fetch(`${base}/v1/kf/messages`, {
      method: "POST",
      headers,
      body: JSON.stringify({ open_kf_id: "kf_1", external_user_id: "ext_1", text: "你好" }),
    });
    expect(sendRes.status).toBe(200);

    const handoffRes = await fetch(`${base}/v1/kf/handoff`, {
      method: "POST",
      headers,
      body: JSON.stringify({
        open_kf_id: "kf_1",
        external_user_id: "ext_1",
        servicer_user_id: "servicer1",
      }),
    });
    expect(handoffRes.status).toBe(200);
    expect(kfCalls).toHaveLength(3);
  });

  test("待确认操作列表默认只返回 PENDING 且不含 payload", async () => {
    const { base, token, store } = await setup();
    const headers = { authorization: `Bearer ${token}` };
    const expiresAt = new Date(Date.now() + 60_000).toISOString();
    const pending = store.createPendingAction({
      requestId: "req_list_1",
      caller: "ai-platform",
      action: "MESSAGE_PUSH",
      resource: "push:multicast",
      payload: { text: "内部内容" },
      expiresAt,
    });
    const done = store.createPendingAction({
      requestId: "req_list_2",
      caller: "ai-platform",
      action: "SMARTSHEET_BATCH_UPSERT",
      resource: "smartsheet:****",
      payload: { doc_id: "doc_1" },
      expiresAt,
    });
    store.claimPendingAction(done.id, "ai-platform");
    store.completePendingAction(done.id, {
      status: "SUCCEEDED",
      result: { applied: 1, results: [] },
    });

    const defaultRes = await fetch(`${base}/v1/actions`, { headers });
    expect(defaultRes.status).toBe(200);
    const defaultBody = (await defaultRes.json()) as {
      count: number;
      items: Record<string, unknown>[];
    };
    expect(defaultBody.count).toBe(1);
    expect(defaultBody.items[0]).toMatchObject({
      action_id: pending.id,
      action: "MESSAGE_PUSH",
      status: "PENDING",
    });
    expect(defaultBody.items[0]).not.toHaveProperty("payload");
    expect(defaultBody.items[0]).not.toHaveProperty("result");

    const allRes = await fetch(`${base}/v1/actions?status=ALL&limit=1`, { headers });
    const allBody = (await allRes.json()) as { count: number };
    expect(allBody.count).toBe(1);

    const badRes = await fetch(`${base}/v1/actions?status=BOGUS`, { headers });
    expect(badRes.status).toBe(400);
    const badBody = (await badRes.json()) as { code: string };
    expect(badBody.code).toBe("INVALID_REQUEST");
  });

  test("MCP 会话创建、复用、SSE 与终止", async () => {
    const { base, token } = await setup();
    const headers = { authorization: `Bearer ${token}`, "content-type": "application/json" };

    const init = await fetch(`${base}/mcp`, {
      method: "POST",
      headers,
      body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "initialize", params: {} }),
    });
    expect(init.status).toBe(200);
    const sessionId = init.headers.get("mcp-session-id");
    expect(sessionId).toMatch(/^mcp_/);

    const list = await fetch(`${base}/mcp`, {
      method: "POST",
      headers: { ...headers, "mcp-session-id": sessionId! },
      body: JSON.stringify({ jsonrpc: "2.0", id: 2, method: "tools/list" }),
    });
    expect(list.status).toBe(200);

    const unknown = await fetch(`${base}/mcp`, {
      method: "POST",
      headers: { ...headers, "mcp-session-id": "mcp_unknown" },
      body: JSON.stringify({ jsonrpc: "2.0", id: 3, method: "tools/list" }),
    });
    expect(unknown.status).toBe(404);

    const sse = await fetch(`${base}/mcp`, {
      headers: { ...headers, "mcp-session-id": sessionId!, accept: "text/event-stream" },
    });
    expect(sse.status).toBe(200);
    expect(sse.headers.get("content-type")).toContain("text/event-stream");
    expect(await sse.text()).toContain("data:");

    const del = await fetch(`${base}/mcp`, {
      method: "DELETE",
      headers: { ...headers, "mcp-session-id": sessionId! },
    });
    expect(del.status).toBe(204);

    const after = await fetch(`${base}/mcp`, {
      method: "POST",
      headers: { ...headers, "mcp-session-id": sessionId! },
      body: JSON.stringify({ jsonrpc: "2.0", id: 4, method: "tools/list" }),
    });
    expect(after.status).toBe(404);
  });

  test("MCP 工具级限流", async () => {
    const { base, token, store } = await setup({
      mcpRateLimits: { "chat-kf-session": 1 },
    });
    const headers = { authorization: `Bearer ${token}`, "content-type": "application/json" };
    const call = async (id: number) =>
      fetch(`${base}/mcp`, {
        method: "POST",
        headers,
        body: JSON.stringify({
          jsonrpc: "2.0",
          id,
          method: "tools/call",
          params: {
            name: "chat-kf-session",
            arguments: {
              action: "service_state_get",
              payload: { open_kf_id: "kf_1", external_user_id: "ext_1" },
            },
          },
        }),
      });

    const first = (await (await call(1)).json()) as { result: { isError?: boolean } };
    expect(first.result.isError).toBeUndefined();

    const second = (await (await call(2)).json()) as {
      result: { isError?: boolean; content: { text: string }[] };
    };
    expect(second.result.isError).toBe(true);
    expect(second.result.content[0]!.text).toContain("RATE_LIMITED");
    expect(
      store.listAudit({ limit: 20 }).some((row) => row.action === "MCP_RATE_LIMITED"),
    ).toBe(true);
  });

  test("act_as 委托：绑定主体放行，未绑定 403", async () => {
    const { base, store } = await setup();
    store.createBinding("ext_act", "subject_act");

    const okToken = signToken(caller, { actAs: "subject_act", ttlSeconds: 300 });
    const ok = await fetch(`${base}/v1/actions`, {
      headers: { authorization: `Bearer ${okToken}` },
    });
    expect(ok.status).toBe(200);

    const badToken = signToken(caller, { actAs: "subject_missing", ttlSeconds: 300 });
    const bad = await fetch(`${base}/v1/actions`, {
      headers: { authorization: `Bearer ${badToken}` },
    });
    expect(bad.status).toBe(403);
    expect(((await bad.json()) as { code: string }).code).toBe("IDENTITY_UNBOUND");

    expect(store.listAudit({ limit: 20 }).map((row) => row.action)).toContain(
      "ACT_AS_AUTHENTICATED",
    );
  });

  test("API Key 与 mTLS 认证", async () => {
    const { base } = await setup();
    const api = await fetch(`${base}/v1/actions`, {
      headers: { "x-api-key": caller.apiKey },
    });
    expect(api.status).toBe(200);

    const bad = await fetch(`${base}/v1/actions`, {
      headers: { "x-api-key": "wrong_key_123456" },
    });
    expect(bad.status).toBe(401);

    const untrusted = await fetch(`${base}/v1/actions`, {
      headers: { "x-wecom-mtls-subject": caller.mtlsSubject },
    });
    expect(untrusted.status).toBe(401);

    const trusted = await setup({ trustMtlsHeader: true });
    const mtls = await fetch(`${trusted.base}/v1/actions`, {
      headers: { "x-wecom-mtls-subject": caller.mtlsSubject },
    });
    expect(mtls.status).toBe(200);
  });

  test("客服回调 URL 验证", async () => {
    const { base, config, token } = await setup();
    const wc = new WecomCrypto(
      config.kfCallbackToken!,
      config.kfEncodingAESKey!,
      config.corpId,
    );
    const ts = String(Math.floor(Date.now() / 1000));
    const nonce = "n";
    const { encrypt, signature } = wc.encrypt("kf-echo", ts, nonce);
    const res = await fetch(
      `${base}/wecom/kf/callback?msg_signature=${signature}&timestamp=${ts}&nonce=${nonce}&echostr=${encodeURIComponent(encrypt)}`,
    );
    expect(res.status).toBe(200);
    expect(await res.text()).toBe("kf-echo");

    const sub = await fetch(`${base}/v1/subscriptions`, {
      method: "POST",
      headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
      body: JSON.stringify({
        url: "https://example.com/kf-hook",
        secret: "0123456789abcdef",
        event_types: ["wecom.kf.message.received"],
      }),
    });
    expect(sub.status).toBe(201);
  });
});

describe("rest cors", () => {
  test("预检请求返回 204 并带跨域头", async () => {
    const { base } = await setup();
    const res = await fetch(`${base}/v1/messages`, {
      method: "OPTIONS",
      headers: { "access-control-request-headers": "authorization, content-type" },
    });
    expect(res.status).toBe(204);
    expect(res.headers.get("access-control-allow-origin")).toBe("*");
    expect(res.headers.get("access-control-allow-methods")).toContain("POST");
    expect(res.headers.get("access-control-allow-headers")).toContain("authorization");
  });

  test("批量导入绑定：新建与已存在分别计数", async () => {
    const { base, token } = await setup();
    const auth = { authorization: `Bearer ${token}`, "content-type": "application/json" };

    const first = await fetch(`${base}/v1/bindings/bulk`, {
      method: "POST",
      headers: auth,
      body: JSON.stringify({
        items: [
          { external_user_id: "zhangsan", subject_id: "user_1" },
          { external_user_id: "lisi", subject_id: "user_2" },
        ],
      }),
    });
    expect(first.status).toBe(200);
    expect(await first.json()).toMatchObject({ total: 2, created: 2, unchanged: 0 });

    const second = await fetch(`${base}/v1/bindings/bulk`, {
      method: "POST",
      headers: auth,
      body: JSON.stringify({
        items: [
          { external_user_id: "zhangsan", subject_id: "user_1" },
          { external_user_id: "wangwu", subject_id: "user_3" },
        ],
      }),
    });
    expect(second.status).toBe(200);
    expect(await second.json()).toMatchObject({ total: 2, created: 1, unchanged: 1 });
  });
});
