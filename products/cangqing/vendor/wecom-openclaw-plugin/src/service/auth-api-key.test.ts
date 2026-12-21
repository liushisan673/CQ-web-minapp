import { describe, expect, test } from "vitest";
import { authenticateRequest } from "./auth.js";
import type { ServiceConfig } from "./config.js";
import { signToken } from "./token.js";

const caller = {
  id: "partner",
  secret: "0123456789abcdef0123456789abcdef",
  scopes: ["admin.manage"],
  apiKey: "api_key_1234567890",
  mtlsSubject: "partner.example.com",
};

function makeConfig(overrides: Partial<ServiceConfig> = {}): ServiceConfig {
  return {
    enabled: true,
    host: "127.0.0.1",
    port: 0,
    dbPath: ":memory:",
    callbackPath: "/wecom/callback",
    tenantId: "tenant_1",
    corpId: "ww_auth",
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
    ...overrides,
  };
}

describe("API Key 与 mTLS 认证", () => {
  test("API Key 认证返回调用方权限", () => {
    const auth = authenticateRequest({ apiKey: caller.apiKey }, makeConfig(), "req_key_1");
    expect(auth).toMatchObject({
      callerId: "partner",
      scopes: ["admin.manage"],
      authMethod: "api_key",
    });
  });

  test("错误 API Key 返回 UNAUTHENTICATED", () => {
    expect(() =>
      authenticateRequest({ apiKey: "wrong_key_123456" }, makeConfig(), "req_key_2"),
    ).toThrow(/API Key 无效/);
  });

  test("Bearer 与 API Key 同时出现视为冲突", () => {
    const token = signToken(caller, { ttlSeconds: 300 });
    expect(() =>
      authenticateRequest(
        { authorization: `Bearer ${token}`, apiKey: caller.apiKey },
        makeConfig(),
        "req_key_3",
      ),
    ).toThrow(/只能使用一种认证方式/);
  });

  test("开启信任后 mTLS 主体可认证", () => {
    const auth = authenticateRequest(
      { mtlsSubject: caller.mtlsSubject },
      makeConfig({ trustMtlsHeader: true }),
      "req_mtls_1",
    );
    expect(auth).toMatchObject({
      callerId: "partner",
      authMethod: "mtls",
    });
  });

  test("未开启信任时忽略/拒绝 mTLS 主体", () => {
    expect(() =>
      authenticateRequest(
        { mtlsSubject: caller.mtlsSubject },
        makeConfig({ trustMtlsHeader: false }),
        "req_mtls_2",
      ),
    ).toThrow(/mTLS 认证未启用/);
  });

  test("未知 mTLS 主体返回 UNAUTHENTICATED", () => {
    expect(() =>
      authenticateRequest(
        { mtlsSubject: "unknown.example.com" },
        makeConfig({ trustMtlsHeader: true }),
        "req_mtls_3",
      ),
    ).toThrow(/mTLS 主体未授权/);
  });

  test("Bearer 认证优先，mTLS 头不会造成冲突", () => {
    const token = signToken(caller, { ttlSeconds: 300 });
    const auth = authenticateRequest(
      { authorization: `Bearer ${token}`, mtlsSubject: caller.mtlsSubject },
      makeConfig({ trustMtlsHeader: true }),
      "req_mtls_4",
    );
    expect(auth.authMethod).toBe("jwt");
  });
});
