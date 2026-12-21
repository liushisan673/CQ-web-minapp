import { describe, expect, test } from "vitest";
import type { AuthContext } from "./auth.js";
import type { BotMeetingClient } from "./bot-meeting-http.js";
import { openDatabase } from "./db.js";
import { ServiceError } from "./errors.js";
import type { MeetingAppClient } from "./meeting-app.js";
import {
  createMeetingCategoryTools,
  listMeetingToolActions,
  meetingScopeOfAction,
} from "./meeting-tools.js";
import { Store } from "./store.js";

function makeAuth(scopes: string[]): AuthContext {
  return { callerId: "caller_1", scopes, requestId: "req_meeting_tools" };
}

class FakeMeetingApp implements MeetingAppClient {
  calls: { path: string; body: Record<string, unknown> }[] = [];
  failWith?: ServiceError;

  constructor(failWith?: ServiceError) {
    this.failWith = failWith;
  }

  async call(path: string, body: Record<string, unknown>) {
    this.calls.push({ path, body });
    if (this.failWith) throw this.failWith;
    return { errcode: 0, errmsg: "ok", echo: path };
  }
}

class FakeBotMeeting implements BotMeetingClient {
  calls: { tool: string; args: Record<string, unknown> }[] = [];

  async invoke(tool: string, args: Record<string, unknown>) {
    this.calls.push({ tool, args });
    return { errcode: 0, errmsg: "ok" };
  }
}

function setup(
  options: {
    app?: FakeMeetingApp;
    withClient?: boolean;
    botMeeting?: FakeBotMeeting;
    defaultAdminUserid?: string;
  } = {},
) {
  const store = new Store(openDatabase(":memory:"));
  const app = options.app ?? new FakeMeetingApp();
  const tools = createMeetingCategoryTools({
    store,
    ...(options.withClient === false ? {} : { meetingApp: app }),
    ...(options.botMeeting ? { botMeeting: options.botMeeting } : {}),
    ...(options.defaultAdminUserid ? { defaultAdminUserid: options.defaultAdminUserid } : {}),
  });
  const tool = tools.find((item) => item.name === "app-meeting")!;
  const call = (args: Record<string, unknown>, scopes = ["meeting.read", "meeting.write"]) =>
    tool.handler(args, { auth: makeAuth(scopes) });
  return { store, app, tool, call };
}

const futureStart = () => Math.floor(Date.now() / 1000) + 3600;

describe("app-meeting 工具", () => {
  test("动作清单覆盖官方预约会议基础管理五个接口", () => {
    const actions = listMeetingToolActions();
    expect(actions).toEqual([
      "meeting_create",
      "meeting_update",
      "meeting_cancel",
      "meeting_get_info",
      "meeting_list_by_user",
    ]);
    expect(meetingScopeOfAction("meeting_create")).toBe("meeting.write");
    expect(meetingScopeOfAction("meeting_get_info")).toBe("meeting.read");
    expect(meetingScopeOfAction("meeting_list_by_user")).toBe("meeting.read");
  });

  test("创建会议按官方字段透传到 meeting/create", async () => {
    const { app, call } = setup();
    const payload = {
      admin_userid: "zhangsan",
      title: "需求评审",
      meeting_start: futureStart(),
      meeting_duration: 3600,
      attendees: { userid: ["lisi", "wangwu"] },
      settings: { password: "1234", enable_waiting_room: false },
    };
    const result = (await call({ action: "meeting_create", payload })) as Record<string, unknown>;
    expect(result.action).toBe("meeting_create");
    expect(app.calls[0]).toMatchObject({
      path: "/cgi-bin/meeting/create",
      body: payload,
    });
  });

  test("取消/详情/列表分别走官方路径", async () => {
    const { app, call } = setup();
    await call({ action: "meeting_cancel", payload: { meetingid: "mt_1" } });
    await call({ action: "meeting_get_info", payload: { meetingid: "mt_1" } });
    await call({
      action: "meeting_list_by_user",
      payload: { userid: "zhangsan", begin_time: 1_700_000_000, end_time: 1_700_086_400, limit: 50 },
    });
    expect(app.calls.map((item) => item.path)).toEqual([
      "/cgi-bin/meeting/cancel",
      "/cgi-bin/meeting/get_info",
      "/cgi-bin/meeting/get_user_meetingid",
    ]);
  });

  test("缺少必填参数或参数非法时不发请求", async () => {
    const { app, call } = setup();
    await expect(call({ action: "meeting_create", payload: {} })).rejects.toThrow("admin_userid");
    await expect(
      call({
        action: "meeting_create",
        payload: { admin_userid: "u", title: "t", meeting_start: 1, meeting_duration: 3600 },
      }),
    ).rejects.toThrow("大于当前时间");
    await expect(
      call({
        action: "meeting_create",
        payload: {
          admin_userid: "u",
          title: "t",
          meeting_start: futureStart(),
          meeting_duration: 100,
        },
      }),
    ).rejects.toThrow("300~86399");
    await expect(
      call({
        action: "meeting_create",
        payload: {
          admin_userid: "u",
          title: "t",
          meeting_start: futureStart(),
          meeting_duration: 3600,
          attendees: { userid: "lisi" },
        },
      }),
    ).rejects.toThrow("attendees.userid");
    await expect(
      call({
        action: "meeting_create",
        payload: {
          admin_userid: "u",
          title: "t",
          meeting_start: futureStart(),
          meeting_duration: 3600,
          settings: { password: "12" },
        },
      }),
    ).rejects.toThrow("4~6 位纯数字");
    await expect(
      call({ action: "meeting_update", payload: { meetingid: "mt_1", meeting_start: futureStart() } }),
    ).rejects.toThrow("同时指定 meeting_duration");
    await expect(
      call({ action: "meeting_list_by_user", payload: { userid: "u", begin_time: 1 } }),
    ).rejects.toThrow("同时传入或同时省略");
    await expect(
      call({
        action: "meeting_list_by_user",
        payload: { userid: "u", begin_time: 1, end_time: 1 + 181 * 86400 },
      }),
    ).rejects.toThrow("180 天");
    await expect(
      call({ action: "meeting_list_by_user", payload: { userid: "u", limit: 101 } }),
    ).rejects.toThrow("1~100");
    expect(app.calls).toHaveLength(0);
  });

  test("scope 不足时拒绝并留痕", async () => {
    const { call, store } = setup();
    await expect(
      call({ action: "meeting_cancel", payload: { meetingid: "mt_1" } }, ["meeting.read"]),
    ).rejects.toThrow("meeting.write");

    const audits = store.listAudit({ requestId: "req_meeting_tools", limit: 20 });
    expect(
      audits.some(
        (item) => item.action === "MEETING_MEETING_CANCEL" && item.result === "REJECTED",
      ),
    ).toBe(true);
  });

  test("未配置会议客户端时返回 MEETING_UNAVAILABLE", async () => {
    const { call } = setup({ withClient: false });
    await expect(
      call({ action: "meeting_get_info", payload: { meetingid: "mt_1" } }),
    ).rejects.toMatchObject({ code: "MEETING_UNAVAILABLE" });
  });

  test("配置默认会议管理员后自动补 userid，显式传参不覆盖", async () => {
    const { app, call } = setup({ defaultAdminUserid: "admin_default" });

    const created = (await call({
      action: "meeting_create",
      payload: { title: "需求评审", meeting_start: futureStart(), meeting_duration: 3600 },
    })) as Record<string, unknown>;
    expect(app.calls[0]?.body).toMatchObject({ admin_userid: "admin_default" });
    expect(created.injected_fields).toEqual(["admin_userid"]);

    const listed = (await call({
      action: "meeting_list_by_user",
      payload: { begin_time: 1_700_000_000, end_time: 1_700_086_400 },
    })) as Record<string, unknown>;
    expect(app.calls[1]?.body).toMatchObject({ userid: "admin_default" });
    expect(listed.injected_fields).toEqual(["userid"]);

    await call({
      action: "meeting_create",
      payload: {
        admin_userid: "zhangsan",
        title: "需求评审",
        meeting_start: futureStart(),
        meeting_duration: 3600,
      },
    });
    expect(app.calls[2]?.body).toMatchObject({ admin_userid: "zhangsan" });
  });

  test("未配置默认会议管理员时，缺 userid 仍然报错", async () => {
    const { app, call } = setup();
    await expect(
      call({
        action: "meeting_list_by_user",
        payload: { begin_time: 1_700_000_000, end_time: 1_700_086_400 },
      }),
    ).rejects.toThrow("userid");
    expect(app.calls).toHaveLength(0);
  });

  test("app 取消报 90602 时，台账里的机器人会议自动转 bot-meeting 取消", async () => {
    const bot = new FakeBotMeeting();
    const { store, call } = setup({
      app: new FakeMeetingApp(new ServiceError("MEETING_ID_INVALID", "无效会议 ID（90602）")),
      botMeeting: bot,
    });
    store.upsertAppResource({
      plane: "bot",
      resourceType: "meeting",
      externalId: "mt_1",
      title: "企业例会",
      caller: "caller_1",
      sourceAction: "meeting_create",
    });

    const result = (await call({
      action: "meeting_cancel",
      payload: { meetingid: "mt_1" },
    })) as Record<string, unknown>;

    expect(result).toMatchObject({ action: "meeting_cancel", routed_to: "bot-meeting" });
    expect(bot.calls[0]).toMatchObject({
      tool: "meeting_cancel",
      args: { meeting_id: "mt_1" },
    });
  });

  test("90602 无法自动转取消时，按台账返回平面定位指引", async () => {
    const { store, call } = setup({
      app: new FakeMeetingApp(new ServiceError("MEETING_ID_INVALID", "无效会议 ID（90602）")),
    });
    store.upsertAppResource({
      plane: "bot",
      resourceType: "meeting",
      externalId: "mt_2",
      title: "企业例会",
      caller: "caller_1",
      sourceAction: "meeting_create",
    });

    await expect(
      call({ action: "meeting_cancel", payload: { meetingid: "mt_2" } }),
    ).rejects.toMatchObject({
      code: "MEETING_ID_INVALID",
      details: { plane: "bot", suggested_tool: "bot-meeting" },
    });
  });

  test("90602 且台账查不到时，提示先用 resolve 找回 ID", async () => {
    const { call } = setup({
      app: new FakeMeetingApp(new ServiceError("MEETING_ID_INVALID", "无效会议 ID（90602）")),
    });

    await expect(
      call({ action: "meeting_cancel", payload: { meetingid: "unknown_id" } }),
    ).rejects.toMatchObject({
      code: "MEETING_ID_INVALID",
      details: { suggested_tool: "wecom-resource" },
    });
  });
});
