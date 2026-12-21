import { WecomCrypto } from "@wecom/aibot-node-sdk";
import { createServer, type Server } from "node:http";
import { afterEach, describe, expect, test } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { ServiceError } from "./errors.js";
import { InboundIngestor } from "./inbound.js";
import { createRestServer } from "./rest.js";
import { Store } from "./store.js";
import { createTools } from "./tools.js";
import { signToken } from "./token.js";
import type { WeComClient } from "./wecom-client.js";
import { DispatchWorker } from "./worker.js";

const CORP_ID = "ww_retry_corp";
const TOKEN = "retry_callback_token";
const AES_KEY = "d".repeat(43);
const SUB_SECRET = "retry_subscription_secret_1";

const caller = {
  id: "ops-caller",
  secret: "0123456789abcdef0123456789abcdef",
  scopes: ["message.send", "admin.manage", "audit.read"],
};

function makeConfig(): ServiceConfig {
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
    callbackToken: TOKEN,
    encodingAESKey: AES_KEY,
    dedupeTtlHours: 72,
    callbackMaxSkewSeconds: 300,
    maxInboundPerMinute: 30,
    subscriptionMaxAttempts: 1,
    subscriptionTimeoutMs: 2000,
    allowInsecureSubscriptions: true,
    callers: [caller],
    mcpStdioCaller: "local",
  };
}

function signedCallback(msgId: string) {
  const wc = new WecomCrypto(TOKEN, AES_KEY, CORP_ID);
  const timestamp = String(Math.floor(Date.now() / 1000));
  const nonce = "nonce_retry";
  const inner = `<xml>
<ToUserName><![CDATA[${CORP_ID}]]></ToUserName>
<FromUserName><![CDATA[zhangsan]]></FromUserName>
<CreateTime>${timestamp}</CreateTime>
<MsgType><![CDATA[text]]></MsgType>
<Content><![CDATA[重试测试]]></Content>
<MsgId>${msgId}</MsgId>
<AgentID>1000002</AgentID>
</xml>`;
  const { encrypt, signature } = wc.encrypt(inner, timestamp, nonce);
  const body = `<xml><ToUserName><![CDATA[${CORP_ID}]]></ToUserName><Encrypt><![CDATA[${encrypt}]]></Encrypt></xml>`;
  const query = new URLSearchParams({ msg_signature: signature, timestamp, nonce });
  return { body, query };
}

class FakeWeComClient {
  sent: { toUser?: string; chatId?: string; text: string }[] = [];
  failNext = 0;

  async sendMessage(params: { toUser?: string; chatId?: string; text: string; markdown?: boolean }) {
    if (this.failNext > 0) {
      this.failNext -= 1;
      throw new ServiceError("WECOM_API_ERROR", "上游发送失败");
    }
    this.sent.push(params);
    return { chunks: 1 };
  }
}

const closers: (() => Promise<void>)[] = [];
afterEach(async () => {
  await Promise.all(closers.splice(0).map((close) => close()));
});

async function listen(server: Server): Promise<number> {
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  closers.push(
    () =>
      new Promise<void>((resolve) => {
        server.close(() => resolve());
      }),
  );
  const address = server.address();
  return typeof address === "object" && address ? address.port : 0;
}

async function setup() {
  const config = makeConfig();
  const store = new Store(openDatabase(":memory:"));
  const ingestor = new InboundIngestor(config, store);
  const fake = new FakeWeComClient();
  const client = fake as unknown as WeComClient;
  const tools = createTools({ config, store, client });
  const server = createRestServer({ config, store, ingestor, tools, client });
  const port = await listen(server);
  store.createBinding("zhangsan", "user_1");
  return {
    base: `http://127.0.0.1:${port}`,
    config,
    store,
    fake,
    client,
    token: signToken(caller, { ttlSeconds: 300 }),
  };
}

function auth(token: string) {
  return { authorization: `Bearer ${token}`, "content-type": "application/json" };
}

async function callback(base: string, config: ServiceConfig, msgId: string) {
  const { body, query } = signedCallback(msgId);
  return fetch(`${base}${config.callbackPath}?${query.toString()}`, { method: "POST", body });
}

async function subscribe(base: string, token: string, url: string) {
  return fetch(`${base}/v1/subscriptions`, {
    method: "POST",
    headers: auth(token),
    body: JSON.stringify({ url, secret: SUB_SECRET, event_types: ["wecom.message.received"] }),
  });
}

type AuditItem = { action: string; decision: string; result: string; detail: string | null };

async function listAudit(base: string, token: string): Promise<AuditItem[]> {
  const res = await fetch(`${base}/v1/audit?limit=100`, { headers: { authorization: `Bearer ${token}` } });
  return ((await res.json()) as { items: AuditItem[] }).items;
}

describe("delivery dead letter and outbound retry", () => {
  test("投递失败进入死信，可查询并手工重放", async () => {
    const { base, config, store, client, token } = await setup();
    let shouldFail = true;
    let received = 0;
    const subscriber = createServer((req, res) => {
      req.on("end", () => {
        if (shouldFail) {
          res.statusCode = 500;
          res.end("boom");
          return;
        }
        received += 1;
        res.statusCode = 200;
        res.end("ok");
      });
      req.resume();
    });
    const subscriberPort = await listen(subscriber);
    const subscribeRes = await subscribe(base, token, `http://127.0.0.1:${subscriberPort}/hook`);
    expect(subscribeRes.status).toBe(201);

    expect((await callback(base, config, "RETRY_MSG_1")).status).toBe(200);

    const worker = new DispatchWorker(config, store, client);
    await worker.tick();

    const deadRes = await fetch(`${base}/v1/deliveries?status=DEAD`, { headers: auth(token) });
    expect(deadRes.status).toBe(200);
    const deadBody = (await deadRes.json()) as { items: Record<string, unknown>[] };
    expect(deadBody.items).toHaveLength(1);
    const dead = deadBody.items[0]!;
    expect(dead.status).toBe("DEAD");
    expect(dead.last_error).toContain("500");
    // 死信列表不返回 secret 与 body
    expect(dead).not.toHaveProperty("secret");
    expect(dead).not.toHaveProperty("body");

    shouldFail = false;
    const replayRes = await fetch(`${base}/v1/deliveries/${String(dead.id)}/replay`, {
      method: "POST",
      headers: auth(token),
    });
    expect(replayRes.status).toBe(200);

    await worker.tick();
    expect(received).toBe(1);

    const allRes = await fetch(`${base}/v1/deliveries?status=ALL`, { headers: auth(token) });
    const allBody = (await allRes.json()) as { items: { status: string }[] };
    expect(allBody.items.some((item) => item.status === "DONE")).toBe(true);

    const audit = await listAudit(base, token);
    expect(audit.some((item) => item.action === "DELIVERY_REPLAY" && item.result === "SUCCESS")).toBe(true);

    const notDead = await fetch(`${base}/v1/deliveries/${String(dead.id)}/replay`, {
      method: "POST",
      headers: auth(token),
    });
    expect(notDead.status).toBe(400);
  });

  test("订阅晚于消息到达时先挂起，创建订阅后自动补发", async () => {
    const { base, config, store, client, token } = await setup();

    expect((await callback(base, config, "RETRY_MSG_2")).status).toBe(200);
    const worker = new DispatchWorker(config, store, client);
    await worker.tick();
    expect(store.stats().inbound).toMatchObject({ UNROUTED: 1 });

    let delivered = 0;
    const subscriber = createServer((req, res) => {
      req.on("end", () => {
        delivered += 1;
        res.statusCode = 200;
        res.end("ok");
      });
      req.resume();
    });
    const subscriberPort = await listen(subscriber);

    const subscribeRes = await subscribe(base, token, `http://127.0.0.1:${subscriberPort}/hook`);
    expect(subscribeRes.status).toBe(201);
    const subscribeBody = (await subscribeRes.json()) as { requeued: number };
    expect(subscribeBody.requeued).toBe(1);

    await worker.tick();
    expect(delivered).toBe(1);
    expect(store.stats().inbound).toMatchObject({ DONE: 1 });
  });

  test("消息发送失败入队重试，成功后同幂等键回放成功", async () => {
    const { base, store, fake, client, token } = await setup();
    const conversationKey = "wecom:ww_retry_corp:user:zhangsan";
    store.ensureConversation({
      conversationKey,
      corpId: CORP_ID,
      externalUserId: "zhangsan",
    });
    fake.failNext = 1;

    const first = await fetch(`${base}/v1/messages`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({ conversation_key: conversationKey, text: "重试我", idempotency_key: "idem_retry_1" }),
    });
    expect(first.status).toBe(502);
    const firstBody = (await first.json()) as {
      code: string;
      details: { queued_retry: boolean; outbound_job_id: string };
    };
    expect(firstBody.code).toBe("WECOM_API_ERROR");
    expect(firstBody.details.queued_retry).toBe(true);
    expect(firstBody.details.outbound_job_id).toMatch(/^out_/);
    expect(fake.sent).toHaveLength(0);

    const listRes = await fetch(`${base}/v1/outbound-jobs?status=ALL`, { headers: auth(token) });
    const listBody = (await listRes.json()) as { items: Record<string, unknown>[] };
    expect(listBody.items).toHaveLength(1);
    expect(listBody.items[0]!.status).toBe("PENDING");
    expect(listBody.items[0]).not.toHaveProperty("text");

    const earlyReplay = await fetch(`${base}/v1/outbound-jobs/${firstBody.details.outbound_job_id}/replay`, {
      method: "POST",
      headers: auth(token),
    });
    expect(earlyReplay.status).toBe(400);

    const worker = new DispatchWorker(makeConfig(), store, client);
    await worker.tick();
    expect(fake.sent).toHaveLength(1);

    const doneRes = await fetch(`${base}/v1/outbound-jobs?status=DONE`, { headers: auth(token) });
    const doneBody = (await doneRes.json()) as { items: { status: string }[] };
    expect(doneBody.items.some((item) => item.status === "DONE")).toBe(true);

    // 后台补发成功后，同幂等键返回成功而不是旧失败
    const replay = await fetch(`${base}/v1/messages`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({ conversation_key: conversationKey, text: "重试我", idempotency_key: "idem_retry_1" }),
    });
    expect(replay.status).toBe(200);
    const replayBody = (await replay.json()) as { sent: boolean; chunks: number };
    expect(replayBody.sent).toBe(true);
    expect(replayBody.chunks).toBe(1);
    expect(fake.sent).toHaveLength(1);

    const audit = await listAudit(base, token);
    expect(
      audit.some((item) => item.action === "MESSAGE_SEND" && item.detail?.includes("retry_queued")),
    ).toBe(true);
  });
});
