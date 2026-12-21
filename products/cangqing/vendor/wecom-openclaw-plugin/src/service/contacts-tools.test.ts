import { describe, expect, test } from "vitest";
import type { AuthContext } from "./auth.js";
import type { ContactsAppClient } from "./contacts-app.js";
import {
  contactsScopeOfAction,
  createContactsCategoryTools,
  listContactsToolActions,
} from "./contacts-tools.js";
import { openDatabase } from "./db.js";
import { Store } from "./store.js";

function makeAuth(scopes: string[]): AuthContext {
  return { callerId: "caller_1", scopes, requestId: "req_contacts" };
}

class FakeContactsApp implements ContactsAppClient {
  calls: { path: string; params: Record<string, unknown>; method: "GET" | "POST" }[] = [];

  async call(path: string, params: Record<string, unknown>, method: "GET" | "POST" = "POST") {
    this.calls.push({ path, params, method });
    return { errcode: 0, errmsg: "ok", echo: path };
  }
}

function setup(options: { withClient?: boolean } = {}) {
  const store = new Store(openDatabase(":memory:"));
  const app = new FakeContactsApp();
  const tools = createContactsCategoryTools({
    store,
    ...(options.withClient === false ? {} : { contactsApp: app }),
  });
  const call = (
    toolName: string,
    args: Record<string, unknown>,
    scopes = ["directory.read", "directory.write"],
  ) => {
    const tool = tools.find((item) => item.name === toolName)!;
    return tool.handler(args, { auth: makeAuth(scopes) });
  };
  return { store, app, tools, call };
}

describe("app-Contacts-* 工具", () => {
  test("五个工具分别覆盖官方五类接口", () => {
    const actions = listContactsToolActions();
    expect(Object.keys(actions)).toEqual([
      "app-Contacts-users",
      "app-Contacts-department",
      "app-Contacts-tag",
      "app-Contacts-batch",
      "app-Contacts-export",
    ]);
    expect(actions["app-Contacts-users"]).toHaveLength(15);
    expect(actions["app-Contacts-department"]).toHaveLength(6);
    expect(actions["app-Contacts-tag"]).toHaveLength(7);
    expect(actions["app-Contacts-batch"]).toHaveLength(4);
    expect(actions["app-Contacts-export"]).toHaveLength(5);
    expect(contactsScopeOfAction("user_get")).toBe("directory.read");
    expect(contactsScopeOfAction("user_create")).toBe("directory.write");
    expect(contactsScopeOfAction("export_get_result")).toBe("directory.read");
  });

  test("成员写接口按官方路径与 method 透传", async () => {
    const { app, call } = setup();
    const payload = { userid: "zhangsan", name: "张三", department: [1], mobile: "13800000000" };
    await call("app-Contacts-users", { action: "user_create", payload });
    await call("app-Contacts-users", { action: "user_get", payload: { userid: "zhangsan" } });
    await call("app-Contacts-users", {
      action: "user_batch_delete",
      payload: { useridlist: ["a", "b"] },
    });

    expect(app.calls[0]).toMatchObject({
      path: "/cgi-bin/user/create",
      method: "POST",
      params: payload,
    });
    expect(app.calls[1]).toMatchObject({ path: "/cgi-bin/user/get", method: "GET" });
    expect(app.calls[2]).toMatchObject({ path: "/cgi-bin/user/batchdelete", method: "POST" });
  });

  test("部门/标签/批量/导出按官方路径透传", async () => {
    const { app, call } = setup();
    await call("app-Contacts-department", {
      action: "department_create",
      payload: { name: "研发部", parentid: 1 },
    });
    await call("app-Contacts-department", {
      action: "department_delete",
      payload: { id: 2 },
    });
    await call("app-Contacts-tag", {
      action: "tag_add_users",
      payload: { tagid: 1, userlist: ["zhangsan"] },
    });
    await call("app-Contacts-batch", {
      action: "batch_sync_user",
      payload: { media_id: "MEDIA" },
    });
    await call("app-Contacts-export", {
      action: "export_simple_user",
      payload: { encoding_aeskey: "KEY", block_size: 10000 },
    });

    expect(app.calls.map((item) => `${item.method} ${item.path}`)).toEqual([
      "POST /cgi-bin/department/create",
      "GET /cgi-bin/department/delete",
      "POST /cgi-bin/tag/addtagusers",
      "POST /cgi-bin/batch/syncuser",
      "POST /cgi-bin/export/simple_user",
    ]);
  });

  test("缺必填参数时不发请求", async () => {
    const { app, call } = setup();
    await expect(
      call("app-Contacts-users", { action: "user_create", payload: { userid: "a" } }),
    ).rejects.toThrow("name");
    await expect(
      call("app-Contacts-users", { action: "user_list_simple", payload: {} }),
    ).rejects.toThrow("department_id");
    await expect(
      call("app-Contacts-users", { action: "user_invite", payload: { user: [] } }),
    ).rejects.toThrow("至少提供");
    await expect(
      call("app-Contacts-department", { action: "department_create", payload: { name: "研发部" } }),
    ).rejects.toThrow("parentid");
    await expect(
      call("app-Contacts-tag", { action: "tag_add_users", payload: { tagid: 1 } }),
    ).rejects.toThrow("userlist / partylist");
    await expect(
      call("app-Contacts-export", {
        action: "export_tag_user",
        payload: { encoding_aeskey: "K", block_size: 1 },
      }),
    ).rejects.toThrow("tagid");
    expect(app.calls).toHaveLength(0);
  });

  test("scope 不足时拒绝并留痕", async () => {
    const { call, store } = setup();
    await expect(
      call(
        "app-Contacts-users",
        { action: "user_create", payload: { userid: "a", name: "A" } },
        ["directory.read"],
      ),
    ).rejects.toThrow("directory.write");

    const audits = store.listAudit({ requestId: "req_contacts", limit: 20 });
    expect(
      audits.some((item) => item.action === "CONTACTS_USER_CREATE" && item.result === "REJECTED"),
    ).toBe(true);
  });

  test("未配置通讯录客户端时返回 CONTACTS_UNAVAILABLE", async () => {
    const { call } = setup({ withClient: false });
    await expect(call("app-Contacts-tag", { action: "tag_list" })).rejects.toMatchObject({
      code: "CONTACTS_UNAVAILABLE",
    });
  });
});
