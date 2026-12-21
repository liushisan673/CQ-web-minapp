import { describe, expect, test } from "vitest";
import type { AuthContext } from "./auth.js";
import {
  botEmailScopeOfAction,
  createBotEmailCategoryTools,
  listBotEmailToolActions,
} from "./bot-email-tools.js";
import type { BotMailClient } from "./bot-mail-http.js";
import { openDatabase } from "./db.js";
import { Store } from "./store.js";

function makeAuth(scopes: string[]): AuthContext {
  return { callerId: "caller_1", scopes, requestId: "req_bot_email" };
}

class FakeBotMail implements BotMailClient {
  calls: { tool: string; args: Record<string, unknown> }[] = [];

  async invoke(tool: string, args: Record<string, unknown>) {
    this.calls.push({ tool, args });
    return { errcode: 0, errmsg: "ok", tool };
  }
}

function setup(options: { withClient?: boolean } = {}) {
  const store = new Store(openDatabase(":memory:"));
  const client = new FakeBotMail();
  const tools = createBotEmailCategoryTools({
    store,
    ...(options.withClient === false ? {} : { botMail: client }),
  });
  const tool = tools.find((item) => item.name === "bot-email")!;
  const call = (
    args: Record<string, unknown>,
    scopes = ["email.read", "email.write"],
  ) => tool.handler(args, { auth: makeAuth(scopes) });
  return { store, client, call };
}

describe("bot-email 工具", () => {
  test("动作与官方 robot-mail 五个工具一一对应", () => {
    expect(listBotEmailToolActions()).toEqual([
      "mail_get",
      "mail_search",
      "mail_send",
      "media_download",
      "media_upload",
    ]);
    expect(botEmailScopeOfAction("mail_get")).toBe("email.read");
    expect(botEmailScopeOfAction("mail_send")).toBe("email.write");
    expect(botEmailScopeOfAction("media_upload")).toBe("email.write");
  });

  test("mail_search 参数原样透传", async () => {
    const { client, call } = setup();
    const payload = {
      begin_time: "2026-08-01 00:00:00",
      end_time: "2026-08-31 23:59:59",
      keywords: ["周报"],
      folder_names: ["INBOX"],
      only_unread: true,
      limit: 20,
    };
    const result = (await call({ action: "mail_search", payload })) as Record<string, unknown>;
    expect(result.action).toBe("mail_search");
    expect(client.calls[0]).toEqual({ tool: "mail_search", args: payload });
  });

  test("mail_send 支持普通发送、回复、转发与日程会议", async () => {
    const { client, call } = setup();
    await call({
      action: "mail_send",
      payload: {
        to: { emails: ["a@example.com"], userids: ["william"] },
        subject: "周报",
        content: "# 本周进展",
      },
    });
    await call({
      action: "mail_send",
      payload: { reply: { last_mail_id: "mid_1", reply_all: true }, content: "收到" },
    });
    await call({
      action: "mail_send",
      payload: {
        forward: { last_mail_id: "mid_2" },
        to: { emails: ["b@example.com"] },
        content: "转发",
      },
    });
    await call({
      action: "mail_send",
      payload: {
        to: { emails: ["c@example.com"] },
        content: "会议邀请",
        schedule: { begin_time: "2026-08-20 10:00:00", end_time: "2026-08-20 11:00:00" },
        meeting: {},
      },
    });
    expect(client.calls.map((item) => item.tool)).toEqual([
      "mail_send",
      "mail_send",
      "mail_send",
      "mail_send",
    ]);
  });

  test("mail_send 校验正文、互斥模式与日程必填", async () => {
    const { call } = setup();
    await expect(
      call({ action: "mail_send", payload: { to: { emails: ["a@b.com"] }, subject: "s" } }),
    ).rejects.toThrow("content");
    await expect(
      call({
        action: "mail_send",
        payload: {
          to: { emails: ["a@b.com"] },
          content: "x",
          reply: { last_mail_id: "mid_1" },
          forward: { last_mail_id: "mid_2" },
        },
      }),
    ).rejects.toThrow("互斥");
    await expect(
      call({ action: "mail_send", payload: { to: { emails: ["a@b.com"] }, content: "x", meeting: {} } }),
    ).rejects.toThrow("schedule");
    await expect(
      call({
        action: "mail_send",
        payload: { to: { emails: ["a@b.com"] }, content: "x", schedule: { begin_time: "2026-08-20 10:00:00" } },
      }),
    ).rejects.toThrow("begin_time 与 end_time");
    await expect(
      call({ action: "mail_send", payload: { content: "x" } }),
    ).rejects.toThrow("emails 或 userids");
  });

  test("mail_get 与 media_upload 校验上限和类型", async () => {
    const { call } = setup();
    await expect(call({ action: "mail_get", payload: { mail_ids: [] } })).rejects.toThrow("非空数组");
    await expect(
      call({ action: "mail_get", payload: { mail_ids: Array.from({ length: 101 }, (_, i) => String(i)) } }),
    ).rejects.toThrow("最多读取 100");
    await expect(
      call({
        action: "media_upload",
        payload: { file_name: "a.txt", base64_content: "aGVsbG8=", type: "doc" },
      }),
    ).rejects.toThrow("image/voice/video/file");
  });

  test("scope 不足时拒绝并留痕", async () => {
    const { call, store } = setup();
    await expect(
      call({ action: "mail_send", payload: { to: { emails: ["a@b.com"] }, content: "x" } }, [
        "email.read",
      ]),
    ).rejects.toThrow("email.write");
    const audits = store.listAudit({ requestId: "req_bot_email", limit: 20 });
    expect(
      audits.some((item) => item.action === "BOT_EMAIL_MAIL_SEND" && item.result === "REJECTED"),
    ).toBe(true);
  });

  test("未配置机器人邮件客户端时返回 BOT_EMAIL_UNAVAILABLE", async () => {
    const { call } = setup({ withClient: false });
    await expect(call({ action: "mail_search" })).rejects.toMatchObject({
      code: "BOT_EMAIL_UNAVAILABLE",
    });
  });
});
