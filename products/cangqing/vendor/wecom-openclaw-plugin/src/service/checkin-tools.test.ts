import { describe, expect, test } from "vitest";
import type { AuthContext } from "./auth.js";
import type { CheckinAppClient } from "./checkin-app.js";
import {
  checkinScopeOfAction,
  createCheckinCategoryTools,
  listCheckinToolActions,
} from "./checkin-tools.js";
import { openDatabase } from "./db.js";
import { Store } from "./store.js";

function makeAuth(scopes: string[]): AuthContext {
  return { callerId: "caller_1", scopes, requestId: "req_checkin_tools" };
}

class FakeCheckinApp implements CheckinAppClient {
  calls: { path: string; body: Record<string, unknown> }[] = [];

  async call(path: string, body: Record<string, unknown>) {
    this.calls.push({ path, body });
    return { errcode: 0, errmsg: "ok", echo: path };
  }
}

function setup(options: { app?: FakeCheckinApp; withClient?: boolean } = {}) {
  const store = new Store(openDatabase(":memory:"));
  const app = options.app ?? new FakeCheckinApp();
  const tools = createCheckinCategoryTools({
    store,
    ...(options.withClient === false ? {} : { checkinApp: app }),
  });
  const tool = tools.find((item) => item.name === "app-checkin")!;
  const call = (args: Record<string, unknown>, scopes = ["checkin.read", "checkin.write"]) =>
    tool.handler(args, { auth: makeAuth(scopes) });
  return { store, app, tool, call };
}

const start = 1_700_000_000;
const dayEnd = start + 86_400;

describe("app-checkin 工具", () => {
  test("动作清单覆盖官方打卡接口", () => {
    expect(listCheckinToolActions()).toEqual([
      "checkin_corp_rules",
      "checkin_user_rules",
      "checkin_records",
      "checkin_daily_report",
      "checkin_monthly_report",
      "checkin_schedule_list",
      "checkin_device_records",
      "checkin_schedule_set",
      "checkin_punch_correction",
      "checkin_record_add",
      "checkin_face_add",
      "checkin_rule_create",
      "checkin_rule_update",
      "checkin_rule_clear_fields",
      "checkin_rule_delete",
    ]);
    expect(checkinScopeOfAction("checkin_corp_rules")).toBe("checkin.read");
    expect(checkinScopeOfAction("checkin_records")).toBe("checkin.read");
    expect(checkinScopeOfAction("checkin_punch_correction")).toBe("checkin.write");
    expect(checkinScopeOfAction("checkin_rule_delete")).toBe("checkin.write");
  });

  test("规则与记录查询分别走官方路径", async () => {
    const { app, call } = setup();
    await call({ action: "checkin_corp_rules", payload: {} });
    await call({
      action: "checkin_user_rules",
      payload: { datetime: start, useridlist: ["zhangsan"] },
    });
    const payload = {
      opencheckindatatype: "3",
      starttime: start,
      endtime: dayEnd,
      useridlist: ["zhangsan", "lisi"],
    };
    await call({ action: "checkin_records", payload });
    expect(app.calls.map((item) => item.path)).toEqual([
      "/cgi-bin/checkin/getcorpcheckinoption",
      "/cgi-bin/checkin/getcheckinoption",
      "/cgi-bin/checkin/getcheckindata",
    ]);
    expect(app.calls[2].body.opencheckindatatype).toBe(3);
  });

  test("日报、月报、排班与设备记录按官方字段透传", async () => {
    const { app, call } = setup();
    await call({
      action: "checkin_daily_report",
      payload: { starttime: start, endtime: start, useridlist: ["zhangsan"] },
    });
    await call({
      action: "checkin_monthly_report",
      payload: { starttime: start, endtime: start, useridlist: ["zhangsan"] },
    });
    await call({
      action: "checkin_schedule_list",
      payload: { starttime: start, endtime: dayEnd, useridlist: ["zhangsan"] },
    });
    await call({
      action: "checkin_device_records",
      payload: { starttime: start, endtime: dayEnd, useridlist: ["zhangsan"] },
    });
    expect(app.calls.map((item) => item.path)).toEqual([
      "/cgi-bin/checkin/getcheckin_daydata",
      "/cgi-bin/checkin/getcheckin_monthdata",
      "/cgi-bin/checkin/getcheckinschedulist",
      "/cgi-bin/hardware/get_hardware_checkin_data",
    ]);
    expect(app.calls[3].body.filter_type).toBe(1);
  });

  test("排班、补卡、添加打卡记录与规则写操作走官方路径", async () => {
    const { app, call } = setup();
    await call({
      action: "checkin_schedule_set",
      payload: {
        groupid: 226,
        yearmonth: 202601,
        items: [{ userid: "james", day: 5, schedule_id: 234 }],
      },
    });
    await call({
      action: "checkin_punch_correction",
      payload: {
        userid: "zhangsan",
        schedule_date_time: start,
        schedule_checkin_time: 32400,
        checkin_time: start + 8,
      },
    });
    await call({
      action: "checkin_record_add",
      payload: {
        records: [
          {
            userid: "zhangsan",
            checkin_time: start,
            location_title: "公司",
            location_detail: "成都",
            device_type: 1,
            device_detail: "门禁",
            wifiname: "Office",
            wifimac: "a2:8b:7f:c0:27:4b",
          },
        ],
      },
    });
    await call({
      action: "checkin_face_add",
      payload: { userid: "zhangsan", userface: "aGVsbG8=" },
    });
    await call({
      action: "checkin_rule_create",
      payload: { group: { grouptype: 1, groupname: "研发打卡" }, effective_now: true },
    });
    await call({
      action: "checkin_rule_update",
      payload: { group: { groupid: 1, groupname: "研发打卡-改" } },
    });
    await call({
      action: "checkin_rule_clear_fields",
      payload: { groupid: 1, clear_field: [1, 2] },
    });
    await call({ action: "checkin_rule_delete", payload: { groupid: 1 } });

    expect(app.calls.map((item) => item.path)).toEqual([
      "/cgi-bin/checkin/setcheckinschedulist",
      "/cgi-bin/checkin/punch_correction",
      "/cgi-bin/checkin/add_checkin_record",
      "/cgi-bin/checkin/addcheckinuserface",
      "/cgi-bin/checkin/add_checkin_option",
      "/cgi-bin/checkin/update_checkin_option",
      "/cgi-bin/checkin/clear_checkin_option_array_field",
      "/cgi-bin/checkin/del_checkin_option",
    ]);
  });

  test("参数非法时不发请求", async () => {
    const { app, call } = setup();
    await expect(
      call({ action: "checkin_user_rules", payload: { datetime: start } }),
    ).rejects.toThrow("useridlist");
    await expect(
      call({
        action: "checkin_user_rules",
        payload: { datetime: start, useridlist: Array.from({ length: 101 }, (_, i) => `u${i}`) },
      }),
    ).rejects.toThrow("最多 100");
    await expect(
      call({
        action: "checkin_records",
        payload: {
          opencheckindatatype: 4,
          starttime: start,
          endtime: dayEnd,
          useridlist: ["zhangsan"],
        },
      }),
    ).rejects.toThrow("opencheckindatatype");
    await expect(
      call({
        action: "checkin_records",
        payload: {
          opencheckindatatype: 1,
          starttime: start,
          endtime: start + 31 * 86_400,
          useridlist: ["zhangsan"],
        },
      }),
    ).rejects.toThrow("30 天");
    await expect(
      call({
        action: "checkin_device_records",
        payload: {
          filter_type: 3,
          starttime: start,
          endtime: dayEnd,
          useridlist: ["zhangsan"],
        },
      }),
    ).rejects.toThrow("filter_type");
    await expect(
      call({
        action: "checkin_schedule_set",
        payload: {
          groupid: 1,
          yearmonth: 202613,
          items: [{ userid: "james", day: 5, schedule_id: 1 }],
        },
      }),
    ).rejects.toThrow("YYYYMM");
    await expect(
      call({
        action: "checkin_schedule_set",
        payload: {
          groupid: 1,
          yearmonth: 202601,
          items: [{ userid: "james", day: 32, schedule_id: 1 }],
        },
      }),
    ).rejects.toThrow("1~31");
    await expect(
      call({
        action: "checkin_record_add",
        payload: {
          records: [
            {
              userid: "zhangsan",
              checkin_time: start,
              location_title: "公司",
              location_detail: "成都",
              device_type: 1,
              device_detail: "门禁",
              wifiname: "Office",
            },
          ],
        },
      }),
    ).rejects.toThrow("wifimac");
    await expect(
      call({
        action: "checkin_record_add",
        payload: {
          records: [
            {
              userid: "zhangsan",
              checkin_time: start,
              location_title: "公司",
              location_detail: "成都",
              device_type: 4,
              device_detail: "门禁",
            },
          ],
        },
      }),
    ).rejects.toThrow("device_type");
    await expect(
      call({
        action: "checkin_rule_create",
        payload: { group: { groupname: "研发打卡" } },
      }),
    ).rejects.toThrow("grouptype");
    await expect(
      call({ action: "checkin_rule_update", payload: { group: { groupname: "改" } } }),
    ).rejects.toThrow("groupid");
    await expect(
      call({ action: "checkin_rule_clear_fields", payload: { groupid: 1, clear_field: [5] } }),
    ).rejects.toThrow("clear_field");
    expect(app.calls).toHaveLength(0);
  });

  test("scope 不足时拒绝并留痕", async () => {
    const { call, store } = setup();
    await expect(
      call(
        {
          action: "checkin_punch_correction",
          payload: { userid: "zhangsan", schedule_date_time: start, checkin_time: start },
        },
        ["checkin.read"],
      ),
    ).rejects.toThrow("checkin.write");

    const audits = store.listAudit({ requestId: "req_checkin_tools", limit: 20 });
    expect(
      audits.some(
        (item) => item.action === "CHECKIN_CHECKIN_PUNCH_CORRECTION" && item.result === "REJECTED",
      ),
    ).toBe(true);
  });

  test("未配置打卡客户端时返回 CHECKIN_UNAVAILABLE", async () => {
    const { call } = setup({ withClient: false });
    await expect(call({ action: "checkin_corp_rules", payload: {} })).rejects.toMatchObject({
      code: "CHECKIN_UNAVAILABLE",
    });
  });
});
