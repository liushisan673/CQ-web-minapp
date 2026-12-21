import { describe, expect, test } from "vitest";
import type { AuthContext } from "./auth.js";
import type { BotContactClient } from "./bot-contact-http.js";
import {
  botContactScopeOfAction,
  createBotContactsCategoryTools,
  listBotContactToolActions,
} from "./bot-contacts-tools.js";
import { openDatabase } from "./db.js";
import { Store } from "./store.js";

function makeAuth(scopes: string[]): AuthContext {
  return { callerId: "caller_1", scopes, requestId: "req_bot_contacts" };
}

class FakeBotContact implements BotContactClient {
  calls: { tool: string; args: Record<string, unknown> }[] = [];

  async invoke(tool: string, args: Record<string, unknown>) {
    this.calls.push({ tool, args });
    return { errcode: 0, errmsg: "ok", users: [{ userid: "zhangsan", name: "张三" }] };
  }
}

function setup(options: { withClient?: boolean } = {}) {
  const store = new Store(openDatabase(":memory:"));
  const client = new FakeBotContact();
  const tools = createBotContactsCategoryTools({
    store,
    ...(options.withClient === false ? {} : { botContact: client }),
  });
  const tool = tools.find((item) => item.name === "bot-contacts")!;
  const call = (args: Record<string, unknown>, scopes = ["directory.read"]) =>
    tool.handler(args, { auth: makeAuth(scopes) });
  return { store, client, call };
}

describe("bot-contacts 工具", () => {
  test("动作清单与 scope", () => {
    expect(listBotContactToolActions()).toEqual(["users_search"]);
    expect(botContactScopeOfAction("users_search")).toBe("directory.read");
  });

  test("keywords 与 search_mode 原样透传给 contact_users_search", async () => {
    const { client, call } = setup();
    const result = (await call({
      action: "users_search",
      payload: { keywords: ["张三", "zhangsan"], search_mode: "list" },
    })) as Record<string, unknown>;

    expect(result.action).toBe("users_search");
    expect(client.calls[0]).toEqual({
      tool: "contact_users_search",
      args: { keywords: ["张三", "zhangsan"], search_mode: "list" },
    });
  });

  test("keywords 缺失、为空、超过 10 个或非字符串时拒绝", async () => {
    const { client, call } = setup();
    await expect(call({ action: "users_search", payload: {} })).rejects.toThrow("keywords");
    await expect(call({ action: "users_search", payload: { keywords: [] } })).rejects.toThrow(
      "非空数组",
    );
    await expect(
      call({ action: "users_search", payload: { keywords: Array.from({ length: 11 }, (_, i) => `k${i}`) } }),
    ).rejects.toThrow("最多 10 个");
    await expect(call({ action: "users_search", payload: { keywords: [""] } })).rejects.toThrow(
      "非空字符串",
    );
    await expect(
      call({ action: "users_search", payload: { keywords: ["张三"], search_mode: "all" } }),
    ).rejects.toThrow("search_mode");
    expect(client.calls).toHaveLength(0);
  });

  test("scope 不足时拒绝并留痕", async () => {
    const { call, store } = setup();
    await expect(
      call({ action: "users_search", payload: { keywords: ["张三"] } }, ["directory.write"]),
    ).rejects.toThrow("directory.read");

    const audits = store.listAudit({ requestId: "req_bot_contacts", limit: 20 });
    expect(
      audits.some((item) => item.action === "BOT_CONTACT_USERS_SEARCH" && item.result === "REJECTED"),
    ).toBe(true);
  });

  test("未配置通讯录客户端时返回 BOT_CONTACT_UNAVAILABLE", async () => {
    const { call } = setup({ withClient: false });
    await expect(
      call({ action: "users_search", payload: { keywords: ["张三"] } }),
    ).rejects.toMatchObject({ code: "BOT_CONTACT_UNAVAILABLE" });
  });

  test("不支持的 action 返回明确错误", async () => {
    const { call } = setup();
    await expect(call({ action: "users_get", payload: {} })).rejects.toThrow("不支持的 action");
  });
});
