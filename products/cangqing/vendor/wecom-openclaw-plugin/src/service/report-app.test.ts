import { describe, expect, test } from "vitest";
import { createHttpReportAppClient, mapReportError } from "./report-app.js";

function jsonResponse(body: Record<string, unknown>, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("自建应用汇报客户端", () => {
  test("POST 透传 JSON 并携带 access_token", async () => {
    const requests: { url: string; init?: RequestInit }[] = [];
    const client = createHttpReportAppClient({
      corpId: "ww_test",
      appSecret: "secret",
      tokenProvider: async () => "TOKEN",
      fetchImpl: (async (url: string | URL | Request, init?: RequestInit) => {
        requests.push({ url: String(url), init });
        return jsonResponse({ errcode: 0, errmsg: "ok", journaluuid_list: [] });
      }) as typeof fetch,
    });

    const result = await client.call("/cgi-bin/oa/journal/get_record_list", { cursor: 0 });
    expect(result.journaluuid_list).toEqual([]);
    expect(requests[0].url).toContain("/cgi-bin/oa/journal/get_record_list?access_token=TOKEN");
    expect(requests[0].init?.method).toBe("POST");
    expect(String(requests[0].init?.body)).toContain('"cursor":0');
  });

  test("token 失效时强刷并重试一次", async () => {
    const tokens: boolean[] = [];
    let calls = 0;
    const client = createHttpReportAppClient({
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

    await client.call("/cgi-bin/oa/journal/get_record_detail", { journaluuid: "j_1" });
    expect(tokens).toEqual([false, true]);
    expect(calls).toBe(2);
  });

  test("无汇报权限时给出可执行提示", () => {
    const error = mapReportError(301065, "no permission");
    expect(error.code).toBe("FORBIDDEN_SCOPE");
    expect(error.details).toMatchObject({
      next_action: expect.stringContaining("汇报-可调用接口的应用"),
    });
  });

  test("参数、内部错误、可信 IP 与限流映射", () => {
    expect(mapReportError(301066, "bad request").code).toBe("INVALID_REQUEST");
    expect(mapReportError(301067, "internal error").code).toBe("WECOM_API_ERROR");
    expect(mapReportError(60020, "ip not allowed").code).toBe("WECOM_API_ERROR");
    expect(mapReportError(45009, "freq limit").code).toBe("RATE_LIMITED");
  });
});
