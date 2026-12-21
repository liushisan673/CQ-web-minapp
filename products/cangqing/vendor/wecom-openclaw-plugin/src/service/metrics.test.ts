import { WecomCrypto } from "@wecom/aibot-node-sdk";
import { afterEach, beforeEach, describe, expect, test } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { InboundIngestor } from "./inbound.js";
import { computeAlerts, MetricsRegistry, metrics } from "./metrics.js";
import { createRestServer } from "./rest.js";
import { Store } from "./store.js";
import { createTools } from "./tools.js";
import { signToken } from "./token.js";
import type { WeComClient } from "./wecom-client.js";

const CORP_ID = "ww_metrics_corp";
const TOKEN = "metrics_callback_token";
const AES_KEY = "e".repeat(43);

const admin = {
  id: "ops-admin",
  secret: "0123456789abcdef0123456789abcdef",
  scopes: ["admin.manage", "audit.read"],
};
const reader = {
  id: "metrics-reader",
  secret: "fedcba9876543210fedcba9876543210",
  scopes: ["audit.read"],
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
    callers: [admin, reader],
    mcpStdioCaller: "local",
  };
}

function signedCallback(msgId: string) {
  const wc = new WecomCrypto(TOKEN, AES_KEY, CORP_ID);
  const timestamp = String(Math.floor(Date.now() / 1000));
  const nonce = "nonce_metrics";
  const inner = `<xml>
<ToUserName><![CDATA[${CORP_ID}]]></ToUserName>
<FromUserName><![CDATA[zhangsan]]></FromUserName>
<CreateTime>${timestamp}</CreateTime>
<MsgType><![CDATA[text]]></MsgType>
<Content><![CDATA[指标测试]]></Content>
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

async function setup() {
  const config = makeConfig();
  const store = new Store(openDatabase(":memory:"));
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
  return {
    base: `http://127.0.0.1:${port}`,
    config,
    store,
    adminToken: signToken(admin, { ttlSeconds: 300 }),
    readerToken: signToken(reader, { ttlSeconds: 300 }),
  };
}

function auth(token: string) {
  return { authorization: `Bearer ${token}` };
}

describe("metrics registry", () => {
  beforeEach(() => {
    metrics.reset();
  });

  test("计数器与直方图快照", () => {
    const registry = new MetricsRegistry();
    registry.inc("demo_total", { result: "ok" });
    registry.inc("demo_total", { result: "ok" });
    expect(registry.counter("demo_total", { result: "ok" })).toBe(2);

    registry.observe("demo_ms", 10);
    registry.observe("demo_ms", 20);
    const histogram = registry.histogram("demo_ms");
    expect(histogram.count).toBe(2);
    expect(histogram.p50).toBe(10);
    expect(histogram.p95).toBe(20);
    expect(histogram.max).toBe(20);

    const text = registry.toPrometheus();
    expect(text).toContain('demo_total{result="ok"} 2');
    expect(text).toContain("# TYPE demo_ms summary");
    expect(text).toContain('demo_ms{quantile="0.95"} 20');
  });

  test("告警按队列与回调时延生成", () => {
    const alerts = computeAlerts(
      { inbound: { PENDING: 200 }, delivery: { DEAD: 2 }, outbound: { DEAD: 0 } },
      { histograms: { wecom_callback_duration_ms: { count: 3, avg: 1500, p50: 1400, p95: 1600, p99: 1600, max: 1600 } } },
    );
    const codes = alerts.map((alert) => alert.code);
    expect(codes).toContain("INBOUND_BACKLOG");
    expect(codes).toContain("DELIVERY_DEAD_LETTER");
    expect(codes).toContain("CALLBACK_SLOW");
    expect(codes).not.toContain("OUTBOUND_DEAD_LETTER");
  });

  test("回调写入指标，/v1/status 暴露指标与告警，/metrics 返回文本", async () => {
    const { base, config, store, adminToken, readerToken } = await setup();

    const { body, query } = signedCallback("METRICS_MSG_1");
    const callbackRes = await fetch(`${base}${config.callbackPath}?${query.toString()}`, {
      method: "POST",
      body,
    });
    expect(callbackRes.status).toBe(200);

    // 制造一条死信投递，验证告警
    const subscription = store.createSubscription(
      "http://127.0.0.1:1/hook",
      "metrics_subscription_secret",
      ["wecom.message.received"],
    );
    const delivery = store.createDelivery({
      subscriptionId: subscription.id,
      eventId: "evt_dead",
      eventType: "wecom.message.received",
      url: "http://127.0.0.1:1/hook",
      secret: "metrics_subscription_secret",
      body: "{}",
      maxAttempts: 1,
    });
    store.claimDeliveries(10, 1000);
    store.failDelivery(delivery.id, "boom");

    const statusRes = await fetch(`${base}/v1/status`, { headers: auth(adminToken) });
    expect(statusRes.status).toBe(200);
    const status = (await statusRes.json()) as {
      stats: { delivery: Record<string, number> };
      metrics: {
        counters: Record<string, number>;
        histograms: Record<string, { count: number; p95: number }>;
      };
      alerts: { code: string }[];
    };
    expect(status.metrics.counters['wecom_callback_total{result="success"}']).toBe(1);
    expect(status.metrics.histograms["wecom_callback_duration_ms"]!.count).toBe(1);
    expect(status.stats.delivery.DEAD).toBe(1);
    expect(status.alerts.map((alert) => alert.code)).toContain("DELIVERY_DEAD_LETTER");

    const prometheus = await fetch(`${base}/metrics`, { headers: auth(adminToken) });
    expect(prometheus.status).toBe(200);
    const text = await prometheus.text();
    expect(text).toContain('wecom_callback_total{result="success"} 1');
    expect(text).toContain("# TYPE wecom_callback_duration_ms summary");

    const denied = await fetch(`${base}/metrics`, { headers: auth(readerToken) });
    expect(denied.status).toBe(403);

    const anonymous = await fetch(`${base}/metrics`);
    expect(anonymous.status).toBe(401);
  });
});
