import { describe, expect, test } from "vitest";
import { ServiceError } from "./errors.js";
import { createHttpWedocAppClient, mapWedocError } from "./wedoc-app.js";

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function makeClient(
  handler: (url: string, init?: RequestInit) => Response | Promise<Response>,
  tokenProvider?: (forceRefresh?: boolean) => Promise<string>,
) {
  const urls: string[] = [];
  const bodies: unknown[] = [];
  const client = createHttpWedocAppClient({
    corpId: "ww_test",
    appSecret: "secret",
    tokenProvider: tokenProvider ?? (async () => "token_1"),
    fetchImpl: (async (input: RequestInfo | URL, init?: RequestInit) => {
      urls.push(String(input));
      if (init?.body) bodies.push(JSON.parse(String(init.body)));
      return handler(String(input), init);
    }) as typeof fetch,
  });
  return { client, urls, bodies };
}

describe("wedoc app client", () => {
  test("按官方路径调用并带 access_token", async () => {
    const { client, urls, bodies } = makeClient(() =>
      jsonResponse({ errcode: 0, errmsg: "ok", docid: "doc_1" }),
    );
    const result = await client.call("/cgi-bin/wedoc/create_doc", {
      doc_type: 3,
      doc_name: "周报",
    });
    expect(result.docid).toBe("doc_1");
    expect(urls[0]).toContain("/cgi-bin/wedoc/create_doc");
    expect(urls[0]).toContain("access_token=token_1");
    expect(bodies[0]).toEqual({ doc_type: 3, doc_name: "周报" });
  });

  test("token 失效时强刷并重试一次", async () => {
    const tokens: boolean[] = [];
    let calls = 0;
    const { client } = makeClient(
      () => {
        calls += 1;
        return calls === 1
          ? jsonResponse({ errcode: 42001, errmsg: "access_token expired" })
          : jsonResponse({ errcode: 0, errmsg: "ok" });
      },
      async (force) => {
        tokens.push(Boolean(force));
        return force ? "token_2" : "token_1";
      },
    );
    await client.call("/cgi-bin/wedoc/get_doc_base_info", { docid: "doc_1" });
    expect(tokens).toEqual([false, true]);
    expect(calls).toBe(2);
  });

  test("Webhook 只带 key，不注入 access_token", async () => {
    const { client, urls } = makeClient(() => jsonResponse({ errcode: 0, errmsg: "ok" }));
    await client.callWebhook("wh_key", { add_records: [] });
    expect(urls[0]).toContain("/cgi-bin/wedoc/smartsheet/webhook");
    expect(urls[0]).toContain("key=wh_key");
    expect(urls[0]).not.toContain("access_token");
  });

  test("HTTP 403 与业务错误码按稳定错误码返回", async () => {
    const { client } = makeClient(() => jsonResponse({}, 403));
    await expect(client.call("/cgi-bin/wedoc/del_doc", { docid: "x" })).rejects.toMatchObject({
      code: "FORBIDDEN_RESOURCE",
    });

    expect(mapWedocError(48002, "api forbidden").code).toBe("FORBIDDEN_SCOPE");
    expect(mapWedocError(640008, "no permission").code).toBe("FORBIDDEN_RESOURCE");
    expect(mapWedocError(301085, "invalid docid").code).toBe("INVALID_REQUEST");
    expect(mapWedocError(851003, "no authority").code).toBe("FORBIDDEN_RESOURCE");
    expect(mapWedocError(99999, "unknown").code).toBe("WECOM_API_ERROR");
  });

  test("非 JSON 响应返回结构化错误", async () => {
    const { client } = makeClient(() => new Response("<html>", { status: 200 }));
    await expect(client.call("/cgi-bin/wedoc/create_doc", {})).rejects.toBeInstanceOf(
      ServiceError,
    );
  });
});
