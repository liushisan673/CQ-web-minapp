import { describe, expect, test } from "vitest";
import type { ApprovalAppClient } from "./approval-app.js";
import {
  approvalScopeOfAction,
  createApprovalCategoryTools,
  listApprovalToolActions,
} from "./approval-tools.js";
import type { AuthContext } from "./auth.js";
import { openDatabase } from "./db.js";
import { Store } from "./store.js";

function makeAuth(scopes: string[]): AuthContext {
  return { callerId: "caller_1", scopes, requestId: "req_approval_tools" };
}

class FakeApprovalApp implements ApprovalAppClient {
  calls: { path: string; body: Record<string, unknown> }[] = [];

  async call(path: string, body: Record<string, unknown>) {
    this.calls.push({ path, body });
    return { errcode: 0, errmsg: "ok", echo: path };
  }
}

function setup(options: { app?: FakeApprovalApp; withClient?: boolean } = {}) {
  const store = new Store(openDatabase(":memory:"));
  const app = options.app ?? new FakeApprovalApp();
  const tools = createApprovalCategoryTools({
    store,
    ...(options.withClient === false ? {} : { approvalApp: app }),
  });
  const tool = tools.find((item) => item.name === "app-oa")!;
  const call = (args: Record<string, unknown>, scopes = ["approval.read", "approval.write"]) =>
    tool.handler(args, { auth: makeAuth(scopes) });
  return { store, app, tool, call };
}

const submitPayload = {
  creator_userid: "zhangsan",
  template_id: "tpl_1",
  apply_data: {
    contents: [{ control: "Text", id: "Text-1", value: { text: "采购申请" } }],
  },
  summary_list: [{ summary_info: [{ text: "采购申请", lang: "zh_CN" }] }],
  process: {
    node_list: [{ type: 1, apv_rel: 1, userid: ["lisi"] }],
  },
};

describe("app-oa 工具", () => {
  test("动作清单覆盖官方审批四个接口", () => {
    expect(listApprovalToolActions()).toEqual([
      "approval_template_get",
      "approval_submit",
      "approval_list",
      "approval_detail",
    ]);
    expect(approvalScopeOfAction("approval_template_get")).toBe("approval.read");
    expect(approvalScopeOfAction("approval_submit")).toBe("approval.write");
    expect(approvalScopeOfAction("approval_list")).toBe("approval.read");
    expect(approvalScopeOfAction("approval_detail")).toBe("approval.read");
  });

  test("模板详情按官方字段透传", async () => {
    const { app, call } = setup();
    const payload = { template_id: "tpl_1" };
    const result = (await call({ action: "approval_template_get", payload })) as Record<
      string,
      unknown
    >;
    expect(result.action).toBe("approval_template_get");
    expect(app.calls[0]).toMatchObject({
      path: "/cgi-bin/oa/gettemplatedetail",
      body: payload,
    });
  });

  test("提交审批默认使用接口指定审批人，并透传到 applyevent", async () => {
    const { app, call } = setup();
    await call({ action: "approval_submit", payload: submitPayload });
    expect(app.calls[0].path).toBe("/cgi-bin/oa/applyevent");
    expect(app.calls[0].body).toMatchObject({
      creator_userid: "zhangsan",
      template_id: "tpl_1",
      use_template_approver: 0,
    });
  });

  test("批量取号补齐默认游标与条数", async () => {
    const { app, call } = setup();
    await call({
      action: "approval_list",
      payload: { starttime: 1_700_000_000, endtime: 1_700_086_400 },
    });
    expect(app.calls[0].path).toBe("/cgi-bin/oa/getapprovalinfo");
    expect(app.calls[0].body).toMatchObject({
      starttime: 1_700_000_000,
      endtime: 1_700_086_400,
      new_cursor: "",
      size: 100,
    });
  });

  test("单据详情按官方字段透传", async () => {
    const { app, call } = setup();
    await call({ action: "approval_detail", payload: { sp_no: "202601010001" } });
    expect(app.calls[0]).toMatchObject({
      path: "/cgi-bin/oa/getapprovaldetail",
      body: { sp_no: "202601010001" },
    });
  });

  test("参数非法时不发请求", async () => {
    const { app, call } = setup();
    await expect(call({ action: "approval_template_get", payload: {} })).rejects.toThrow(
      "template_id",
    );
    await expect(call({ action: "approval_detail", payload: {} })).rejects.toThrow("sp_no");
    await expect(
      call({
        action: "approval_submit",
        payload: {
          ...submitPayload,
          apply_data: { contents: [] },
        },
      }),
    ).rejects.toThrow("apply_data.contents");
    await expect(
      call({
        action: "approval_submit",
        payload: {
          ...submitPayload,
          summary_list: [
            { summary_info: [{ text: "a", lang: "zh_CN" }] },
            { summary_info: [{ text: "b", lang: "zh_CN" }] },
            { summary_info: [{ text: "c", lang: "zh_CN" }] },
            { summary_info: [{ text: "d", lang: "zh_CN" }] },
          ],
        },
      }),
    ).rejects.toThrow("最多 3 行");
    await expect(
      call({
        action: "approval_submit",
        payload: { ...submitPayload, use_template_approver: 2 },
      }),
    ).rejects.toThrow("use_template_approver");
    await expect(
      call({
        action: "approval_submit",
        payload: { ...submitPayload, process: undefined },
      }),
    ).rejects.toThrow("process.node_list");
    await expect(
      call({
        action: "approval_list",
        payload: { starttime: 1_700_000_000, endtime: 1_600_000_000 },
      }),
    ).rejects.toThrow("endtime 必须大于 starttime");
    await expect(
      call({
        action: "approval_list",
        payload: { starttime: 1_700_000_000, endtime: 1_700_000_000 + 32 * 86_400 },
      }),
    ).rejects.toThrow("31 天");
    await expect(
      call({
        action: "approval_list",
        payload: { starttime: 1_700_000_000, endtime: 1_700_086_400, size: 101 },
      }),
    ).rejects.toThrow("1~100");
    await expect(
      call({
        action: "approval_list",
        payload: {
          starttime: 1_700_000_000,
          endtime: 1_700_086_400,
          filters: [{ key: "unknown", value: "1" }],
        },
      }),
    ).rejects.toThrow("filters[].key");
    expect(app.calls).toHaveLength(0);
  });

  test("scope 不足时拒绝并留痕", async () => {
    const { call, store } = setup();
    await expect(
      call({ action: "approval_submit", payload: submitPayload }, ["approval.read"]),
    ).rejects.toThrow("approval.write");

    const audits = store.listAudit({ requestId: "req_approval_tools", limit: 20 });
    expect(
      audits.some((item) => item.action === "APPROVAL_APPROVAL_SUBMIT" && item.result === "REJECTED"),
    ).toBe(true);
  });

  test("未配置审批客户端时返回 APPROVAL_UNAVAILABLE", async () => {
    const { call } = setup({ withClient: false });
    await expect(
      call({ action: "approval_detail", payload: { sp_no: "202601010001" } }),
    ).rejects.toMatchObject({ code: "APPROVAL_UNAVAILABLE" });
  });
});
