import { describe, expect, test } from "vitest";
import type { ServiceConfig } from "./config.js";
import { WeComClient } from "./wecom-client.js";

function config(corpId: string): ServiceConfig {
  return {
    enabled: true,
    host: "127.0.0.1",
    port: 0,
    dbPath: ":memory:",
    callbackPath: "/wecom/callback",
    tenantId: "tenant_1",
    corpId,
    agentId: 1000002,
    appSecret: "secret",
    callbackToken: "token",
    encodingAESKey: "a".repeat(43),
    dedupeTtlHours: 72,
    callbackMaxSkewSeconds: 300,
    maxInboundPerMinute: 30,
    subscriptionMaxAttempts: 5,
    subscriptionTimeoutMs: 2000,
    allowInsecureSubscriptions: true,
    callers: [],
    mcpStdioCaller: "local",
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function queueFetch(responses: Response[]) {
  const calls: { url: string; init?: RequestInit }[] = [];
  const fetchImpl = (async (input: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: String(input), init });
    const next = responses.shift();
    if (!next) throw new Error("unexpected fetch");
    return next;
  }) as unknown as typeof fetch;
  return { fetchImpl, calls };
}

describe("wecom client", () => {
  test("40014 自动刷新 token 并重试一次", async () => {
    const { fetchImpl, calls } = queueFetch([
      json({ access_token: "t1", expires_in: 7200 }),
      json({ errcode: 40014, errmsg: "invalid token" }),
      json({ access_token: "t2", expires_in: 7200 }),
      json({ errcode: 0, errmsg: "ok" }),
    ]);
    const client = new WeComClient(config("ww_retry"), { fetchImpl });
    await expect(client.sendMessage({ toUser: "u1", text: "hi" })).resolves.toEqual({ chunks: 1 });
    const sends = calls.filter((item) => item.url.includes("/message/send"));
    expect(sends).toHaveLength(2);
    expect(sends[0]!.url).toContain("access_token=t1");
    expect(sends[1]!.url).toContain("access_token=t2");
  });

  test("60020 给出可信 IP 明确提示", async () => {
    const { fetchImpl } = queueFetch([
      json({ access_token: "t1", expires_in: 7200 }),
      json({ errcode: 60020, errmsg: "not allow to access from your ip" }),
    ]);
    const client = new WeComClient(config("ww_ip"), { fetchImpl });
    await expect(client.sendMessage({ toUser: "u1", text: "hi" })).rejects.toThrow(/可信 IP/);
  });

  test("45009 映射为 RATE_LIMITED", async () => {
    const { fetchImpl } = queueFetch([
      json({ access_token: "t1", expires_in: 7200 }),
      json({ errcode: 45009, errmsg: "api freq out of limit" }),
    ]);
    const client = new WeComClient(config("ww_rate"), { fetchImpl });
    await expect(client.sendMessage({ toUser: "u1", text: "hi" })).rejects.toMatchObject({
      code: "RATE_LIMITED",
    });
  });

  test("发送媒体使用对应 msgtype 与 media_id", async () => {
    const { fetchImpl, calls } = queueFetch([
      json({ access_token: "t1", expires_in: 7200 }),
      json({ errcode: 0 }),
    ]);
    const client = new WeComClient(config("ww_media"), { fetchImpl });
    await client.sendMedia({ toUser: "u1", mediaType: "image", mediaId: "media_1" });
    const send = calls.find((item) => item.url.includes("/message/send"));
    expect(send).toBeTruthy();
    expect(JSON.parse(String(send!.init!.body))).toMatchObject({
      msgtype: "image",
      image: { media_id: "media_1" },
    });
  });

  test("上传媒体返回 media_id", async () => {
    const { fetchImpl, calls } = queueFetch([
      json({ access_token: "t1", expires_in: 7200 }),
      json({ media_id: "media_uploaded" }),
    ]);
    const client = new WeComClient(config("ww_upload"), { fetchImpl });
    const result = await client.uploadMedia({
      mediaType: "file",
      filename: "a.txt",
      buffer: Buffer.from("hello"),
    });
    expect(result).toEqual({ mediaId: "media_uploaded", type: "file" });
    const upload = calls.find((item) => item.url.includes("/media/upload"));
    expect(upload?.url).toContain("type=file");
    expect(upload?.init?.body).toBeInstanceOf(FormData);
  });

  test("下载媒体返回二进制与文件名", async () => {
    const { fetchImpl, calls } = queueFetch([
      json({ access_token: "t1", expires_in: 7200 }),
      new Response(Buffer.from("png-bytes"), {
        status: 200,
        headers: {
          "content-type": "image/png",
          "content-disposition": 'attachment; filename="a.png"',
        },
      }),
    ]);
    const client = new WeComClient(config("ww_download"), { fetchImpl });
    const result = await client.downloadMedia("media_1");
    expect(result.buffer.toString()).toBe("png-bytes");
    expect(result.contentType).toContain("image/png");
    expect(result.filename).toBe("a.png");
    expect(calls.some((item) => item.url.includes("/media/get"))).toBe(true);
  });
});
