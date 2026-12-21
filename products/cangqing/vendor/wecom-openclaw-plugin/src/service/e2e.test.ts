import { WecomCrypto } from "@wecom/aibot-node-sdk";
import { createServer } from "node:http";
import { afterEach, describe, expect, test } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { InboundIngestor } from "./inbound.js";
import { createRestServer } from "./rest.js";
import { Store } from "./store.js";
import { createTools } from "./tools.js";
import { signToken } from "./token.js";
import type { WeComClient } from "./wecom-client.js";
import { DispatchWorker } from "./worker.js";

const CORP_ID = "ww_e2e_corp";
const TOKEN = "callback_token";
const AES_KEY = "b".repeat(43);
const SUB_SECRET = "subscription_secret_123456";
const caller = {
  id: "ai-platform",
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
    subscriptionMaxAttempts: 5,
    subscriptionTimeoutMs: 2000,
    allowInsecureSubscriptions: true,
    callers: [caller],
    mcpStdioCaller: "local",
  };
}

function signedCallback(msgId: string) {
  const wc = new WecomCrypto(TOKEN, AES_KEY, CORP_ID);
  const timestamp = String(Math.floor(Date.now() / 1000));
  const nonce = "nonce_e2e";
  const inner = `<xml>
<ToUserName><![CDATA[${CORP_ID}]]></ToUserName>
<FromUserName><![CDATA[zhangsan]]></FromUserName>
<CreateTime>${timestamp}</CreateTime>
<MsgType><![CDATA[text]]></MsgType>
<Content><![CDATA[本周有几次报销]]></Content>
<MsgId>${msgId}</MsgId>
<AgentID>1000002</AgentID>
</xml>`;
  const { encrypt, signature } = wc.encrypt(inner, timestamp, nonce);
  const body = `<xml><ToUserName><![CDATA[${CORP_ID}]]></ToUserName><Encrypt><![CDATA[${encrypt}]]></Encrypt></xml>`;
  const query = new URLSearchParams({ msg_signature: signature, timestamp, nonce });
  return { body, query };
}

const closers: (() => Promise<void>)[] = [];
afterEach(async () => {
  await Promise.all(closers.splice(0).map((close) => close()));
});

async function listen(server: ReturnType<typeof createServer>): Promise<number> {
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

describe("end to end", () => {
  test("回调 → 去重 → 分发订阅 → 调用方回复", async () => {
    let delivered: Record<string, unknown> | null = null;
    const subscriber = createServer((req, res) => {
      const chunks: Buffer[] = [];
      req.on("data", (chunk: Buffer) => chunks.push(chunk));
      req.on("end", () => {
        delivered = JSON.parse(Buffer.concat(chunks).toString("utf8")) as Record<string, unknown>;
        res.statusCode = 200;
        res.end("ok");
      });
    });
    const subscriberPort = await listen(subscriber);

    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    store.createBinding("zhangsan", "user_1");
    store.createSubscription(
      `http://127.0.0.1:${subscriberPort}/hook`,
      SUB_SECRET,
      ["wecom.message.received"],
    );

    const ingestor = new InboundIngestor(config, store);
    const sent: unknown[] = [];
    const client = {
      sendMessage: async (params: unknown) => {
        sent.push(params);
        return { chunks: 1 };
      },
    } as unknown as WeComClient;
    const tools = createTools({ config, store, client });
    const rest = createRestServer({ config, store, ingestor, tools, client });
    const restPort = await listen(rest);
    const base = `http://127.0.0.1:${restPort}`;

    const { body, query } = signedCallback("E2E_MSG_1");
    const callbackUrl = `${base}${config.callbackPath}?${query.toString()}`;
    const callbackRes = await fetch(callbackUrl, { method: "POST", body });
    expect(callbackRes.status).toBe(200);
    expect(await callbackRes.text()).toBe("success");

    // 重复投递不应产生第二个任务
    await fetch(callbackUrl, { method: "POST", body });
    expect(store.stats().inbound).toEqual({ PENDING: 1 });

    const worker = new DispatchWorker(config, store);
    await worker.tick();
    expect(delivered).not.toBeNull();
    const event = delivered as unknown as {
      conversation_key: string;
      text: string;
      subject_id: string;
    };
    expect(event.text).toBe("本周有几次报销");
    expect(event.subject_id).toBe("user_1");

    const token = signToken(caller, { ttlSeconds: 300 });
    const replyRes = await fetch(`${base}/v1/messages`, {
      method: "POST",
      headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
      body: JSON.stringify({ conversation_key: event.conversation_key, text: "共 3 次" }),
    });
    expect(replyRes.status).toBe(200);
    expect(sent).toHaveLength(1);
  });
});
