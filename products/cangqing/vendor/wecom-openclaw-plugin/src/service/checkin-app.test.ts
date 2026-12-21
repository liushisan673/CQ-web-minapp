import { describe, expect, test } from "vitest";
import { createHttpCheckinAppClient, mapCheckinError } from "./checkin-app.js";

function jsonResponse(body: Record<string, unknown>, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("自建应用打卡客户端", () => {
  test("POST 透传 JSON 并携带 access_token", async () => {
    const requests: { url: string; init?: RequestInit }[] = [];
    const client = createHttpCheckinAppClient({
      corpId: "ww_test",
      appSecret: "secret",
      tokenProvider: async () => "TOKEN",
      fetchImpl: (async (url: string | URL | Request, init?: RequestInit) => {
        requests.push({ url: String(url), init });
        return jsonResponse({ errcode: 0, errmsg: "ok", group: [] });
      }) as typeof fetch,
    });

    const result = await client.call("/cgi-bin/checkin/getcorpcheckinoption", {});
    expect(result.group).toEqual([]);
    expect(requests[0].url).toContain("/cgi-bin/checkin/getcorpcheckinoption?access_token=TOKEN");
    expect(requests[0].init?.method).toBe("POST");
  });

  test("token 失效时强刷并重试一次", async () => {
    const tokens: boolean[] = [];
    let calls = 0;
    const client = createHttpCheckinAppClient({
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

    await client.call("/cgi-bin/checkin/getcheckindata", {});
    expect(tokens).toEqual([false, true]);
    expect(calls).toBe(2);
  });

  test("无打卡权限时给出可执行提示", () => {
    const error = mapCheckinError(48002, "api forbidden");
    expect(error.code).toBe("FORBIDDEN_SCOPE");
    expect(error.details).toMatchObject({
      next_action: expect.stringContaining("打卡-可调用接口的应用"),
    });
  });

  test("参数、人脸、可信 IP 与限流错误映射", () => {
    expect(mapCheckinError(301069, "userid not found").code).toBe("INVALID_REQUEST");
    expect(mapCheckinError(301072, "bad image").code).toBe("INVALID_REQUEST");
    expect(mapCheckinError(301071, "similar face").code).toBe("WECOM_API_ERROR");
    expect(mapCheckinError(60020, "ip not allowed").code).toBe("WECOM_API_ERROR");
    expect(mapCheckinError(45009, "freq limit").code).toBe("RATE_LIMITED");
  });
});
