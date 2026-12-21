import { describe, expect, test } from "vitest";
import type { AuthContext } from "./auth.js";
import {
  botScheduleScopeOfAction,
  createBotScheduleCategoryTools,
  listBotScheduleToolActions,
} from "./bot-schedule-tools.js";
import type { BotScheduleClient } from "./bot-schedule-http.js";
import { openDatabase } from "./db.js";
import { Store } from "./store.js";

function makeAuth(scopes: string[]): AuthContext {
  return { callerId: "caller_1", scopes, requestId: "req_bot_schedule" };
}

class FakeBotSchedule implements BotScheduleClient {
  calls: { tool: string; args: Record<string, unknown> }[] = [];

  async invoke(tool: string, args: Record<string, unknown>) {
    this.calls.push({ tool, args });
    return { errcode: 0, errmsg: "ok", tool };
  }
}

function setup(options: { withClient?: boolean } = {}) {
  const store = new Store(openDatabase(":memory:"));
  const client = new FakeBotSchedule();
  const tools = createBotScheduleCategoryTools({
    store,
    ...(options.withClient === false ? {} : { botSchedule: client }),
  });
  const tool = tools.find((item) => item.name === "bot-schedule")!;
  const call = (
    args: Record<string, unknown>,
    scopes = ["schedule.read", "schedule.write"],
  ) => tool.handler(args, { auth: makeAuth(scopes) });
  return { store, client, call };
}

describe("bot-schedule 工具", () => {
  test("动作与官方 robot-schedule 九个工具一一对应", () => {
    expect(listBotScheduleToolActions()).toEqual([
      "calendar_schedules_cancel",
      "calendar_schedules_create",
      "calendar_schedules_get",
      "calendar_schedules_list",
      "calendar_schedules_search",
      "calendar_schedules_update",
      "calendar_schedules_free_list",
      "meeting_rooms_search",
      "meeting_rooms_buildings_list",
    ]);
    expect(botScheduleScopeOfAction("calendar_schedules_get")).toBe("schedule.read");
    expect(botScheduleScopeOfAction("calendar_schedules_create")).toBe("schedule.write");
    expect(botScheduleScopeOfAction("meeting_rooms_search")).toBe("schedule.read");
  });

  test("读类参数原样透传", async () => {
    const { client, call } = setup();
    const payload = {
      calendar_id: "cal_1",
      begin_time: "2026-11-01 00:00:00",
      end_time: "2026-11-30 23:59:59",
    };
    await call({ action: "calendar_schedules_list", payload });
    await call({ action: "meeting_rooms_search", payload: { keyword: "A 栋" } });
    expect(client.calls.map((item) => item.tool)).toEqual([
      "calendar_schedules_list",
      "meeting_rooms_search",
    ]);
    expect(client.calls[0].args).toEqual(payload);
  });

  test("写类动作校验 schedule_id", async () => {
    const { call } = setup();
    for (const action of [
      "calendar_schedules_get",
      "calendar_schedules_update",
      "calendar_schedules_cancel",
    ]) {
      await expect(call({ action, payload: {} })).rejects.toThrow("缺少必填参数：schedule_id");
    }
  });

  test("scope 不足时拒绝并留痕", async () => {
    const { call, store } = setup();
    await expect(
      call({ action: "calendar_schedules_create", payload: { summary: "周会" } }, ["schedule.read"]),
    ).rejects.toThrow("schedule.write");
    const audits = store.listAudit({ requestId: "req_bot_schedule", limit: 20 });
    expect(
      audits.some(
        (item) => item.action === "BOT_SCHEDULE_CALENDAR_SCHEDULES_CREATE" && item.result === "REJECTED",
      ),
    ).toBe(true);
  });

  test("未配置机器人日程客户端时返回 BOT_SCHEDULE_UNAVAILABLE", async () => {
    const { call } = setup({ withClient: false });
    await expect(call({ action: "calendar_schedules_list" })).rejects.toMatchObject({
      code: "BOT_SCHEDULE_UNAVAILABLE",
    });
  });
});
