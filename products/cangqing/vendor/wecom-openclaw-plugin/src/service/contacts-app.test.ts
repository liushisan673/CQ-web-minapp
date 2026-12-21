import { describe, expect, test } from "vitest";
import { createHttpContactsAppClient, mapContactsError } from "./contacts-app.js";

function jsonResponse(body: Record<string, unknown>, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("自建应用通讯录客户端", () => {
  test("先取 token，再按 POST 透传 JSON", async () => {
    const requests: { url: string; init?: RequestInit }[] = [];
    const client = createHttpContactsAppClient({
      corpId: "ww_test",
      secret: "CONTACTS_SECRET",
      fetchImpl: (async (url: string | URL | Request, init?: RequestInit) => {
        requests.push({ url: String(url), init });
        if (String(url).includes("/cgi-bin/gettoken")) {
          return jsonResponse({ errcode: 0, errmsg: "ok", access_token: "TOKEN", expires_in: 7200 });
        }
        return jsonResponse({ errcode: 0, errmsg: "ok", userid: "zhangsan" });
      }) as typeof fetch,
    });

    const result = await client.call("/cgi-bin/user/create", {
      userid: "zhangsan",
      name: "张三",
    });
    expect(result.userid).toBe("zhangsan");
    expect(requests[0].url).toContain(
      "/cgi-bin/gettoken?corpid=ww_test&corpsecret=CONTACTS_SECRET",
    );
    expect(requests[1].url).toContain("/cgi-bin/user/create?access_token=TOKEN");
    expect(requests[1].init?.method).toBe("POST");
    expect(String(requests[1].init?.body)).toContain('"userid":"zhangsan"');
  });

  test("GET 接口把参数放到 query 上", async () => {
    const requests: string[] = [];
    const client = createHttpContactsAppClient({
      corpId: "ww_test",
      secret: "S",
      fetchImpl: (async (url: string | URL | Request) => {
        requests.push(String(url));
        if (String(url).includes("/cgi-bin/gettoken")) {
          return jsonResponse({ errcode: 0, access_token: "TOKEN", expires_in: 7200 });
        }
        return jsonResponse({ errcode: 0, errmsg: "ok" });
      }) as typeof fetch,
    });

    await client.call("/cgi-bin/user/get", { userid: "zhangsan" }, "GET");
    expect(requests[1]).toContain("/cgi-bin/user/get?access_token=TOKEN");
    expect(requests[1]).toContain("userid=zhangsan");
  });

  test("token 失效时强刷并重试一次", async () => {
    let tokenCalls = 0;
    let apiCalls = 0;
    const client = createHttpContactsAppClient({
      corpId: "ww_test",
      secret: "S",
      fetchImpl: (async (url: string | URL | Request) => {
        if (String(url).includes("/cgi-bin/gettoken")) {
          tokenCalls += 1;
          return jsonResponse({ errcode: 0, access_token: `TOKEN_${tokenCalls}`, expires_in: 7200 });
        }
        apiCalls += 1;
        if (apiCalls === 1) return jsonResponse({ errcode: 42001, errmsg: "expired" });
        return jsonResponse({ errcode: 0, errmsg: "ok" });
      }) as typeof fetch,
    });

    await client.call("/cgi-bin/department/list", {}, "GET");
    expect(tokenCalls).toBe(2);
    expect(apiCalls).toBe(2);
  });

  test("权限与参数错误映射", () => {
    const forbidden = mapContactsError(60011, "not in scope");
    expect(forbidden.code).toBe("FORBIDDEN_SCOPE");
    expect(forbidden.details).toMatchObject({
      next_action: expect.stringContaining("WECOM_CONTACTS_SECRET"),
    });
    expect(mapContactsError(48002, "no api").code).toBe("FORBIDDEN_SCOPE");
    expect(mapContactsError(60020, "ip").code).toBe("WECOM_API_ERROR");
    expect(mapContactsError(60111, "userid not found").code).toBe("INVALID_REQUEST");
    expect(mapContactsError(45009, "freq").code).toBe("RATE_LIMITED");
  });
});
