import { describe, expect, test } from "vitest";
import type { AuthContext } from "./auth.js";
import { openDatabase } from "./db.js";
import { Store } from "./store.js";
import type { TodoAppClient } from "./todo-app.js";
import {
  createTodoCategoryTools,
  listTodoToolActions,
  todoScopeOfAction,
} from "./todo-tools.js";

function makeAuth(scopes: string[]): AuthContext {
  return { callerId: "caller_1", scopes, requestId: "req_todo_tools" };
}

class FakeTodoApp implements TodoAppClient {
  calls: { path: string; body: Record<string, unknown> }[] = [];

  async call(path: string, body: Record<string, unknown>) {
    this.calls.push({ path, body });
    return { errcode: 0, errmsg: "ok", echo: path };
  }
}

function setup(options: { app?: FakeTodoApp; withClient?: boolean } = {}) {
  const store = new Store(openDatabase(":memory:"));
  const app = options.app ?? new FakeTodoApp();
  const tools = createTodoCategoryTools({
    store,
    ...(options.withClient === false ? {} : { todoApp: app }),
  });
  const tool = tools.find((item) => item.name === "app-todo")!;
  const call = (args: Record<string, unknown>, scopes = ["todo.read", "todo.write"]) =>
    tool.handler(args, { auth: makeAuth(scopes) });
  return { store, app, tool, call };
}

describe("app-todo 工具", () => {
  test("只暴露官方开放的两个待办接口", () => {
    const actions = listTodoToolActions();
    expect(actions).toEqual(["todo_get", "todo_update"]);
    expect(todoScopeOfAction("todo_get")).toBe("todo.read");
    expect(todoScopeOfAction("todo_update")).toBe("todo.write");
  });

  test("读取详情按官方字段透传到 todo/get", async () => {
    const { app, call } = setup();
    const payload = { todo_id: "17c7d2bd9f20d652840f72f59e796AAA" };
    const result = (await call({ action: "todo_get", payload })) as Record<string, unknown>;
    expect(result.action).toBe("todo_get");
    expect(app.calls[0]).toMatchObject({ path: "/cgi-bin/todo/get", body: payload });
  });

  test("更新状态与参与人透传到 todo/update", async () => {
    const { app, call } = setup();
    const payload = {
      todo_id: "TODO_1",
      status: 1,
      attendees: [{ userid: "lisi", status: 2 }],
    };
    await call({ action: "todo_update", payload });
    expect(app.calls[0]).toMatchObject({ path: "/cgi-bin/todo/update", body: payload });
  });

  test("允许只改整体状态或只改参与人", async () => {
    const { app, call } = setup();
    await call({ action: "todo_update", payload: { todo_id: "TODO_1", status: 0 } });
    await call({
      action: "todo_update",
      payload: { todo_id: "TODO_1", attendees: [{ userid: "lisi", status: 1 }] },
    });
    expect(app.calls).toHaveLength(2);
  });

  test("参数非法时不发请求", async () => {
    const { app, call } = setup();
    await expect(call({ action: "todo_get", payload: {} })).rejects.toThrow("todo_id");
    await expect(
      call({ action: "todo_update", payload: { todo_id: "TODO_1" } }),
    ).rejects.toThrow("status 或 attendees");
    await expect(
      call({ action: "todo_update", payload: { todo_id: "TODO_1", status: 2 } }),
    ).rejects.toThrow("0（完成）或 1（进行中）");
    await expect(
      call({ action: "todo_update", payload: { todo_id: "TODO_1", attendees: "lisi" } }),
    ).rejects.toThrow("必须是数组");
    await expect(
      call({
        action: "todo_update",
        payload: {
          todo_id: "TODO_1",
          attendees: Array.from({ length: 21 }, (_, index) => ({
            userid: `u${index}`,
            status: 1,
          })),
        },
      }),
    ).rejects.toThrow("最多 20 人");
    await expect(
      call({ action: "todo_update", payload: { todo_id: "TODO_1", attendees: [{ status: 1 }] } }),
    ).rejects.toThrow("userid");
    await expect(
      call({ action: "todo_update", payload: { todo_id: "TODO_1", attendees: [{ userid: "lisi" }] } }),
    ).rejects.toThrow("status 不能为空");
    expect(app.calls).toHaveLength(0);
  });

  test("scope 不足时拒绝并留痕", async () => {
    const { call, store } = setup();
    await expect(
      call({ action: "todo_update", payload: { todo_id: "TODO_1", status: 0 } }, ["todo.read"]),
    ).rejects.toThrow("todo.write");

    const audits = store.listAudit({ requestId: "req_todo_tools", limit: 20 });
    expect(
      audits.some((item) => item.action === "TODO_TODO_UPDATE" && item.result === "REJECTED"),
    ).toBe(true);
  });

  test("未配置待办客户端时返回 TODO_UNAVAILABLE", async () => {
    const { call } = setup({ withClient: false });
    await expect(call({ action: "todo_get", payload: { todo_id: "TODO_1" } })).rejects.toMatchObject({
      code: "TODO_UNAVAILABLE",
    });
  });
});
