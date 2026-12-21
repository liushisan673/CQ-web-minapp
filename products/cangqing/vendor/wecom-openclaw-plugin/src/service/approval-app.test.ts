import { describe, expect, test } from "vitest";
import { createHttpApprovalAppClient, mapApprovalError } from "./approval-app.js";

function jsonResponse(body: Record<string, unknown>, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("自建应用审批客户端", () => {
  test("POST 透传 JSON 并携带 access_token", async () => {
    const requests: { url: string; init?: RequestInit }[] = [];
    const client = createHttpApprovalAppClient({
      corpId: "ww_test",
      appSecret: "secret",
      tokenProvider: async () => "TOKEN",
      fetchImpl: (async (url: string | URL | Request, init?: RequestInit) => {
        requests.push({ url: String(url), init });
        return jsonResponse({ errcode: 0, errmsg: "ok", sp_no: "202601010001" });
      }) as typeof fetch,
    });

    const result = await client.call("/cgi-bin/oa/applyevent", { template_id: "tpl_1" });
    expect(result.sp_no).toBe("202601010001");
    expect(requests[0].url).toContain("/cgi-bin/oa/applyevent?access_token=TOKEN");
    expect(requests[0].init?.method).toBe("POST");
    expect(String(requests[0].init?.body)).toContain('"template_id":"tpl_1"');
  });

  test("token 失效时强刷并重试一次", async () => {
    const tokens: boolean[] = [];
    let calls = 0;
    const client = createHttpApprovalAppClient({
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

    await client.call("/cgi-bin/oa/getapprovaldetail", { sp_no: "202601010001" });
    expect(tokens).toEqual([false, true]);
    expect(calls).toBe(2);
  });

  test("无审批权限时给出可执行提示", () => {
    const error = mapApprovalError(301055, "no permission");
    expect(error.code).toBe("FORBIDDEN_SCOPE");
    expect(error.details).toMatchObject({
      next_action: expect.stringContaining("审批-可调用接口的应用"),
    });
  });

  test("可信 IP、参数与限流错误映射", () => {
    expect(mapApprovalError(60020, "ip not allowed").code).toBe("WECOM_API_ERROR");
    expect(mapApprovalError(301025, "invalid request").code).toBe("INVALID_REQUEST");
    expect(mapApprovalError(301079, "time conflict").code).toBe("INVALID_REQUEST");
    expect(mapApprovalError(301057, "internal error").code).toBe("WECOM_API_ERROR");
    expect(mapApprovalError(45009, "freq limit").code).toBe("RATE_LIMITED");
  });
});
