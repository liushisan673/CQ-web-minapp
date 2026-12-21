import crypto from "node:crypto";
import { createServer } from "node:http";
import { afterEach, describe, expect, test } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { ServiceError } from "./errors.js";
import { InboundIngestor } from "./inbound.js";
import { createRestServer } from "./rest.js";
import { createSecretCipher, parseEncryptionKey } from "./secret-cipher.js";
import { Store } from "./store.js";
import { createTools } from "./tools.js";
import { signToken } from "./token.js";
import type { WeComClient } from "./wecom-client.js";
import { DispatchWorker } from "./worker.js";

const KEY = crypto.randomBytes(32).toString("base64");
const admin = {
  id: "ops-admin",
  secret: "0123456789abcdef0123456789abcdef",
  scopes: ["admin.manage", "audit.read"],
};

function makeConfig(): ServiceConfig {
  return {
    enabled: true,
    host: "127.0.0.1",
    port: 0,
    dbPath: ":memory:",
    callbackPath: "/wecom/callback",
    tenantId: "tenant_1",
    corpId: "ww_secret_corp",
    agentId: 1000002,
    appSecret: "app_secret",
    callbackToken: "token",
    encodingAESKey: "a".repeat(43),
    dedupeTtlHours: 72,
    callbackMaxSkewSeconds: 300,
    maxInboundPerMinute: 30,
    subscriptionMaxAttempts: 1,
    subscriptionTimeoutMs: 2000,
    allowInsecureSubscriptions: true,
    callers: [admin],
    mcpStdioCaller: "local",
  };
}

const closers: (() => Promise<void>)[] = [];
afterEach(async () => {
  await Promise.all(closers.splice(0).map((close) => close()));
});

function readSecret(db: ReturnType<typeof openDatabase>, table: "subscription" | "delivery", id: string) {
  return (db.prepare(`SELECT secret FROM ${table} WHERE id = ?`).get(id) as { secret: string }).secret;
}

describe("secret cipher", () => {
  test("加解密往返、格式与随机 IV", () => {
    const cipher = createSecretCipher(KEY);
    const first = cipher.encrypt("plain-text");
    const second = cipher.encrypt("plain-text");
    expect(first.startsWith("enc:v1:")).toBe(true);
    expect(first).not.toBe(second);
    expect(cipher.isEncrypted(first)).toBe(true);
    expect(cipher.decrypt(first)).toBe("plain-text");
    expect(cipher.decrypt(second)).toBe("plain-text");
    // 历史明文原样返回
    expect(cipher.decrypt("legacy-plain")).toBe("legacy-plain");
  });

  test("密钥长度错误或密钥不匹配时明确失败", () => {
    expect(() => parseEncryptionKey("too-short")).toThrow(/32 字节/);
    expect(() => createSecretCipher("too-short")).toThrow(/32 字节/);

    const cipher = createSecretCipher(KEY);
    const other = createSecretCipher(crypto.randomBytes(32).toString("base64"));
    const encrypted = cipher.encrypt("plain-text");
    try {
      other.decrypt(encrypted);
      throw new Error("should not reach");
    } catch (err) {
      expect((err as ServiceError).code).toBe("SECRET_DECRYPT_FAILED");
    }
  });

  test("未配置密钥时保持明文行为", () => {
    const cipher = createSecretCipher();
    expect(cipher.enabled).toBe(false);
    expect(cipher.encrypt("plain")).toBe("plain");
    expect(cipher.decrypt("plain")).toBe("plain");

    const store = new Store(openDatabase(":memory:"));
    const sub = store.createSubscription(
      "http://127.0.0.1:1/hook",
      "plain-secret-123456",
      ["wecom.message.received"],
    );
    expect(store.getSubscription(sub.id)!.secret).toBe("plain-secret-123456");
    expect(store.migrateSecrets()).toEqual({ subscriptions: 0, deliveries: 0 });
  });

  test("配置密钥后订阅与投递落库均为密文，读取时透明解密", () => {
    const db = openDatabase(":memory:");
    const store = new Store(db, createSecretCipher(KEY));

    const sub = store.createSubscription(
      "http://127.0.0.1:1/hook",
      "api-secret-123456",
      ["wecom.message.received"],
    );
    expect(sub.secret).toBe("api-secret-123456");
    const storedSub = readSecret(db, "subscription", sub.id);
    expect(storedSub.startsWith("enc:v1:")).toBe(true);
    expect(storedSub).not.toContain("api-secret");
    expect(store.getSubscription(sub.id)!.secret).toBe("api-secret-123456");
    expect(store.listSubscriptions()[0]!.secret).toBe("api-secret-123456");

    const delivery = store.createDelivery({
      subscriptionId: sub.id,
      eventId: "evt_1",
      eventType: "wecom.message.received",
      url: "http://127.0.0.1:1/hook",
      secret: "api-secret-123456",
      body: "{}",
      maxAttempts: 1,
    });
    const storedDelivery = readSecret(db, "delivery", delivery.id);
    expect(storedDelivery.startsWith("enc:v1:")).toBe(true);
    expect(storedDelivery).not.toContain("api-secret");

    const claimed = store.claimDeliveries(10, 1000);
    expect(claimed).toHaveLength(1);
    expect(claimed[0]!.secret).toBe("api-secret-123456");
  });

  test("订阅接口不返回 secret，创建时仅返回一次", async () => {
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"), createSecretCipher(KEY));
    const ingestor = new InboundIngestor(config, store);
    const client = { sendMessage: async () => ({ chunks: 1 }) } as unknown as WeComClient;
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
    const base = `http://127.0.0.1:${port}`;
    const token = signToken(admin, { ttlSeconds: 300 });
    const headers = { authorization: `Bearer ${token}`, "content-type": "application/json" };

    const created = await fetch(`${base}/v1/subscriptions`, {
      method: "POST",
      headers,
      body: JSON.stringify({
        url: "http://127.0.0.1:1/hook",
        secret: "api-secret-123456",
        event_types: ["wecom.message.received"],
      }),
    });
    expect(created.status).toBe(201);
    expect(((await created.json()) as { secret: string }).secret).toBe("api-secret-123456");

    const list = await fetch(`${base}/v1/subscriptions`, { headers });
    const listBody = (await list.json()) as { items: Record<string, unknown>[] };
    expect(listBody.items).toHaveLength(1);
    expect(listBody.items[0]).not.toHaveProperty("secret");
    expect(JSON.stringify(listBody)).not.toContain("api-secret");
  });

  test("worker 用解密后的 secret 签名，订阅方可按原 secret 验证", async () => {
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"), createSecretCipher(KEY));
    const secret = "worker-secret-123456";
    let received: { body: string; headers: Record<string, string | string[] | undefined> } | null = null;

    const subscriber = createServer((req, res) => {
      const chunks: Buffer[] = [];
      req.on("data", (chunk: Buffer) => chunks.push(chunk));
      req.on("end", () => {
        received = { body: Buffer.concat(chunks).toString("utf8"), headers: req.headers };
        res.statusCode = 200;
        res.end("ok");
      });
    });
    await new Promise<void>((resolve) => subscriber.listen(0, "127.0.0.1", resolve));
    closers.push(
      () =>
        new Promise<void>((resolve) => {
          subscriber.close(() => resolve());
        }),
    );
    const address = subscriber.address();
    const port = typeof address === "object" && address ? address.port : 0;

    const subscription = store.createSubscription(
      `http://127.0.0.1:${port}/hook`,
      secret,
      ["wecom.message.received"],
    );
    store.insertInboundJob({
      dedupeKey: "dedupe_1",
      corpId: config.corpId,
      externalUserId: "zhangsan",
      conversationKey: "wecom:ww_secret_corp:user:zhangsan",
      msgType: "text",
      payload: JSON.stringify({ event_id: "in_1", event_type: "wecom.message.received" }),
      maxAttempts: 1,
    });

    const worker = new DispatchWorker(config, store);
    await worker.tick();
    expect(received).not.toBeNull();
    const captured = received as unknown as {
      body: string;
      headers: Record<string, string | string[] | undefined>;
    };
    const timestamp = String(captured.headers["x-wecom-timestamp"]);
    const expected =
      "sha256=" + crypto.createHmac("sha256", secret).update(`${timestamp}.${captured.body}`).digest("hex");
    expect(captured.headers["x-wecom-signature"]).toBe(expected);
  });

  test("migrateSecrets 把历史明文加密且幂等", () => {
    const db = openDatabase(":memory:");
    const legacy = new Store(db);
    const sub = legacy.createSubscription(
      "http://127.0.0.1:1/hook",
      "legacy-secret-123456",
      ["wecom.message.received"],
    );
    const delivery = legacy.createDelivery({
      subscriptionId: sub.id,
      eventId: "evt_legacy",
      eventType: "wecom.message.received",
      url: "http://127.0.0.1:1/hook",
      secret: "legacy-secret-123456",
      body: "{}",
      maxAttempts: 1,
    });
    expect(readSecret(db, "subscription", sub.id)).toBe("legacy-secret-123456");
    expect(readSecret(db, "delivery", delivery.id)).toBe("legacy-secret-123456");

    const secure = new Store(db, createSecretCipher(KEY));
    expect(secure.migrateSecrets()).toEqual({ subscriptions: 1, deliveries: 1 });
    expect(readSecret(db, "subscription", sub.id).startsWith("enc:v1:")).toBe(true);
    expect(readSecret(db, "delivery", delivery.id).startsWith("enc:v1:")).toBe(true);
    expect(secure.migrateSecrets()).toEqual({ subscriptions: 0, deliveries: 0 });

    expect(secure.getSubscription(sub.id)!.secret).toBe("legacy-secret-123456");
    expect(secure.claimDeliveries(10, 1000)[0]!.secret).toBe("legacy-secret-123456");
  });
});
