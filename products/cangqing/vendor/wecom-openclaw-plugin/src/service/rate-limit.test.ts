import { afterEach, describe, expect, test } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { InboundIngestor } from "./inbound.js";
import { createRestServer } from "./rest.js";
import { Store } from "./store.js";
import { createTools } from "./tools.js";
import { signToken } from "./token.js";
import type { WeComClient } from "./wecom-client.js";

const callerA = {
  id: "caller-a",
  secret: "0123456789abcdef0123456789abcdef",
  scopes: ["message.send", "message.push", "admin.manage", "audit.read"],
};
const callerB = {
  id: "caller-b",
  secret: "fedcba9876543210fedcba9876543210",
  scopes: ["message.send", "admin.manage", "audit.read"],
};

function makeConfig(restRateLimits?: Record<string, number>): ServiceConfig {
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
    callers: [callerA, callerB],
    mcpStdioCaller: "local",
    ...(restRateLimits ? { restRateLimits } : {}),
  };
}

const CONVERSATION_KEY = "wecom:ww_test_corp:user:zhangsan";

const closers: (() => Promise<void>)[] = [];
afterEach(async () => {
  await Promise.all(closers.splice(0).map((close) => close()));
});

async function setup(restRateLimits?: Record<string, number>) {
  const config = makeConfig(restRateLimits);
  const store = new Store(openDatabase(":memory:"));
  const ingestor = new InboundIngestor(config, store);
  const client = { sendMessage: async () => ({ chunks: 1 }) } as unknown as WeComClient;
  store.ensureConversation({
    conversationKey: CONVERSATION_KEY,
    corpId: "ww_test_corp",
    externalUserId: "zhangsan",
  });
  const tools = createTools({ config, store, client });
  const server = createRestServer({ config, store, ingestor, tools, client });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  closers.push(
    () =>
      new Promise<void>((resolve) => {
        server.close(() => resolve());
      }),
  );
  const address = server.address();
  const port = typeof address === "object" && address ? address.port : 0;
  return {
    base: `http://127.0.0.1:${port}`,
    tokenA: signToken(callerA, { ttlSeconds: 300 }),
    tokenB: signToken(callerB, { ttlSeconds: 300 }),
  };
}

function auth(token: string) {
  return { authorization: `Bearer ${token}`, "content-type": "application/json" };
}

async function send(base: string, token: string, key: string) {
  return fetch(`${base}/v1/messages`, {
    method: "POST",
    headers: auth(token),
    body: JSON.stringify({ conversation_key: CONVERSATION_KEY, text: "hi", idempotency_key: key }),
  });
}

type AuditItem = { action: string; caller: string; decision: string; error_code: string | null };

async function listAudit(base: string, token: string): Promise<AuditItem[]> {
  const res = await fetch(`${base}/v1/audit?limit=100`, { headers: { authorization: `Bearer ${token}` } });
  return ((await res.json()) as { items: AuditItem[] }).items;
}

describe("rest rate limit", () => {
  test("超过调用方能力阈值返回 429，并写 DENY 审计", async () => {
    const { base, tokenA } = await setup({ "message.send": 2 });

    expect((await send(base, tokenA, "k1")).status).toBe(200);
    expect((await send(base, tokenA, "k2")).status).toBe(200);
    const limited = await send(base, tokenA, "k3");
    expect(limited.status).toBe(429);
    expect(limited.headers.get("retry-after")).toBeTruthy();
    expect(((await limited.json()) as { code: string }).code).toBe("RATE_LIMITED");

    const audit = await listAudit(base, tokenA);
    const row = audit.find((item) => item.error_code === "RATE_LIMITED");
    expect(row).toBeTruthy();
    expect(row!.caller).toBe(callerA.id);
    expect(row!.decision).toBe("DENY");
  });

  test("限流按调用方隔离", async () => {
    const { base, tokenA, tokenB } = await setup({ "message.send": 1 });
    expect((await send(base, tokenA, "a1")).status).toBe(200);
    expect((await send(base, tokenA, "a2")).status).toBe(429);
    expect((await send(base, tokenB, "b1")).status).toBe(200);
  });

  test("不同能力使用独立桶", async () => {
    const { base, tokenA } = await setup({ "message.send": 1 });
    expect((await send(base, tokenA, "x1")).status).toBe(200);
    expect((await send(base, tokenA, "x2")).status).toBe(429);

    const audit = await fetch(`${base}/v1/audit?limit=5`, { headers: auth(tokenA) });
    expect(audit.status).toBe(200);
  });

  test("主动推送使用独立阈值", async () => {
    const { base, tokenA } = await setup({ "message.push": 1 });
    const push = (key: string) =>
      fetch(`${base}/v1/messages/push`, {
        method: "POST",
        headers: auth(tokenA),
        body: JSON.stringify({ users: ["zhangsan"], text: "通知", idempotency_key: key }),
      });

    expect((await push("p1")).status).toBe(409);
    expect((await push("p2")).status).toBe(429);
  });

  test("阈值配置为 0 表示不限制", async () => {
    const { base, tokenA } = await setup({ "message.send": 0 });
    expect((await send(base, tokenA, "z1")).status).toBe(200);
    expect((await send(base, tokenA, "z2")).status).toBe(200);
    expect((await send(base, tokenA, "z3")).status).toBe(200);
  });
});
