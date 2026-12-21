import { describe, expect, test } from "vitest";
import { createHttpTodoAppClient, mapTodoError } from "./todo-app.js";

function jsonResponse(body: Record<string, unknown>, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("自建应用待办客户端", () => {
  test("POST 透传 JSON 并携带 access_token", async () => {
    const requests: { url: string; init?: RequestInit }[] = [];
    const client = createHttpTodoAppClient({
      corpId: "ww_test",
      appSecret: "secret",
      tokenProvider: async () => "TOKEN",
      fetchImpl: (async (url: string | URL | Request, init?: RequestInit) => {
        requests.push({ url: String(url), init });
        return jsonResponse({ errcode: 0, errmsg: "ok", content: "完成述职PPT" });
      }) as typeof fetch,
    });

    const result = await client.call("/cgi-bin/todo/get", { todo_id: "TODO_1" });
    expect(result.content).toBe("完成述职PPT");
    expect(requests[0].url).toContain("/cgi-bin/todo/get?access_token=TOKEN");
    expect(requests[0].init?.method).toBe("POST");
    expect(String(requests[0].init?.body)).toContain('"todo_id":"TODO_1"');
  });

  test("token 失效时强刷并重试一次", async () => {
    const tokens: boolean[] = [];
    let calls = 0;
    const client = createHttpTodoAppClient({
      corpId: "ww_test",
      appSecret: "secret",
      tokenProvider: async (forceRefresh?: boolean) => {
        tokens.push(Boolean(forceRefresh));
        return forceRefresh ? "TOKEN_NEW" : "TOKEN_OLD";
      },
      fetchImpl: (async () => {
        calls += 1;
        if (calls === 1) return jsonResponse({ errcode: 42001, errmsg: "expired" });
        return jsonResponse({ errcode: 0, errmsg: "ok" });
      }) as typeof fetch,
    });

    await client.call("/cgi-bin/todo/update", { todo_id: "TODO_1", status: 0 });
    expect(tokens).toEqual([false, true]);
    expect(calls).toBe(2);
  });

  test("无待办权限时给出可执行提示", () => {
    const error = mapTodoError(48002, "api forbidden");
    expect(error.code).toBe("FORBIDDEN_SCOPE");
    expect(error.details).toMatchObject({ next_action: expect.stringContaining("根部门") });
  });

  test("可信 IP 与参与人参数错误映射", () => {
    expect(mapTodoError(60020, "ip not allowed").code).toBe("WECOM_API_ERROR");
    expect(mapTodoError(40003, "invalid userid").code).toBe("INVALID_REQUEST");
    expect(mapTodoError(45009, "freq limit").code).toBe("RATE_LIMITED");
  });
});
