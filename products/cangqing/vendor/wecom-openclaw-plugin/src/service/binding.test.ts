import { describe, expect, test } from "vitest";
import { autoBindingSubject, renderSubjectId, resolveInboundBinding } from "./binding.js";
import { loadConfig, type ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { Store } from "./store.js";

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
    callbackToken: "callback_token",
    encodingAESKey: "a".repeat(43),
    dedupeTtlHours: 72,
    callbackMaxSkewSeconds: 300,
    maxInboundPerMinute: 30,
    subscriptionMaxAttempts: 5,
    subscriptionTimeoutMs: 2000,
    allowInsecureSubscriptions: true,
    callers: [],
    mcpStdioCaller: "local",
    ...overrides,
  };
}

function setup(overrides: Partial<ServiceConfig> = {}) {
  const config = makeConfig(overrides);
  const store = new Store(openDatabase(":memory:"));
  return { config, store };
}

describe("身份自动绑定", () => {
  test("strict 模式不自动建绑定", () => {
    const { config, store } = setup();
    const binding = resolveInboundBinding({
      config,
      store,
      externalUserId: "zhangsan",
      requestId: "req_1",
      caller: "wecom",
      channel: "app",
    });
    expect(binding).toBeUndefined();
    expect(store.listBindings()).toHaveLength(0);
  });

  test("auto 模式首次消息按默认模板（userid）建绑定并写审计", () => {
    const { config, store } = setup({ bindingMode: "auto" });
    const binding = resolveInboundBinding({
      config,
      store,
      externalUserId: "zhangsan",
      requestId: "req_2",
      caller: "wecom",
      channel: "app",
    });
    expect(binding).toMatchObject({ external_user_id: "zhangsan", subject_id: "zhangsan", status: "ACTIVE" });
    const audits = store.listAudit({ action: "CHANNEL_BINDING_AUTO_CREATED", limit: 10 });
    expect(audits).toHaveLength(1);
    expect(audits[0]).toMatchObject({ request_id: "req_2", caller: "wecom", decision: "ALLOW" });
  });

  test("模板支持 corpId 与 tenantId 占位符", () => {
    const { config, store } = setup({
      bindingMode: "auto",
      bindingSubjectTemplate: "{tenantId}:{corpId}:{userid}",
    });
    const binding = resolveInboundBinding({
      config,
      store,
      externalUserId: "lisi",
      requestId: "req_3",
      caller: "wecom_bot",
      channel: "wecom_bot",
    });
    expect(binding?.subject_id).toBe("tenant_1:ww_corp:lisi");
  });

  test("已有绑定不被覆盖，也不重复写审计", () => {
    const { config, store } = setup({ bindingMode: "auto" });
    store.createBinding("wangwu", "subject_manual");
    const binding = resolveInboundBinding({
      config,
      store,
      externalUserId: "wangwu",
      requestId: "req_4",
      caller: "wecom",
      channel: "app",
    });
    expect(binding?.subject_id).toBe("subject_manual");
    expect(store.listAudit({ action: "CHANNEL_BINDING_AUTO_CREATED", limit: 10 })).toHaveLength(0);
  });

  test("ensureBinding 幂等：同一外部用户只保留一条", () => {
    const { store } = setup();
    const first = store.ensureBinding("zhaoliu", "subject_a");
    const second = store.ensureBinding("zhaoliu", "subject_b");
    expect(first.created).toBe(true);
    expect(second.created).toBe(false);
    expect(second.binding.id).toBe(first.binding.id);
    expect(second.binding.subject_id).toBe("subject_a");
    expect(store.listBindings()).toHaveLength(1);
  });

  test("renderSubjectId 清理首尾空白", () => {
    expect(renderSubjectId("  {userid}  ", { userid: "abc", corpId: "c", tenantId: "t" })).toBe("abc");
    expect(autoBindingSubject(makeConfig(), "abc")).toBeNull();
  });
});

describe("绑定配置校验", () => {
  test("WECOM_BINDING_MODE 非法值启动失败", () => {
    expect(() => loadConfig({ WECOM_BINDING_MODE: "loose" })).toThrow(/WECOM_BINDING_MODE/);
  });

  test("auto 模式模板缺少 {userid} 时启动失败", () => {
    expect(() =>
      loadConfig({ WECOM_BINDING_MODE: "auto", WECOM_BINDING_SUBJECT_TEMPLATE: "fixed_subject" }),
    ).toThrow(/必须包含 \{userid\}/);
  });

  test("auto 模式下默认模板可用", () => {
    const config = loadConfig({ WECOM_BINDING_MODE: "auto" });
    expect(config.bindingMode).toBe("auto");
    expect(config.bindingSubjectTemplate).toBe("{userid}");
  });
});
