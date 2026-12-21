import { describe, expect, test } from "vitest";
import { createHttpBotScheduleClient, mapUpstreamError } from "./bot-schedule-http.js";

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

describe("robot-schedule 客户端", () => {
  test("按 JSON-RPC tools/call 调用并解析 content[0].text", async () => {
    const requests: { url: string; body?: BodyInit | null }[] = [];
    const client = createHttpBotScheduleClient({
      apiKey: "KEY",
      fetchImpl: (async (url: string | URL | Request, init?: RequestInit) => {
        requests.push({ url: String(url), body: init?.body });
        return jsonResponse(rpcResult({ schedule_list: [{ schedule_id: "s_1" }] }));
      }) as typeof fetch,
    });

    const result = await client.invoke("calendar_schedules_list", { calendar_id: "cal_1" });
    expect(result.schedule_list).toEqual([{ schedule_id: "s_1" }]);
    expect(requests[0].url).toContain("/mcp/v2/bot/schedule?apikey=KEY");
    expect(JSON.parse(String(requests[0].body))).toEqual({
      jsonrpc: "2.0",
      id: 1,
      method: "tools/call",
      params: { name: "calendar_schedules_list", arguments: { calendar_id: "cal_1" } },
    });
  });

  test("兼容 SSE 响应帧", async () => {
    const client = createHttpBotScheduleClient({
      apiKey: "KEY",
      fetchImpl: (async () =>
        new Response(`event: message\ndata: ${JSON.stringify(rpcResult({ ok: true }))}\n\n`, {
          status: 200,
          headers: { "content-type": "text/event-stream" },
        })) as typeof fetch,
    });
    await expect(client.invoke("calendar_schedules_get", { schedule_id: "s_1" })).resolves.toMatchObject(
      { ok: true },
    );
  });

  test("工具错误文本映射为稳定错误码", async () => {
    const client = createHttpBotScheduleClient({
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
    await expect(client.invoke("calendar_schedules_get", { schedule_id: "s_1" })).rejects.toMatchObject(
      { code: "FORBIDDEN_RESOURCE" },
    );
  });

  test("401/403 提示去机器人后台授权日程能力", async () => {
    const client = createHttpBotScheduleClient({
      apiKey: "KEY",
      fetchImpl: (async () => jsonResponse({}, 403)) as typeof fetch,
    });
    await expect(client.invoke("calendar_schedules_list", {})).rejects.toMatchObject({
      code: "FORBIDDEN_RESOURCE",
      details: { next_action: expect.stringContaining("可使用权限") },
    });
  });

  test("404 映射为 BOT_SCHEDULE_UNAVAILABLE 并提示检查配置", async () => {
    const client = createHttpBotScheduleClient({
      apiKey: "KEY",
      fetchImpl: (async () => jsonResponse({ error: "MCP path not found" }, 404)) as typeof fetch,
    });
    await expect(client.invoke("calendar_schedules_list", {})).rejects.toMatchObject({
      code: "BOT_SCHEDULE_UNAVAILABLE",
      details: { next_action: expect.stringContaining("WECOM_BOT_SCHEDULE_BASE_URL") },
    });
  });

  test("权限错误码带可执行提示", () => {
    const error = mapUpstreamError(851003, "forbidden");
    expect(error.code).toBe("FORBIDDEN_RESOURCE");
    const unauthorized = mapUpstreamError(850002, "no authorization");
    expect(unauthorized.code).toBe("FORBIDDEN_RESOURCE");
    expect(unauthorized.details).toMatchObject({ next_action: expect.stringContaining("可使用权限") });
  });
});
