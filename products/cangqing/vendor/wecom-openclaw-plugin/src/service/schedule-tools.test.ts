import { describe, expect, test } from "vitest";
import type { AuthContext } from "./auth.js";
import { openDatabase } from "./db.js";
import type { ScheduleAppClient } from "./schedule-app.js";
import {
  createScheduleCategoryTools,
  listScheduleToolActions,
  scheduleScopeOfAction,
} from "./schedule-tools.js";
import { Store } from "./store.js";

function makeAuth(scopes: string[]): AuthContext {
  return { callerId: "caller_1", scopes, requestId: "req_schedule_tools" };
}

class FakeScheduleApp implements ScheduleAppClient {
  calls: { path: string; params: Record<string, unknown>; method: "GET" | "POST" }[] = [];

  async call(path: string, params: Record<string, unknown>, method: "GET" | "POST" = "POST") {
    this.calls.push({ path, params, method });
    return { errcode: 0, errmsg: "ok", echo: path };
  }
}

function setup(
  options: { app?: FakeScheduleApp; withClient?: boolean; defaultCalId?: string } = {},
) {
  const store = new Store(openDatabase(":memory:"));
  const app = options.app ?? new FakeScheduleApp();
  const tools = createScheduleCategoryTools({
    store,
    ...(options.withClient === false ? {} : { scheduleApp: app }),
    ...(options.defaultCalId ? { defaultCalId: options.defaultCalId } : {}),
  });
  const tool = tools.find((item) => item.name === "app-schedule")!;
  const call = (args: Record<string, unknown>, scopes = ["schedule.read", "schedule.write"]) =>
    tool.handler(args, { auth: makeAuth(scopes) });
  return { store, app, tool, call };
}

describe("app-schedule 工具", () => {
  test("动作清单覆盖官方日历与日程接口", () => {
    const actions = listScheduleToolActions();
    expect(actions).toHaveLength(11);
    expect(actions).toEqual(
      expect.arrayContaining([
        "calendar_create",
        "calendar_update",
        "calendar_get",
        "calendar_delete",
        "schedule_create",
        "schedule_update",
        "schedule_add_attendees",
        "schedule_del_attendees",
        "schedule_list",
        "schedule_get",
        "schedule_cancel",
      ]),
    );
    expect(scheduleScopeOfAction("schedule_create")).toBe("schedule.write");
    expect(scheduleScopeOfAction("schedule_get")).toBe("schedule.read");
    expect(scheduleScopeOfAction("calendar_get")).toBe("schedule.read");
  });

  test("创建日历按官方字段透传到 calendar/add", async () => {
    const { app, call } = setup();
    const payload = {
      calendar: {
        summary: "项目日历",
        color: "#FF3030",
        admins: ["admin1"],
        shares: [{ userid: "userid2", permission: 1 }],
      },
    };
    const result = (await call({ action: "calendar_create", payload })) as Record<string, unknown>;
    expect(result.action).toBe("calendar_create");
    expect(app.calls[0]).toMatchObject({
      path: "/cgi-bin/oa/calendar/add",
      method: "POST",
      params: payload,
    });
  });

  test("创建日程透传 schedule 并用 POST", async () => {
    const { app, call } = setup();
    const payload = {
      schedule: {
        start_time: 1571274600,
        end_time: 1571320210,
        summary: "需求评审",
        attendees: [{ userid: "userid2" }],
        reminders: { is_remind: 1, remind_before_event_secs: 3600 },
      },
    };
    await call({ action: "schedule_create", payload });
    expect(app.calls[0]).toMatchObject({
      path: "/cgi-bin/oa/schedule/add",
      method: "POST",
      params: payload,
    });
  });

  test("缺少必填参数或参数非法时不发请求", async () => {
    const { app, call } = setup();
    await expect(
      call({ action: "calendar_create", payload: { calendar: { summary: "s" } } }),
    ).rejects.toThrow("calendar.color");
    await expect(
      call({ action: "calendar_get", payload: { cal_id_list: [] } }),
    ).rejects.toThrow("非空数组");
    await expect(
      call({ action: "schedule_create", payload: { schedule: { start_time: 100 } } }),
    ).rejects.toThrow("end_time");
    await expect(
      call({ action: "schedule_create", payload: { schedule: { start_time: 200, end_time: 100 } } }),
    ).rejects.toThrow("不能早于");
    await expect(
      call({ action: "schedule_update", payload: { schedule: { start_time: 1, end_time: 2 } } }),
    ).rejects.toThrow("schedule_id");
    await expect(
      call({
        action: "schedule_update",
        payload: { schedule: { schedule_id: "s", start_time: 1, end_time: 2 }, op_mode: 1 },
      }),
    ).rejects.toThrow("op_start_time");
    await expect(
      call({ action: "schedule_add_attendees", payload: { schedule_id: "s", attendees: [] } }),
    ).rejects.toThrow("非空数组");
    await expect(
      call({ action: "schedule_list", payload: { cal_id: "c", limit: 2000 } }),
    ).rejects.toThrow("1~1000");
    await expect(
      call({ action: "schedule_get", payload: { schedule_id_list: ["s"] } }, ["schedule.write"]),
    ).rejects.toThrow("schedule.read");
    expect(app.calls).toHaveLength(0);
  });

  test("scope 不足时拒绝并留痕", async () => {
    const { call, store } = setup();
    await expect(
      call({ action: "schedule_cancel", payload: { schedule_id: "s" } }, ["schedule.read"]),
    ).rejects.toThrow("schedule.write");

    const audits = store.listAudit({ requestId: "req_schedule_tools", limit: 20 });
    expect(
      audits.some((item) => item.action === "SCHEDULE_SCHEDULE_CANCEL" && item.result === "REJECTED"),
    ).toBe(true);
  });

  test("未配置日程客户端时返回 SCHEDULE_UNAVAILABLE", async () => {
    const { call } = setup({ withClient: false });
    await expect(call({ action: "calendar_get", payload: { cal_id_list: ["c"] } })).rejects.toMatchObject({
      code: "SCHEDULE_UNAVAILABLE",
    });
  });

  test("配置默认日历后自动补 cal_id，显式传参不覆盖", async () => {
    const { app, call } = setup({ defaultCalId: "cal_default" });

    const listed = (await call({ action: "schedule_list", payload: {} })) as Record<string, unknown>;
    expect(app.calls[0]?.params).toMatchObject({ cal_id: "cal_default" });
    expect(listed.injected_from).toBe("config");
    expect(listed.injected_fields).toEqual(["cal_id"]);

    const calendar = (await call({ action: "calendar_get", payload: {} })) as Record<string, unknown>;
    expect(app.calls[1]?.params).toMatchObject({ cal_id_list: ["cal_default"] });
    expect(calendar.injected_fields).toEqual(["cal_id_list"]);

    const created = (await call({
      action: "schedule_create",
      payload: { schedule: { summary: "周会", start_time: 1, end_time: 2 } },
    })) as Record<string, unknown>;
    expect((app.calls[2]?.params.schedule as Record<string, unknown>).cal_id).toBe("cal_default");
    expect(created.injected_fields).toEqual(["schedule.cal_id"]);

    const explicit = (await call({ action: "schedule_list", payload: { cal_id: "cal_other" } })) as Record<
      string,
      unknown
    >;
    expect(app.calls[3]?.params).toMatchObject({ cal_id: "cal_other" });
    expect(explicit.injected_from).toBeUndefined();
  });

  test("未配置默认日历时，缺 cal_id 仍然报错", async () => {
    const { app, call } = setup();
    await expect(call({ action: "schedule_list", payload: {} })).rejects.toThrow("cal_id");
    expect(app.calls).toHaveLength(0);
  });

  test("未配置默认日历时，用创建台账回填 cal_id", async () => {
    const { store, app, call } = setup();
    store.upsertAppResource({
      plane: "app",
      resourceType: "schedule",
      externalId: "sch_1",
      parentId: "cal_1",
      title: "企业例会",
      caller: "caller_1",
      sourceAction: "schedule_create",
    });

    const listed = (await call({ action: "schedule_list", payload: {} })) as Record<string, unknown>;
    expect(app.calls[0]?.params).toMatchObject({ cal_id: "cal_1" });
    expect(listed.injected_from).toBe("ledger");
    expect(listed.injected_fields).toEqual(["cal_id"]);

    await call({ action: "calendar_get", payload: {} });
    expect(app.calls[1]?.params).toMatchObject({ cal_id_list: ["cal_1"] });
  });
});
