import { describe, expect, test } from "vitest";
import type { AuthContext } from "./auth.js";
import { openDatabase } from "./db.js";
import type { MeetingRoomAppClient } from "./meetingroom-app.js";
import {
  createMeetingRoomCategoryTools,
  listMeetingRoomToolActions,
  meetingRoomScopeOfAction,
} from "./meetingroom-tools.js";
import { Store } from "./store.js";

function makeAuth(scopes: string[]): AuthContext {
  return { callerId: "caller_1", scopes, requestId: "req_meetingroom_tools" };
}

class FakeMeetingRoomApp implements MeetingRoomAppClient {
  calls: { path: string; body: Record<string, unknown> }[] = [];

  async call(path: string, body: Record<string, unknown>) {
    this.calls.push({ path, body });
    return { errcode: 0, errmsg: "ok", echo: path };
  }
}

function setup(options: { app?: FakeMeetingRoomApp; withClient?: boolean } = {}) {
  const store = new Store(openDatabase(":memory:"));
  const app = options.app ?? new FakeMeetingRoomApp();
  const tools = createMeetingRoomCategoryTools({
    store,
    ...(options.withClient === false ? {} : { meetingroomApp: app }),
  });
  const tool = tools.find((item) => item.name === "app-meetingroom")!;
  const call = (args: Record<string, unknown>, scopes = ["meetingroom.read", "meetingroom.write"]) =>
    tool.handler(args, { auth: makeAuth(scopes) });
  return { store, app, call };
}

describe("app-meetingroom 工具", () => {
  test("动作覆盖官方会议室管理与预定十个接口", () => {
    const actions = listMeetingRoomToolActions();
    expect(actions).toHaveLength(10);
    expect(actions).toEqual(
      expect.arrayContaining([
        "meetingroom_add",
        "meetingroom_list",
        "meetingroom_edit",
        "meetingroom_delete",
        "booking_list",
        "booking_book",
        "booking_book_by_schedule",
        "booking_book_by_meeting",
        "booking_cancel",
        "booking_get",
      ]),
    );
    expect(meetingRoomScopeOfAction("meetingroom_list")).toBe("meetingroom.read");
    expect(meetingRoomScopeOfAction("booking_get")).toBe("meetingroom.read");
    expect(meetingRoomScopeOfAction("booking_book")).toBe("meetingroom.write");
  });

  test("添加会议室按官方字段透传到 meetingroom/add", async () => {
    const { app, call } = setup();
    const payload = {
      name: "18F-会议室",
      capacity: 10,
      city: "深圳",
      building: "腾讯大厦",
      floor: "18F",
      equipment: [1, 2, 3],
      coordinate: { latitude: "22.540503", longitude: "113.934528" },
      range: { user_list: ["zhangsan"], department_list: [1] },
    };
    await call({ action: "meetingroom_add", payload });
    expect(app.calls[0]).toMatchObject({ path: "/cgi-bin/oa/meetingroom/add", body: payload });
  });

  test("预定会议室透传到 book 并校验时长", async () => {
    const { app, call } = setup();
    const payload = {
      meetingroom_id: 1,
      subject: "周会",
      start_time: 1593532800,
      end_time: 1593534600,
      booker: "zhangsan",
      attendees: ["lisi"],
    };
    await call({ action: "booking_book", payload });
    expect(app.calls[0]).toMatchObject({ path: "/cgi-bin/oa/meetingroom/book", body: payload });
  });

  test("位置层级与参数校验不通过时不发请求", async () => {
    const { app, call } = setup();
    await expect(
      call({ action: "meetingroom_add", payload: { capacity: 10 } }),
    ).rejects.toThrow("name");
    await expect(
      call({ action: "meetingroom_add", payload: { name: "会议室", capacity: 0 } }),
    ).rejects.toThrow("capacity");
    await expect(
      call({ action: "meetingroom_add", payload: { name: "会议室", capacity: 5, city: "深圳" } }),
    ).rejects.toThrow("city / building / floor");
    await expect(
      call({ action: "meetingroom_add", payload: { name: "会议室", capacity: 5, equipment: [9] } }),
    ).rejects.toThrow("1-5");
    await expect(
      call({ action: "meetingroom_list", payload: { building: "腾讯大厦" } }),
    ).rejects.toThrow("city");
    await expect(
      call({ action: "meetingroom_list", payload: { floor: "18F" } }),
    ).rejects.toThrow("building");
    await expect(
      call({
        action: "booking_book",
        payload: { meetingroom_id: 1, start_time: 1000, end_time: 2000, booker: "zhangsan" },
      }),
    ).rejects.toThrow("30 分钟");
    await expect(
      call({
        action: "booking_book",
        payload: { meetingroom_id: 1, start_time: 2000, end_time: 1000, booker: "zhangsan" },
      }),
    ).rejects.toThrow("必须晚于");
    await expect(
      call({ action: "booking_cancel", payload: { booking_id: "bk_1", keep_schedule: 2 } }),
    ).rejects.toThrow("0 或 1");
    expect(app.calls).toHaveLength(0);
  });

  test("scope 不足时拒绝并留痕", async () => {
    const { call, store } = setup();
    await expect(
      call({ action: "meetingroom_delete", payload: { meetingroom_id: 1 } }, ["meetingroom.read"]),
    ).rejects.toThrow("meetingroom.write");

    const audits = store.listAudit({ requestId: "req_meetingroom_tools", limit: 20 });
    expect(
      audits.some(
        (item) => item.action === "MEETINGROOM_MEETINGROOM_DELETE" && item.result === "REJECTED",
      ),
    ).toBe(true);
  });

  test("未配置会议室客户端时返回 MEETINGROOM_UNAVAILABLE", async () => {
    const { call } = setup({ withClient: false });
    await expect(call({ action: "meetingroom_list" })).rejects.toMatchObject({
      code: "MEETINGROOM_UNAVAILABLE",
    });
  });
});
