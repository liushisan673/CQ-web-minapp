import { describe, expect, test } from "vitest";
import { createHttpMeetingRoomAppClient, mapMeetingRoomError } from "./meetingroom-app.js";

function jsonResponse(body: Record<string, unknown>, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("自建应用会议室客户端", () => {
  test("POST 透传 JSON 并携带 access_token", async () => {
    const requests: { url: string; init?: RequestInit }[] = [];
    const client = createHttpMeetingRoomAppClient({
      corpId: "ww_test",
      appSecret: "secret",
      tokenProvider: async () => "TOKEN",
      fetchImpl: (async (url: string | URL | Request, init?: RequestInit) => {
        requests.push({ url: String(url), init });
        return jsonResponse({ errcode: 0, errmsg: "ok", meetingroom_id: 1 });
      }) as typeof fetch,
    });

    const result = await client.call("/cgi-bin/oa/meetingroom/add", {
      name: "18F-会议室",
      capacity: 10,
    });
    expect(result.meetingroom_id).toBe(1);
    expect(requests[0].url).toContain("/cgi-bin/oa/meetingroom/add?access_token=TOKEN");
    expect(requests[0].init?.method).toBe("POST");
    expect(String(requests[0].init?.body)).toContain('"capacity":10');
  });

  test("token 失效时强刷并重试一次", async () => {
    const tokens: boolean[] = [];
    let calls = 0;
    const client = createHttpMeetingRoomAppClient({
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

    await client.call("/cgi-bin/oa/meetingroom/list", {});
    expect(tokens).toEqual([false, true]);
    expect(calls).toBe(2);
  });

  test("无会议室权限时给出可执行提示", () => {
    const error = mapMeetingRoomError(48002, "api forbidden");
    expect(error.code).toBe("FORBIDDEN_SCOPE");
    expect(error.details).toMatchObject({ next_action: expect.stringContaining("应用管理-会议室") });
  });

  test("可信 IP 与参数错误映射", () => {
    expect(mapMeetingRoomError(60020, "ip not allowed").code).toBe("WECOM_API_ERROR");
    expect(mapMeetingRoomError(40058, "invalid param").code).toBe("INVALID_REQUEST");
    expect(mapMeetingRoomError(45009, "freq limit").code).toBe("RATE_LIMITED");
  });
});
