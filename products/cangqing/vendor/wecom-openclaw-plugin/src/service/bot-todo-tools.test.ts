import { describe, expect, test } from "vitest";
import type { AuthContext } from "./auth.js";
import type { BotTodoClient } from "./bot-todo-http.js";
import {
  botTodoScopeOfAction,
  createBotTodoCategoryTools,
  listBotTodoToolActions,
} from "./bot-todo-tools.js";
import { openDatabase } from "./db.js";
import { Store } from "./store.js";

function makeAuth(scopes: string[]): AuthContext {
  return { callerId: "caller_1", scopes, requestId: "req_bot_todo" };
}

class FakeBotTodo implements BotTodoClient {
  calls: { tool: string; args: Record<string, unknown> }[] = [];

  async invoke(tool: string, args: Record<string, unknown>) {
    this.calls.push({ tool, args });
    return { errcode: 0, errmsg: "ok", tool };
  }
}

function setup(options: { withClient?: boolean } = {}) {
  const store = new Store(openDatabase(":memory:"));
  const client = new FakeBotTodo();
  const tools = createBotTodoCategoryTools({
    store,
    ...(options.withClient === false ? {} : { botTodo: client }),
  });
  const tool = tools.find((item) => item.name === "bot-todo")!;
  const call = (args: Record<string, unknown>, scopes = ["todo.read", "todo.write"]) =>
    tool.handler(args, { auth: makeAuth(scopes) });
  return { store, client, call };
}

describe("bot-todo 工具", () => {
  test("动作与官方 robot-todo 六个工具一一对应", () => {
    expect(listBotTodoToolActions()).toEqual([
      "todo_create",
      "todo_get",
      "todo_list",
      "todo_update",
      "todo_delete",
      "todo_finish",
    ]);
    expect(botTodoScopeOfAction("todo_list")).toBe("todo.read");
    expect(botTodoScopeOfAction("todo_get")).toBe("todo.read");
    expect(botTodoScopeOfAction("todo_create")).toBe("todo.write");
    expect(botTodoScopeOfAction("todo_finish")).toBe("todo.write");
  });

  test("参数原样透传给上游工具", async () => {
    const { client, call } = setup();
    const createPayload = {
      title: "准备周会材料",
      description: "销售数据 PPT",
      deadline: "2026-11-10 18:00:00",
      attendees: ["zhangsan"],
    };
    const listPayload = { keyword: "周会", status: 1, offset: 0, limit: 20 };
    await call({ action: "todo_create", payload: createPayload });
    await call({ action: "todo_list", payload: listPayload });
    expect(client.calls.map((item) => item.tool)).toEqual(["todo_create", "todo_list"]);
    expect(client.calls[0].args).toEqual(createPayload);
    expect(client.calls[1].args).toEqual(listPayload);
  });

  test("缺必填参数或缺少待办标识时不发请求", async () => {
    const { call } = setup();
    await expect(call({ action: "todo_create", payload: {} })).rejects.toThrow(
      "缺少必填参数：title",
    );
    for (const action of ["todo_get", "todo_update", "todo_delete", "todo_finish"]) {
      await expect(call({ action, payload: {} })).rejects.toThrow("至少提供一个");
      await expect(call({ action, payload: { todo_ids: [] } })).rejects.toThrow("至少提供一个");
    }
  });

  test("批量标识可替代单条 todo_id", async () => {
    const { client, call } = setup();
    await call({ action: "todo_get", payload: { todo_ids: ["td_1", "td_2"] } });
    await call({ action: "todo_delete", payload: { items: [{ todo_id: "td_1" }] } });
    expect(client.calls).toHaveLength(2);
  });

  test("scope 不足时拒绝并留痕", async () => {
    const { call, store } = setup();
    await expect(
      call({ action: "todo_create", payload: { title: "周会" } }, ["todo.read"]),
    ).rejects.toThrow("todo.write");
    const audits = store.listAudit({ requestId: "req_bot_todo", limit: 20 });
    expect(
      audits.some((item) => item.action === "BOT_TODO_TODO_CREATE" && item.result === "REJECTED"),
    ).toBe(true);
  });

  test("未配置机器人待办客户端时返回 BOT_TODO_UNAVAILABLE", async () => {
    const { call } = setup({ withClient: false });
    await expect(call({ action: "todo_list" })).rejects.toMatchObject({
      code: "BOT_TODO_UNAVAILABLE",
    });
  });
});
