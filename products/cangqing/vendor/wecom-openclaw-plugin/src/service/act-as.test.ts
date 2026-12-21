import { describe, expect, test } from "vitest";
import { ACT_AS_SCOPE, authenticate } from "./auth.js";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { Store } from "./store.js";
import { signToken } from "./token.js";

const caller = {
  id: "ai-platform",
  secret: "0123456789abcdef0123456789abcdef",
  scopes: ["admin.manage", ACT_AS_SCOPE],
};

function makeConfig(callers = [caller]): ServiceConfig {
  return {
    enabled: true,
    host: "127.0.0.1",
    port: 0,
    dbPath: ":memory:",
    callbackPath: "/wecom/callback",
    tenantId: "tenant_1",
    corpId: "ww_act_as",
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
    callers,
    mcpStdioCaller: "local",
  };
}

function setup() {
  const config = makeConfig();
  const store = new Store(openDatabase(":memory:"));
  store.createBinding("zhangsan", "subject_1");
  return { config, store };
}

describe("act_as 委托授权", () => {
  test("有权限且主体已绑定时放行并写审计", () => {
    const { config, store } = setup();
    const token = signToken(caller, { actAs: "subject_1", ttlSeconds: 300 });

    const auth = authenticate(`Bearer ${token}`, config, "req_act_1", store);

    expect(auth.actAs).toBe("subject_1");
    expect(auth.callerId).toBe("ai-platform");
    expect(store.listAudit({ limit: 10 }).map((row) => row.action)).toContain(
      "ACT_AS_AUTHENTICATED",
    );
  });

  test("无 act_as 时保持普通调用", () => {
    const { config, store } = setup();
    const token = signToken(caller, { ttlSeconds: 300 });
    const auth = authenticate(`Bearer ${token}`, config, "req_act_2", store);
    expect(auth.actAs).toBeUndefined();
  });

  test("调用方未被授予 identity.act_as 时拒绝", () => {
    const limited = { ...caller, scopes: ["admin.manage"] };
    const config = makeConfig([limited]);
    const store = new Store(openDatabase(":memory:"));
    store.createBinding("zhangsan", "subject_1");
    const token = signToken(limited, { actAs: "subject_1", scopes: ["admin.manage"] });

    expect(() => authenticate(`Bearer ${token}`, config, "req_act_3", store)).toThrow(
      /identity\.act_as/,
    );
  });

  test("令牌未请求 identity.act_as 时拒绝", () => {
    const { config, store } = setup();
    const token = signToken(caller, {
      actAs: "subject_1",
      scopes: ["admin.manage"],
    });

    expect(() => authenticate(`Bearer ${token}`, config, "req_act_4", store)).toThrow(
      /identity\.act_as/,
    );
  });

  test("主体未绑定返回 IDENTITY_UNBOUND", () => {
    const { config, store } = setup();
    const token = signToken(caller, { actAs: "subject_missing", ttlSeconds: 300 });

    try {
      authenticate(`Bearer ${token}`, config, "req_act_5", store);
      throw new Error("应该拒绝");
    } catch (err) {
      expect(err).toMatchObject({
        code: "IDENTITY_UNBOUND",
        details: { caller_id: "ai-platform", act_as: "subject_missing" },
      });
    }
  });
});
