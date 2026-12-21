import { describe, expect, test } from "vitest";
import type { AuthContext } from "./auth.js";
import { openDatabase } from "./db.js";
import { createEmailCategoryTools, emailScopeOfAction, listEmailToolActions } from "./email-tools.js";
import type { ExmailAppClient } from "./exmail-app.js";
import { Store } from "./store.js";

function makeAuth(scopes: string[]): AuthContext {
  return { callerId: "caller_1", scopes, requestId: "req_email_tools" };
}

class FakeEmailApp implements ExmailAppClient {
  calls: { path: string; params: Record<string, unknown>; method: "GET" | "POST" }[] = [];

  async call(path: string, params: Record<string, unknown>, method: "GET" | "POST" = "POST") {
    this.calls.push({ path, params, method });
    return { errcode: 0, errmsg: "ok", echo: path };
  }
}

function setup(options: { app?: FakeEmailApp; withClient?: boolean } = {}) {
  const store = new Store(openDatabase(":memory:"));
  const app = options.app ?? new FakeEmailApp();
  const tools = createEmailCategoryTools({
    store,
    ...(options.withClient === false ? {} : { emailApp: app }),
  });
  const tool = tools.find((item) => item.name === "app-email")!;
  const call = (
    args: Record<string, unknown>,
    scopes = ["email.read", "email.write"],
  ) => tool.handler(args, { auth: makeAuth(scopes) });
  return { store, app, tool, call };
}

describe("app-email 工具", () => {
  test("动作清单覆盖官方四类邮件接口", () => {
    const actions = listEmailToolActions();
    expect(actions).toHaveLength(21);
    expect(actions).toEqual(
      expect.arrayContaining([
        "send_mail",
        "send_schedule_mail",
        "send_meeting_mail",
        "list_inbox",
        "read_mail",
        "get_account",
        "update_account",
        "group_create",
        "group_update",
        "group_delete",
        "group_get",
        "group_search",
        "publicmail_create",
        "publicmail_update",
        "publicmail_delete",
        "publicmail_get",
        "publicmail_search",
        "useroption_get",
        "useroption_update",
        "account_act",
        "mail_newcount",
      ]),
    );
    expect(emailScopeOfAction("send_mail")).toBe("email.write");
    expect(emailScopeOfAction("read_mail")).toBe("email.read");
    expect(emailScopeOfAction("group_search")).toBe("email.read");
  });

  test("发送普通邮件按官方字段透传到 compose_send", async () => {
    const { app, call } = setup();
    const payload = {
      to: { emails: ["a@example.com"], userids: ["william"] },
      cc: { userids: ["panyy"] },
      subject: "周报",
      content: "<p>本周进展</p>",
      content_type: "html",
      attachment_list: [{ file_name: "a.txt", content: "aGVsbG8=" }],
    };
    const result = (await call({ action: "send_mail", payload })) as Record<string, unknown>;
    expect(result.action).toBe("send_mail");
    expect(app.calls).toHaveLength(1);
    expect(app.calls[0]).toMatchObject({
      path: "/cgi-bin/exmail/app/compose_send",
      method: "POST",
      params: payload,
    });
  });

  test("GET 类接口使用 query 传参", async () => {
    const { app, call } = setup();
    await call({ action: "group_search", payload: { fuzzy: 1, groupid: "dev@gzdev.com" } });
    expect(app.calls[0]).toMatchObject({
      path: "/cgi-bin/exmail/group/search",
      method: "GET",
      params: { fuzzy: 1, groupid: "dev@gzdev.com" },
    });
  });

  test("缺少必填参数时不发请求", async () => {
    const { app, call } = setup();
    await expect(call({ action: "send_mail", payload: { to: { emails: ["a@b.com"] } } })).rejects.toThrow(
      "subject",
    );
    await expect(
      call({ action: "send_mail", payload: { to: { emails: [] }, subject: "s", content: "c" } }),
    ).rejects.toThrow("emails 或 userids");
    await expect(
      call({ action: "send_schedule_mail", payload: { to: { emails: ["a@b.com"] }, subject: "s", content: "c", schedule: { start_time: 1 } } }),
    ).rejects.toThrow("start_time 与 end_time");
    await expect(
      call({ action: "group_create", payload: { groupid: "g@b.com", groupname: "g" } }),
    ).rejects.toThrow("至少一项");
    await expect(call({ action: "account_act", payload: { type: 2 } })).rejects.toThrow(
      "userid 或 publicemail_id",
    );
    expect(app.calls).toHaveLength(0);
  });

  test("scope 不足时拒绝并留痕", async () => {
    const { call, store } = setup();
    await expect(
      call({ action: "send_mail", payload: { to: { emails: ["a@b.com"] }, subject: "s", content: "c" } }, [
        "email.read",
      ]),
    ).rejects.toThrow("email.write");

    const audits = store.listAudit({ requestId: "req_email_tools", limit: 20 });
    expect(audits.some((item) => item.action === "EMAIL_SEND_MAIL" && item.result === "REJECTED")).toBe(
      true,
    );
  });

  test("未配置邮件客户端时返回 EMAIL_UNAVAILABLE", async () => {
    const { call } = setup({ withClient: false });
    await expect(call({ action: "get_account" })).rejects.toMatchObject({
      code: "EMAIL_UNAVAILABLE",
    });
  });
});
