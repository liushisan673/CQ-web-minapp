import { describe, expect, test } from "vitest";
import { createHttpScheduleAppClient, mapScheduleError } from "./schedule-app.js";

function jsonResponse(body: Record<string, unknown>, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("自建应用日程客户端", () => {
  test("POST 透传 JSON 并携带 access_token", async () => {
    const requests: { url: string; init?: RequestInit }[] = [];
    const client = createHttpScheduleAppClient({
      corpId: "ww_test",
      appSecret: "secret",
      tokenProvider: async () => "TOKEN",
      fetchImpl: (async (url: string | URL | Request, init?: RequestInit) => {
        requests.push({ url: String(url), init });
        return jsonResponse({ errcode: 0, errmsg: "ok", schedule_id: "SCH_1" });
      }) as typeof fetch,
    });

    const result = await client.call("/cgi-bin/oa/schedule/add", {
      schedule: { start_time: 100, end_time: 200 },
    });
    expect(result.schedule_id).toBe("SCH_1");
    expect(requests[0].url).toContain("/cgi-bin/oa/schedule/add?access_token=TOKEN");
    expect(requests[0].init?.method).toBe("POST");
    expect(String(requests[0].init?.body)).toContain('"start_time":100');
  });

  test("token 失效时强刷并重试一次", async () => {
    const tokens: boolean[] = [];
    let calls = 0;
    const client = createHttpScheduleAppClient({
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

    await client.call("/cgi-bin/oa/calendar/get", { cal_id_list: ["cal_1"] });
    expect(tokens).toEqual([false, true]);
    expect(calls).toBe(2);
  });

  test("无日程权限时给出可执行提示", () => {
    const error = mapScheduleError(48002, "api forbidden");
    expect(error.code).toBe("FORBIDDEN_SCOPE");
    expect(error.details).toMatchObject({ next_action: expect.stringContaining("协作-日程") });
  });

  test("重复日程模式错误映射为参数错误", () => {
    expect(mapScheduleError(90482, "op_start_time not match").code).toBe("INVALID_REQUEST");
    expect(mapScheduleError(90484, "cannot repeat").code).toBe("INVALID_REQUEST");
    expect(mapScheduleError(90485, "not repeat").code).toBe("INVALID_REQUEST");
  });
});
