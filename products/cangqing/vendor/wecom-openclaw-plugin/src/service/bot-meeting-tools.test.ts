import { describe, expect, test } from "vitest";
import type { AuthContext } from "./auth.js";
import type { BotMeetingClient } from "./bot-meeting-http.js";
import {
  botMeetingScopeOfAction,
  createBotMeetingCategoryTools,
  listBotMeetingToolActions,
} from "./bot-meeting-tools.js";
import { openDatabase } from "./db.js";
import { Store } from "./store.js";

function makeAuth(scopes: string[]): AuthContext {
  return { callerId: "caller_1", scopes, requestId: "req_bot_meeting" };
}

class FakeBotMeeting implements BotMeetingClient {
  calls: { tool: string; args: Record<string, unknown> }[] = [];

  async invoke(tool: string, args: Record<string, unknown>) {
    this.calls.push({ tool, args });
    return { errcode: 0, errmsg: "ok", tool };
  }
}

function setup(options: { withClient?: boolean } = {}) {
  const store = new Store(openDatabase(":memory:"));
  const client = new FakeBotMeeting();
  const tools = createBotMeetingCategoryTools({
    store,
    ...(options.withClient === false ? {} : { botMeeting: client }),
  });
  const tool = tools.find((item) => item.name === "bot-meeting")!;
  const call = (args: Record<string, unknown>, scopes = ["meeting.read", "meeting.write"]) =>
    tool.handler(args, { auth: makeAuth(scopes) });
  return { store, client, call };
}

describe("bot-meeting 工具", () => {
  test("动作与官方 robot-meeting 十个工具一一对应", () => {
    expect(listBotMeetingToolActions()).toEqual([
      "meeting_cancel",
      "meeting_create",
      "meeting_get",
      "meeting_list",
      "meeting_search",
      "meeting_update",
      "meeting_original_get",
      "meeting_rooms_search",
      "meeting_rooms_buildings_list",
      "calendar_schedules_free_list",
    ]);
    expect(botMeetingScopeOfAction("meeting_get")).toBe("meeting.read");
    expect(botMeetingScopeOfAction("meeting_create")).toBe("meeting.write");
    expect(botMeetingScopeOfAction("meeting_rooms_search")).toBe("meeting.read");
  });

  test("读类参数原样透传", async () => {
    const { client, call } = setup();
    const listPayload = {
      begin_time: "2026-11-01 00:00:00",
      end_time: "2026-11-30 23:59:59",
      limit: 20,
    };
    await call({ action: "meeting_list", payload: listPayload });
    await call({ action: "meeting_search", payload: { keywords: ["项目评审"], limit: 20 } });
    await call({ action: "meeting_rooms_buildings_list", payload: {} });
    expect(client.calls.map((item) => item.tool)).toEqual([
      "meeting_list",
      "meeting_search",
      "meeting_rooms_buildings_list",
    ]);
    expect(client.calls[0].args).toEqual(listPayload);
  });

  test("创建会议按官方字段透传", async () => {
    const { client, call } = setup();
    const payload = {
      subject: "项目周会",
      begin_time: "2026-11-08 14:00:00",
      end_time: "2026-11-08 15:00:00",
      attendees: [{ userid: "wo_1" }],
      location: "广州媒体港",
      timezone: { timezone_id: "Asia/Shanghai", timezone_offset: 28800 },
    };
    await call({ action: "meeting_create", payload });
    expect(client.calls[0]).toMatchObject({ tool: "meeting_create", args: payload });
  });

  test("缺少必填参数或参数非法时不发请求", async () => {
    const { client, call } = setup();
    await expect(call({ action: "meeting_create", payload: { subject: "周会" } })).rejects.toThrow(
      "begin_time",
    );
    await expect(call({ action: "meeting_get", payload: {} })).rejects.toThrow("meeting_ids");
    await expect(
      call({
        action: "meeting_get",
        payload: {
          meeting_ids: Array.from({ length: 11 }, (_, index) => ({ meeting_id: `mt_${index}` })),
        },
      }),
    ).rejects.toThrow("最多 10 个");
    await expect(
      call({ action: "meeting_get", payload: { meeting_ids: ["mt_1"] } }),
    ).rejects.toThrow("对象数组");
    await expect(call({ action: "meeting_search", payload: { keywords: [] } })).rejects.toThrow(
      "keywords",
    );
    await expect(call({ action: "meeting_search", payload: { keywords: [" "] } })).rejects.toThrow(
      "空字符串",
    );
    await expect(
      call({ action: "meeting_list", payload: { begin_time: "2026-11-01 00:00:00" } }),
    ).rejects.toThrow("同时传入或同时省略");
    await expect(
      call({ action: "meeting_original_get", payload: { meeting_id: "mt_1", media_index: -1 } }),
    ).rejects.toThrow("media_index");
    await expect(
      call({ action: "meeting_original_get", payload: { meeting_id: "mt_1", limit: 501 } }),
    ).rejects.toThrow("1~500");
    await expect(
      call({ action: "meeting_update", payload: { meeting_id: "mt_1" } }),
    ).rejects.toThrow("至少需要提供一个待修改字段");
    await expect(
      call({
        action: "meeting_update",
        payload: { meeting_id: "mt_1", add_attendees: ["wo_1"] },
      }),
    ).rejects.toThrow("参会人 userid 不能为空");
    await expect(
      call({ action: "meeting_rooms_search", payload: { begin_time: "2026-11-08 14:00:00" } }),
    ).rejects.toThrow("end_time");
    await expect(
      call({
        action: "meeting_rooms_search",
        payload: { begin_time: "2026-11-08 14:00:00", end_time: "2026-11-08 15:00:00", limit: 101 },
      }),
    ).rejects.toThrow("1~100");
    await expect(
      call({
        action: "calendar_schedules_free_list",
        payload: { userids: [], begin_time: "2026-11-08 09:00:00", end_time: "2026-11-08 18:00:00" },
      }),
    ).rejects.toThrow("非空对象数组");
    expect(client.calls).toHaveLength(0);
  });

  test("scope 不足时拒绝并留痕", async () => {
    const { call, store } = setup();
    await expect(
      call({ action: "meeting_cancel", payload: { meeting_id: "mt_1" } }, ["meeting.read"]),
    ).rejects.toThrow("meeting.write");
    const audits = store.listAudit({ requestId: "req_bot_meeting", limit: 20 });
    expect(
      audits.some(
        (item) => item.action === "BOT_MEETING_MEETING_CANCEL" && item.result === "REJECTED",
      ),
    ).toBe(true);
  });

  test("未配置机器人会议客户端时返回 BOT_MEETING_UNAVAILABLE", async () => {
    const { call } = setup({ withClient: false });
    await expect(call({ action: "meeting_list" })).rejects.toMatchObject({
      code: "BOT_MEETING_UNAVAILABLE",
    });
  });
});
