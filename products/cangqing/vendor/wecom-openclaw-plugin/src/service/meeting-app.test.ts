import { describe, expect, test } from "vitest";
import { createHttpMeetingAppClient, mapMeetingError } from "./meeting-app.js";

function jsonResponse(body: Record<string, unknown>, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("自建应用会议客户端", () => {
  test("POST 透传 JSON 并携带 access_token", async () => {
    const requests: { url: string; init?: RequestInit }[] = [];
    const client = createHttpMeetingAppClient({
      corpId: "ww_test",
      appSecret: "secret",
      tokenProvider: async () => "TOKEN",
      fetchImpl: (async (url: string | URL | Request, init?: RequestInit) => {
        requests.push({ url: String(url), init });
        return jsonResponse({ errcode: 0, errmsg: "ok", meetingid: "mt_1" });
      }) as typeof fetch,
    });

    const result = await client.call("/cgi-bin/meeting/create", { title: "评审" });
    expect(result.meetingid).toBe("mt_1");
    expect(requests[0].url).toContain("/cgi-bin/meeting/create?access_token=TOKEN");
    expect(requests[0].init?.method).toBe("POST");
    expect(String(requests[0].init?.body)).toContain('"title":"评审"');
  });

  test("token 失效时强刷并重试一次", async () => {
    const tokens: boolean[] = [];
    let calls = 0;
    const client = createHttpMeetingAppClient({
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

    await client.call("/cgi-bin/meeting/cancel", { meetingid: "mt_1" });
    expect(tokens).toEqual([false, true]);
    expect(calls).toBe(2);
  });

  test("无会议权限时给出可执行提示", () => {
    const error = mapMeetingError(48002, "api forbidden");
    expect(error.code).toBe("FORBIDDEN_SCOPE");
    expect(error.details).toMatchObject({ next_action: expect.stringContaining("协作-会议-API") });
  });

  test("可信 IP 与参数错误映射", () => {
    expect(mapMeetingError(60020, "ip not allowed").code).toBe("WECOM_API_ERROR");
    expect(mapMeetingError(40003, "invalid userid").code).toBe("INVALID_REQUEST");
    expect(mapMeetingError(45009, "freq limit").code).toBe("RATE_LIMITED");
  });
});
