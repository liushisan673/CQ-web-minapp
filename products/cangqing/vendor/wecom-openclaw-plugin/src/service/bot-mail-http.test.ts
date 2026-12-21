import { describe, expect, test } from "vitest";
import { createHttpBotMailClient, mapUpstreamError } from "./bot-mail-http.js";

function jsonResponse(body: Record<string, unknown>, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function rpcResult(payload: unknown): Record<string, unknown> {
  return {
    jsonrpc: "2.0",
    id: 1,
    result: {
      content: [{ type: "text", text: typeof payload === "string" ? payload : JSON.stringify(payload) }],
    },
  };
}

describe("robot-mail 客户端", () => {
  test("按 JSON-RPC tools/call 调用并解析 content[0].text", async () => {
    const requests: { url: string; body?: BodyInit | null }[] = [];
    const client = createHttpBotMailClient({
      apiKey: "KEY",
      fetchImpl: (async (url: string | URL | Request, init?: RequestInit) => {
        requests.push({ url: String(url), body: init?.body });
        return jsonResponse(rpcResult({ list: [{ mail_id: "mid_1" }] }));
      }) as typeof fetch,
    });

    const result = await client.invoke("mail_search", { keywords: ["周报"] });
    expect(result.list).toEqual([{ mail_id: "mid_1" }]);
    expect(requests[0].url).toContain("/mcp/v2/bot/mail?apikey=KEY");
    expect(JSON.parse(String(requests[0].body))).toEqual({
      jsonrpc: "2.0",
      id: 1,
      method: "tools/call",
      params: { name: "mail_search", arguments: { keywords: ["周报"] } },
    });
  });

  test("兼容 SSE 响应帧", async () => {
    const client = createHttpBotMailClient({
      apiKey: "KEY",
      fetchImpl: (async () =>
        new Response(`event: message\ndata: ${JSON.stringify(rpcResult({ ok: true }))}\n\n`, {
          status: 200,
          headers: { "content-type": "text/event-stream" },
        })) as typeof fetch,
    });
    await expect(client.invoke("mail_get", { mail_ids: ["m1"] })).resolves.toMatchObject({ ok: true });
  });

  test("工具错误文本映射为稳定错误码", async () => {
    const client = createHttpBotMailClient({
      apiKey: "KEY",
      fetchImpl: (async () =>
        jsonResponse({
          jsonrpc: "2.0",
          id: 1,
          result: {
            isError: true,
            content: [{ type: "text", text: JSON.stringify({ errcode: 640008, errmsg: "no auth" }) }],
          },
        })) as typeof fetch,
    });
    await expect(client.invoke("mail_get", { mail_ids: ["m1"] })).rejects.toMatchObject({
      code: "FORBIDDEN_RESOURCE",
    });
  });

  test("401/403 提示去机器人后台授权邮件能力", async () => {
    const client = createHttpBotMailClient({
      apiKey: "KEY",
      fetchImpl: (async () => jsonResponse({}, 403)) as typeof fetch,
    });
    await expect(client.invoke("mail_search", {})).rejects.toMatchObject({
      code: "FORBIDDEN_RESOURCE",
      details: { next_action: expect.stringContaining("可使用权限") },
    });
  });

  test("权限错误码带可执行提示", () => {
    const error = mapUpstreamError(851003, "forbidden");
    expect(error.code).toBe("FORBIDDEN_RESOURCE");
    const unauthorized = mapUpstreamError(850002, "no authorization");
    expect(unauthorized.code).toBe("FORBIDDEN_RESOURCE");
    expect(unauthorized.details).toMatchObject({ next_action: expect.stringContaining("可使用权限") });
  });

  test("680220 提示邮件查询仅支持前后 7 天", () => {
    const error = mapUpstreamError(680220, "仅支持查看当前时刻前后 7 天以内的邮件信息");
    expect(error.code).toBe("INVALID_REQUEST");
    expect(error.details).toMatchObject({ next_action: expect.stringContaining("7 天") });
  });
});
