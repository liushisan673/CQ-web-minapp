import { describe, expect, test } from "vitest";
import { createHttpExmailAppClient, mapExmailError } from "./exmail-app.js";

function jsonResponse(body: Record<string, unknown>, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("自建应用邮件客户端", () => {
  test("POST 透传 JSON 并携带 access_token", async () => {
    const requests: { url: string; init?: RequestInit }[] = [];
    const client = createHttpExmailAppClient({
      corpId: "ww_test",
      appSecret: "secret",
      tokenProvider: async () => "TOKEN",
      fetchImpl: (async (url: string | URL | Request, init?: RequestInit) => {
        requests.push({ url: String(url), init });
        return jsonResponse({ errcode: 0, errmsg: "ok", email: "app@example.com" });
      }) as typeof fetch,
    });

    const result = await client.call("/cgi-bin/exmail/app/get_email_alias", {});
    expect(result.email).toBe("app@example.com");
    expect(requests[0].url).toContain("/cgi-bin/exmail/app/get_email_alias?access_token=TOKEN");
    expect(requests[0].init?.method).toBe("POST");
  });

  test("GET 参数拼到 query，不发送请求体", async () => {
    const requests: { url: string; init?: RequestInit }[] = [];
    const client = createHttpExmailAppClient({
      corpId: "ww_test",
      appSecret: "secret",
      tokenProvider: async () => "TOKEN",
      fetchImpl: (async (url: string | URL | Request, init?: RequestInit) => {
        requests.push({ url: String(url), init });
        return jsonResponse({ errcode: 0, errmsg: "ok", groups: [] });
      }) as typeof fetch,
    });

    await client.call("/cgi-bin/exmail/group/search", { fuzzy: 1, groupid: "dev@gz.com" }, "GET");
    const url = new URL(requests[0].url);
    expect(url.searchParams.get("fuzzy")).toBe("1");
    expect(url.searchParams.get("groupid")).toBe("dev@gz.com");
    expect(url.searchParams.get("access_token")).toBe("TOKEN");
    expect(requests[0].init?.method).toBe("GET");
    expect(requests[0].init?.body).toBeUndefined();
  });

  test("token 失效时强刷并重试一次", async () => {
    const tokens: boolean[] = [];
    let calls = 0;
    const client = createHttpExmailAppClient({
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

    await client.call("/cgi-bin/exmail/app/get_email_alias", {});
    expect(tokens).toEqual([false, true]);
    expect(calls).toBe(2);
  });

  test("无邮件权限时给出可执行提示", () => {
    const error = mapExmailError(48002, "api forbidden");
    expect(error.code).toBe("FORBIDDEN_SCOPE");
    expect(error.details).toMatchObject({ next_action: expect.stringContaining("协作-邮件") });
  });
});
