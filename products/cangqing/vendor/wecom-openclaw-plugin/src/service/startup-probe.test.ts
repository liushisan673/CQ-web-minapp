import { describe, expect, test } from "vitest";
import type { ServiceConfig } from "./config.js";
import { probeSubscriptionUrl, runStartupProbe, startupProbeEnabled } from "./startup-probe.js";

function makeConfig(overrides: Partial<ServiceConfig> = {}): ServiceConfig {
  return {
    enabled: true,
    host: "127.0.0.1",
    port: 0,
    dbPath: ":memory:",
    callbackPath: "/wecom/callback",
    tenantId: "tenant_1",
    corpId: "ww_corp",
    agentId: 1000002,
    appSecret: "app_secret",
    callbackToken: "token",
    encodingAESKey: "a".repeat(43),
    dedupeTtlHours: 72,
    callbackMaxSkewSeconds: 300,
    maxInboundPerMinute: 30,
    subscriptionMaxAttempts: 2,
    subscriptionTimeoutMs: 2000,
    allowInsecureSubscriptions: false,
    callers: [],
    mcpStdioCaller: "local",
    ...overrides,
  };
}

function jsonFetch(handler: (url: string) => unknown): typeof fetch {
  return (async (input: string | URL | Request) => {
    const url = String(input);
    return new Response(JSON.stringify(handler(url)), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
}

describe("startup probe", () => {
  test("startupProbeEnabled：enabled 且凭据齐全时开启，off 关闭", () => {
    expect(startupProbeEnabled(makeConfig())).toBe(true);
    expect(startupProbeEnabled(makeConfig({ startupProbe: "off" }))).toBe(false);
    expect(startupProbeEnabled(makeConfig({ enabled: false }))).toBe(false);
    expect(startupProbeEnabled(makeConfig({ appSecret: "" }))).toBe(false);
  });

  test("gettoken 与 agent/get 均成功时 ok", async () => {
    const urls: string[] = [];
    const result = await runStartupProbe(makeConfig(), (input) => {
      const url = String(input);
      urls.push(url);
      if (url.includes("/cgi-bin/gettoken")) {
        return jsonFetch(() => ({ errcode: 0, access_token: "tok" }))(input);
      }
      return jsonFetch(() => ({ errcode: 0, agentid: 1000002 }))(input);
    });
    expect(result.ok).toBe(true);
    expect(result.steps.map((step) => step.name)).toEqual(["gettoken", "agent_get"]);
    expect(urls[1]).toContain("agentid=1000002");
  });

  test("gettoken 失败时跳过 agent/get 并标记失败", async () => {
    const result = await runStartupProbe(
      makeConfig(),
      jsonFetch(() => ({ errcode: 40013, errmsg: "invalid corpid" })),
    );
    expect(result.ok).toBe(false);
    expect(result.steps[0]).toMatchObject({ name: "gettoken", ok: false });
    expect(result.steps[1]).toMatchObject({ name: "agent_get", ok: false, detail: expect.stringContaining("skipped") });
  });

  test("agent/get 失败（如可信 IP 未配置）时整体失败", async () => {
    const result = await runStartupProbe(makeConfig(), (input) => {
      const url = String(input);
      if (url.includes("/cgi-bin/gettoken")) {
        return jsonFetch(() => ({ errcode: 0, access_token: "tok" }))(input);
      }
      return jsonFetch(() => ({ errcode: 60020, errmsg: "not allow to access from your ip" }))(input);
    });
    expect(result.ok).toBe(false);
    expect(result.steps[1]).toMatchObject({ name: "agent_get", ok: false, detail: expect.stringContaining("60020") });
  });

  test("网络错误按失败处理，不抛异常", async () => {
    const result = await runStartupProbe(makeConfig(), (async () => {
      throw new Error("network down");
    }) as typeof fetch);
    expect(result.ok).toBe(false);
    expect(result.steps[0]).toMatchObject({ name: "gettoken", ok: false, detail: "network down" });
  });
});

describe("subscription probe", () => {
  test("HEAD 可达时直接返回", async () => {
    const methods: string[] = [];
    const result = await probeSubscriptionUrl("https://hook.example/x", (async (_input, init) => {
      methods.push(String(init?.method ?? "GET"));
      return new Response(null, { status: 200 });
    }) as typeof fetch);
    expect(result).toEqual({ reachable: true });
    expect(methods).toEqual(["HEAD"]);
  });

  test("HEAD 失败退 GET，GET 响应即算可达", async () => {
    const methods: string[] = [];
    const result = await probeSubscriptionUrl("https://hook.example/x", (async (_input, init) => {
      methods.push(String(init?.method ?? "GET"));
      if (init?.method === "HEAD") throw new Error("HEAD not supported");
      return new Response("ok", { status: 200 });
    }) as typeof fetch);
    expect(result).toEqual({ reachable: true });
    expect(methods).toEqual(["HEAD", "GET"]);
  });

  test("网络错误返回不可达，不抛异常", async () => {
    const result = await probeSubscriptionUrl("https://hook.example/x", (async () => {
      throw new Error("dns failure");
    }) as typeof fetch);
    expect(result).toMatchObject({ reachable: false, error: "dns failure" });
  });

  test("对端 5xx 也算可达（有 HTTP 响应即连通）", async () => {
    const result = await probeSubscriptionUrl(
      "https://hook.example/x",
      (async () => new Response("err", { status: 500 })) as typeof fetch,
    );
    expect(result).toEqual({ reachable: true });
  });
});
