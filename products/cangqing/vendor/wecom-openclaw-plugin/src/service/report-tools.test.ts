import { describe, expect, test } from "vitest";
import type { AuthContext } from "./auth.js";
import { openDatabase } from "./db.js";
import type { ReportAppClient } from "./report-app.js";
import {
  createReportCategoryTools,
  listReportToolActions,
  reportScopeOfAction,
} from "./report-tools.js";
import { Store } from "./store.js";

function makeAuth(scopes: string[]): AuthContext {
  return { callerId: "caller_1", scopes, requestId: "req_report_tools" };
}

class FakeReportApp implements ReportAppClient {
  calls: { path: string; body: Record<string, unknown> }[] = [];

  async call(path: string, body: Record<string, unknown>) {
    this.calls.push({ path, body });
    return { errcode: 0, errmsg: "ok", echo: path };
  }
}

function setup(options: { app?: FakeReportApp; withClient?: boolean } = {}) {
  const store = new Store(openDatabase(":memory:"));
  const app = options.app ?? new FakeReportApp();
  const tools = createReportCategoryTools({
    store,
    ...(options.withClient === false ? {} : { reportApp: app }),
  });
  const tool = tools.find((item) => item.name === "app-report")!;
  const call = (args: Record<string, unknown>, scopes = ["report.read"]) =>
    tool.handler(args, { auth: makeAuth(scopes) });
  return { store, app, tool, call };
}

const start = 1_700_000_000;
const dayEnd = start + 86_400;

describe("app-report 工具", () => {
  test("动作清单覆盖官方汇报三个查询接口", () => {
    expect(listReportToolActions()).toEqual([
      "report_record_list",
      "report_record_detail",
      "report_stat_list",
    ]);
    expect(reportScopeOfAction("report_record_list")).toBe("report.read");
    expect(reportScopeOfAction("report_record_detail")).toBe("report.read");
    expect(reportScopeOfAction("report_stat_list")).toBe("report.read");
  });

  test("记录单号查询补齐默认游标与条数并透传筛选", async () => {
    const { app, call } = setup();
    const filters = [
      { key: "creator", value: "zhangsan" },
      { key: "template_id", value: "tpl_1" },
    ];
    const result = (await call({
      action: "report_record_list",
      payload: { starttime: start, endtime: dayEnd, filters },
    })) as Record<string, unknown>;
    expect(result.action).toBe("report_record_list");
    expect(app.calls[0]).toMatchObject({
      path: "/cgi-bin/oa/journal/get_record_list",
      body: { starttime: start, endtime: dayEnd, cursor: 0, limit: 100, filters },
    });
  });

  test("记录详情与统计按官方字段透传", async () => {
    const { app, call } = setup();
    await call({ action: "report_record_detail", payload: { journaluuid: "j_1" } });
    await call({
      action: "report_stat_list",
      payload: { template_id: "tpl_1", starttime: start, endtime: start + 30 * 86_400 },
    });
    expect(app.calls.map((item) => item.path)).toEqual([
      "/cgi-bin/oa/journal/get_record_detail",
      "/cgi-bin/oa/journal/get_stat_list",
    ]);
  });

  test("参数非法时不发请求", async () => {
    const { app, call } = setup();
    await expect(
      call({ action: "report_record_list", payload: { starttime: start } }),
    ).rejects.toThrow("endtime");
    await expect(
      call({
        action: "report_record_list",
        payload: { starttime: start, endtime: start + 32 * 86_400 },
      }),
    ).rejects.toThrow("31 天");
    await expect(
      call({
        action: "report_record_list",
        payload: { starttime: start, endtime: dayEnd, limit: 101 },
      }),
    ).rejects.toThrow("1~100");
    await expect(
      call({
        action: "report_record_list",
        payload: { starttime: start, endtime: dayEnd, cursor: -1 },
      }),
    ).rejects.toThrow("cursor");
    await expect(
      call({
        action: "report_record_list",
        payload: {
          starttime: start,
          endtime: dayEnd,
          filters: [{ key: "unknown", value: "1" }],
        },
      }),
    ).rejects.toThrow("filters[].key");
    await expect(call({ action: "report_record_detail", payload: {} })).rejects.toThrow(
      "journaluuid",
    );
    await expect(
      call({
        action: "report_record_detail",
        payload: { journaluuid: "j".repeat(257) },
      }),
    ).rejects.toThrow("256 字节");
    await expect(
      call({
        action: "report_stat_list",
        payload: {
          template_id: "tpl_1",
          starttime: start,
          endtime: start + 367 * 86_400,
        },
      }),
    ).rejects.toThrow("366 天");
    expect(app.calls).toHaveLength(0);
  });

  test("scope 不足时拒绝并留痕", async () => {
    const { call, store } = setup();
    await expect(
      call({ action: "report_record_detail", payload: { journaluuid: "j_1" } }, []),
    ).rejects.toThrow("report.read");

    const audits = store.listAudit({ requestId: "req_report_tools", limit: 20 });
    expect(
      audits.some(
        (item) => item.action === "REPORT_REPORT_RECORD_DETAIL" && item.result === "REJECTED",
      ),
    ).toBe(true);
  });

  test("未配置汇报客户端时返回 REPORT_UNAVAILABLE", async () => {
    const { call } = setup({ withClient: false });
    await expect(
      call({ action: "report_record_detail", payload: { journaluuid: "j_1" } }),
    ).rejects.toMatchObject({ code: "REPORT_UNAVAILABLE" });
  });
});
