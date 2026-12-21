import { describe, expect, test } from "vitest";
import { loadConfig, type ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import {
  createSetupService,
  ensureBootstrapOwner,
  resolveEffectiveConfig,
} from "./setup.js";
import { Store } from "./store.js";

function makeStore(): Store {
  return new Store(openDatabase(":memory:"));
}

describe("首次接入配置", () => {
  test("无调用方时生成引导 owner，setup 码只能兑换一次", () => {
    const store = makeStore();
    const base = loadConfig({});
    expect(ensureBootstrapOwner(base, store)).toBe(true);
    expect(ensureBootstrapOwner(base, store)).toBe(false);

    let config = resolveEffectiveConfig(base, store);
    const setup = createSetupService({
      store,
      baseConfig: base,
      getConfig: () => config,
      applyConfig: (next) => {
        config = next;
      },
    });

    expect(setup.status().callers.map((caller) => caller.id)).toEqual(["owner"]);
    const bootstrap = setup.bootstrap();
    expect(bootstrap?.code).toBeTruthy();
    const exchanged = setup.exchange(bootstrap!.code);
    expect(exchanged?.caller_id).toBe("owner");
    expect(exchanged?.token.split(".")).toHaveLength(3);
    expect(setup.exchange(bootstrap!.code)).toBeUndefined();
  });

  test("已有调用方时不生成引导 owner", () => {
    const store = makeStore();
    const base = loadConfig({
      WECOM_SERVICE_CALLERS: JSON.stringify([
        { id: "partner", secret: "0123456789abcdef0123456789abcdef", scopes: ["message.send"] },
      ]),
    });
    expect(ensureBootstrapOwner(base, store)).toBe(false);
    expect(resolveEffectiveConfig(base, store).callers.map((caller) => caller.id)).toEqual([
      "partner",
    ]);
  });

  test("save 覆盖 env、热更新配置且密钥只回显掩码", () => {
    const store = makeStore();
    const base = loadConfig({ WECOM_TENANT_ID: "env_tenant" });
    ensureBootstrapOwner(base, store);
    let config = resolveEffectiveConfig(base, store);
    const applied: ServiceConfig[] = [];
    const setup = createSetupService({
      store,
      baseConfig: base,
      getConfig: () => config,
      applyConfig: (next) => {
        applied.push(next);
        config = next;
      },
    });

    const status = setup.save(
      {
        corp_id: "ww_smoke",
        agent_id: "1000003",
        app_secret: "super_secret_value",
        callback_token: "callback_token_value",
        encoding_aes_key: "a".repeat(43),
        tenant_id: "db_tenant",
      },
      "owner",
    );

    expect(status.configured).toBe(true);
    expect(status.channels.app).toEqual({ configured: true, inbound: true });
    expect(status.tenant_id).toBe("db_tenant");
    expect(status.links.callback_url).toBe("/wecom/callback");
    const secretField = status.groups
      .flatMap((group) => group.fields)
      .find((field) => field.key === "app_secret");
    expect(secretField?.value).not.toContain("super_secret_value");
    expect(secretField?.source).toBe("db");
    expect(JSON.stringify(status)).not.toContain("super_secret_value");

    expect(config.corpId).toBe("ww_smoke");
    expect(config.agentId).toBe(1000003);
    expect(applied).toHaveLength(1);

    // 空字符串表示删除覆盖，回落到 env
    const cleared = setup.save({ tenant_id: "" }, "owner");
    expect(cleared.tenant_id).toBe("env_tenant");
  });

  test("非法值不会写库", () => {
    const store = makeStore();
    const base = loadConfig({});
    ensureBootstrapOwner(base, store);
    const setup = createSetupService({
      store,
      baseConfig: base,
      getConfig: () => resolveEffectiveConfig(base, store),
      applyConfig: () => undefined,
    });

    expect(() => setup.save({ unknown_key: "x" }, "owner")).toThrow(/未知配置项/);
    expect(() => setup.save({ encoding_aes_key: "short" }, "owner")).toThrow(/43 位/);
    expect(store.getSetting("encoding_aes_key")).toBeUndefined();
  });

  test("save callers 时 secret 留空沿用旧密钥（结构化编辑器语义）", () => {
    const store = makeStore();
    const base = loadConfig({});
    ensureBootstrapOwner(base, store);
    let config = resolveEffectiveConfig(base, store);
    const setup = createSetupService({
      store,
      baseConfig: base,
      getConfig: () => config,
      applyConfig: (next) => {
        config = next;
      },
    });

    const oldSecret = "0123456789abcdef0123456789abcdef";
    setup.save(
      { callers: [{ id: "partner", secret: oldSecret, scopes: ["message.send"] }] },
      "owner",
    );
    expect(config.callers.find((caller) => caller.id === "partner")?.secret).toBe(oldSecret);

    // 只改能力范围、secret 留空：沿用旧密钥，不会因为掩码回显把凭据清掉
    const status = setup.save(
      { callers: [{ id: "partner", scopes: ["doc.read"] }] },
      "owner",
    );
    const partner = config.callers.find((caller) => caller.id === "partner");
    expect(partner?.secret).toBe(oldSecret);
    expect(partner?.scopes).toEqual(["doc.read"]);
    expect(JSON.stringify(status)).not.toContain(oldSecret);

    // 新调用方不填 secret 应被拒绝
    expect(() =>
      setup.save({ callers: [{ id: "newbie", scopes: ["message.send"] }] }, "owner"),
    ).toThrow(/secret/);
  });

  test("只有引导 owner 时拒绝吊销引导凭据", () => {
    const store = makeStore();
    const base = loadConfig({});
    ensureBootstrapOwner(base, store);
    const setup = createSetupService({
      store,
      baseConfig: base,
      getConfig: () => resolveEffectiveConfig(base, store),
      applyConfig: () => undefined,
    });
    expect(() => setup.revokeOwner("owner")).toThrow(/admin.manage/);
  });
});
