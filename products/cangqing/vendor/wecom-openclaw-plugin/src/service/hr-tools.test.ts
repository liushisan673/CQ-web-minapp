import { describe, expect, test } from "vitest";
import type { AuthContext } from "./auth.js";
import { openDatabase } from "./db.js";
import type { HrAppClient } from "./hr-app.js";
import { createHrCategoryTools, hrScopeOfAction, listHrToolActions } from "./hr-tools.js";
import { Store } from "./store.js";

function makeAuth(scopes: string[]): AuthContext {
  return { callerId: "caller_1", scopes, requestId: "req_hr_tools" };
}

class FakeHrApp implements HrAppClient {
  calls: { method: "GET" | "POST"; path: string; body?: Record<string, unknown> }[] = [];

  async get(path: string) {
    this.calls.push({ method: "GET", path });
    return { errcode: 0, errmsg: "ok", echo: path };
  }

  async post(path: string, body: Record<string, unknown>) {
    this.calls.push({ method: "POST", path, body });
    return { errcode: 0, errmsg: "ok", echo: path };
  }
}

function setup(options: { app?: FakeHrApp; withClient?: boolean } = {}) {
  const store = new Store(openDatabase(":memory:"));
  const app = options.app ?? new FakeHrApp();
  const tools = createHrCategoryTools({
    store,
    ...(options.withClient === false ? {} : { hrApp: app }),
  });
  const tool = tools.find((item) => item.name === "app-hr")!;
  const call = (args: Record<string, unknown>, scopes = ["hr.read", "hr.write"]) =>
    tool.handler(args, { auth: makeAuth(scopes) });
  return { store, app, tool, call };
}

describe("app-hr 工具", () => {
  test("动作清单覆盖官方人事助手三个接口", () => {
    expect(listHrToolActions()).toEqual(["hr_fields_get", "hr_staff_get", "hr_staff_update"]);
    expect(hrScopeOfAction("hr_fields_get")).toBe("hr.read");
    expect(hrScopeOfAction("hr_staff_get")).toBe("hr.read");
    expect(hrScopeOfAction("hr_staff_update")).toBe("hr.write");
  });

  test("字段配置走 GET，花名册查询走 POST", async () => {
    const { app, call } = setup();
    await call({ action: "hr_fields_get", payload: {} });
    await call({
      action: "hr_staff_get",
      payload: {
        userid: "zhangsan",
        fieldids: [{ fieldid: 11001 }, { fieldid: 17001, sub_idx: 1 }],
      },
    });
    expect(app.calls.map((item) => `${item.method} ${item.path}`)).toEqual([
      "GET /cgi-bin/hr/get_fields",
      "POST /cgi-bin/hr/get_staff_info",
    ]);
    expect(app.calls[1].body).toMatchObject({
      userid: "zhangsan",
      get_all: false,
      fieldids: [
        { fieldid: 11001, sub_idx: 0 },
        { fieldid: 17001, sub_idx: 1 },
      ],
    });
  });

  test("get_all=true 时忽略 fieldids", async () => {
    const { app, call } = setup();
    await call({
      action: "hr_staff_get",
      payload: { userid: "zhangsan", get_all: true, fieldids: [{ fieldid: 11001 }] },
    });
    expect(app.calls[0].body).toMatchObject({ userid: "zhangsan", get_all: true });
    expect((app.calls[0].body as Record<string, unknown>).fieldids).toBeUndefined();
  });

  test("更新花名册支持更新、删除整组、新增整组", async () => {
    const { app, call } = setup();
    await call({
      action: "hr_staff_update",
      payload: {
        userid: "zhangsan",
        update_items: [
          { fieldid: 11020, value_string: "新的岗位" },
          {
            fieldid: 17003,
            sub_idx: 1,
            value_mobile: { value_country_code: "+86", value_mobile: "13800000000" },
          },
        ],
        remove_items: [{ group_type: 1, sub_idx: 1 }],
        insert_items: [
          {
            group_type: 4,
            item: [
              { fieldid: 17001, value_string: "李四" },
              { fieldid: 17002, value_uint32: 1 },
            ],
          },
        ],
      },
    });
    expect(app.calls[0].path).toBe("/cgi-bin/hr/update_staff_info");
    expect(app.calls[0].body).toMatchObject({
      userid: "zhangsan",
      update_items: [
        { fieldid: 11020, sub_idx: 0, value_string: "新的岗位" },
        expect.objectContaining({ fieldid: 17003, sub_idx: 1 }),
      ],
      remove_items: [{ group_type: 1, sub_idx: 1 }],
      insert_items: [
        {
          group_type: 4,
          item: [expect.objectContaining({ fieldid: 17001 }), expect.objectContaining({ fieldid: 17002 })],
        },
      ],
    });
  });

  test("参数非法时不发请求", async () => {
    const { app, call } = setup();
    await expect(call({ action: "hr_staff_get", payload: {} })).rejects.toThrow("userid");
    await expect(
      call({ action: "hr_staff_get", payload: { userid: "zhangsan" } }),
    ).rejects.toThrow("fieldids");
    await expect(
      call({
        action: "hr_staff_get",
        payload: { userid: "zhangsan", fieldids: [{ fieldid: 0 }] },
      }),
    ).rejects.toThrow("fieldid");
    await expect(
      call({ action: "hr_staff_update", payload: { userid: "zhangsan" } }),
    ).rejects.toThrow("至少提供");
    await expect(
      call({
        action: "hr_staff_update",
        payload: { userid: "zhangsan", update_items: [] },
      }),
    ).rejects.toThrow("至少提供");
    await expect(
      call({
        action: "hr_staff_update",
        payload: {
          userid: "zhangsan",
          update_items: [{ fieldid: 11006, value_uint32: 30 }],
        },
      }),
    ).rejects.toThrow("不支持更新字段 11006");
    await expect(
      call({
        action: "hr_staff_update",
        payload: {
          userid: "zhangsan",
          remove_items: [{ group_type: 9, sub_idx: 0 }],
        },
      }),
    ).rejects.toThrow("group_type");
    await expect(
      call({
        action: "hr_staff_update",
        payload: {
          userid: "zhangsan",
          remove_items: [{ group_type: 1 }],
        },
      }),
    ).rejects.toThrow("sub_idx");
    expect(app.calls).toHaveLength(0);
  });

  test("scope 不足时拒绝并留痕", async () => {
    const { call, store } = setup();
    await expect(
      call(
        {
          action: "hr_staff_update",
          payload: {
            userid: "zhangsan",
            update_items: [{ fieldid: 11020, value_string: "岗位" }],
          },
        },
        ["hr.read"],
      ),
    ).rejects.toThrow("hr.write");

    const audits = store.listAudit({ requestId: "req_hr_tools", limit: 20 });
    expect(
      audits.some((item) => item.action === "HR_HR_STAFF_UPDATE" && item.result === "REJECTED"),
    ).toBe(true);
  });

  test("未配置人事助手客户端时返回 HR_UNAVAILABLE", async () => {
    const { call } = setup({ withClient: false });
    await expect(call({ action: "hr_fields_get", payload: {} })).rejects.toMatchObject({
      code: "HR_UNAVAILABLE",
    });
  });
});
