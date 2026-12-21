import { describe, expect, test } from "vitest";
import { createHttpHrAppClient, mapHrError } from "./hr-app.js";

function jsonResponse(body: Record<string, unknown>, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("自建应用人事助手客户端", () => {
  test("GET 获取字段配置并携带 access_token", async () => {
    const requests: { url: string; init?: RequestInit }[] = [];
    const client = createHttpHrAppClient({
      corpId: "ww_test",
      appSecret: "secret",
      tokenProvider: async () => "TOKEN",
      fetchImpl: (async (url: string | URL | Request, init?: RequestInit) => {
        requests.push({ url: String(url), init });
        return jsonResponse({ errcode: 0, errmsg: "ok", group_list: [] });
      }) as typeof fetch,
    });

    const result = await client.get("/cgi-bin/hr/get_fields");
    expect(result.group_list).toEqual([]);
    expect(requests[0].url).toContain("/cgi-bin/hr/get_fields?access_token=TOKEN");
    expect(requests[0].init?.method).toBe("GET");
    expect(requests[0].init?.body).toBeUndefined();
  });

  test("POST 花名册接口透传 JSON", async () => {
    const requests: { url: string; init?: RequestInit }[] = [];
    const client = createHttpHrAppClient({
      corpId: "ww_test",
      appSecret: "secret",
      tokenProvider: async () => "TOKEN",
      fetchImpl: (async (url: string | URL | Request, init?: RequestInit) => {
        requests.push({ url: String(url), init });
        return jsonResponse({ errcode: 0, errmsg: "ok", field_info: [] });
      }) as typeof fetch,
    });

    const result = await client.post("/cgi-bin/hr/get_staff_info", {
      userid: "zhangsan",
      get_all: true,
    });
    expect(result.field_info).toEqual([]);
    expect(requests[0].init?.method).toBe("POST");
    expect(String(requests[0].init?.body)).toContain('"userid":"zhangsan"');
  });

  test("token 失效时强刷并重试一次", async () => {
    const tokens: boolean[] = [];
    let calls = 0;
    const client = createHttpHrAppClient({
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

    await client.get("/cgi-bin/hr/get_fields");
    expect(tokens).toEqual([false, true]);
    expect(calls).toBe(2);
  });

  test("无权限、参数、成员与系统错误映射", () => {
    expect(mapHrError(48002, "api forbidden").code).toBe("FORBIDDEN_SCOPE");
    expect(mapHrError(301021, "bad param").code).toBe("INVALID_REQUEST");
    expect(mapHrError(301069, "userid not found").code).toBe("INVALID_REQUEST");
    expect(mapHrError(301070, "system error").code).toBe("WECOM_API_ERROR");
    expect(mapHrError(60020, "ip not allowed").code).toBe("WECOM_API_ERROR");
    expect(mapHrError(45009, "freq limit").code).toBe("RATE_LIMITED");
  });
});
