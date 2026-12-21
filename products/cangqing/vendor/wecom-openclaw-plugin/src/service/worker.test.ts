import crypto from "node:crypto";
import { createServer } from "node:http";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, test } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import type { KfClient, KfMediaDownload } from "./kf.js";
import { Store } from "./store.js";
import { DispatchWorker } from "./worker.js";

const SECRET = "subscription_secret_123456";

function makeConfig(): ServiceConfig {
  return {
    enabled: true,
    host: "127.0.0.1",
    port: 0,
    dbPath: ":memory:",
    callbackPath: "/wecom/callback",
    tenantId: "tenant_1",
    corpId: "ww_test_corp",
    agentId: 1000002,
    appSecret: "app_secret",
    callbackToken: "token",
    encodingAESKey: "a".repeat(43),
    dedupeTtlHours: 72,
    callbackMaxSkewSeconds: 300,
    maxInboundPerMinute: 30,
    subscriptionMaxAttempts: 2,
    subscriptionTimeoutMs: 2000,
    allowInsecureSubscriptions: true,
    callers: [],
    mcpStdioCaller: "local",
  };
}

const servers: ReturnType<typeof createServer>[] = [];

afterEach(async () => {
  await Promise.all(
    servers.splice(0).map(
      (server) =>
        new Promise<void>((resolve) => {
          server.close(() => resolve());
        }),
    ),
  );
});

describe("dispatch worker", () => {
  test("入站任务按订阅投递并带签名", async () => {
    let received: { body: string; headers: Record<string, string | string[] | undefined> } | null = null;
    const server = createServer((req, res) => {
      const chunks: Buffer[] = [];
      req.on("data", (chunk: Buffer) => chunks.push(chunk));
      req.on("end", () => {
        received = { body: Buffer.concat(chunks).toString("utf8"), headers: req.headers };
        res.statusCode = 200;
        res.end("ok");
      });
    });
    servers.push(server);
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    const address = server.address();
    const port = typeof address === "object" && address ? address.port : 0;

    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    store.createSubscription(`http://127.0.0.1:${port}/hook`, SECRET, ["wecom.message.received"]);

    const payload = JSON.stringify({
      event_id: "in_demo",
      event_type: "wecom.message.received",
      tenant_id: "tenant_1",
      conversation_key: "wecom:ww_test_corp:user:zhangsan",
      text: "你好",
    });
    store.insertInboundJob({
      id: "in_demo",
      dedupeKey: "dedupe_demo",
      corpId: "ww_test_corp",
      externalUserId: "zhangsan",
      conversationKey: "wecom:ww_test_corp:user:zhangsan",
      msgType: "text",
      payload,
      maxAttempts: 2,
    });

    const worker = new DispatchWorker(config, store);
    await worker.tick();

    expect(received).not.toBeNull();
    const captured = received as unknown as { body: string; headers: Record<string, string | string[] | undefined> };
    expect(captured.body).toBe(payload);
    const timestamp = String(captured.headers["x-wecom-timestamp"]);
    const expected = `sha256=${crypto.createHmac("sha256", SECRET).update(`${timestamp}.${payload}`).digest("hex")}`;
    expect(captured.headers["x-wecom-signature"]).toBe(expected);
    expect(store.stats().delivery).toEqual({ DONE: 1 });
  });

  test("投递失败进入重试而非直接丢弃", async () => {
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    store.createSubscription("http://127.0.0.1:1/unreachable", SECRET, ["wecom.message.received"]);
    store.insertInboundJob({
      id: "in_fail",
      dedupeKey: "dedupe_fail",
      corpId: "ww_test_corp",
      externalUserId: "zhangsan",
      conversationKey: "wecom:ww_test_corp:user:zhangsan",
      msgType: "text",
      payload: JSON.stringify({ event_id: "in_fail", event_type: "wecom.message.received" }),
      maxAttempts: 2,
    });

    const worker = new DispatchWorker(config, store);
    await worker.tick();
    expect(store.stats().delivery).toEqual({ PENDING: 1 });
  });

  test("客服入站媒体：用 KF 客户端下载并落盘，payload.media 替换为本地 URL", async () => {
    const config = makeConfig();
    const mediaDir = mkdtempSync(join(tmpdir(), "wecom-kf-media-"));
    config.mediaDir = mediaDir;
    const store = new Store(openDatabase(":memory:"));
    store.createSubscription("http://127.0.0.1:1/kf-hook", SECRET, ["wecom.kf.message.received"]);

    const downloaded: string[] = [];
    const kf = {
      downloadMedia: async (input: { mediaId: string }): Promise<KfMediaDownload> => {
        downloaded.push(input.mediaId);
        return { buffer: Buffer.from("kf-media-bytes"), contentType: "image/png" };
      },
    } as unknown as KfClient;

    store.insertInboundJob({
      id: "in_kf_media",
      dedupeKey: "dedupe_kf_media",
      corpId: "ww_test_corp",
      externalUserId: "ext_user",
      conversationKey: "wecom:ww_test_corp:kf:kf_1:ext_user",
      msgType: "image",
      payload: JSON.stringify({
        event_id: "in_kf_media",
        event_type: "wecom.kf.message.received",
        channel: "wecom_kf",
        open_kf_id: "kf_1",
        external_message_id: "kf_msg_1",
        msg_type: "image",
        media: { media_id: "mm_kf_1", media_type: "image" },
      }),
      maxAttempts: 2,
    });

    const worker = new DispatchWorker(config, store, undefined, kf);
    await worker.tick();

    expect(downloaded).toEqual(["mm_kf_1"]);
    const [delivery] = store.listDeliveries({ status: "PENDING", limit: 10 });
    expect(delivery).toBeDefined();
    const body = JSON.parse(delivery!.body) as { media?: { id?: string; url?: string } };
    expect(body.media?.id).toBeTruthy();
    expect(body.media?.url).toBe(`/v1/media/${body.media!.id}`);

    const media = store.getMedia(body.media!.id!);
    expect(media).toBeDefined();
    expect(media!.media_id).toBe("mm_kf_1");
    expect(media!.content_type).toBe("image/png");
    expect(readFileSync(media!.file_path)).toEqual(Buffer.from("kf-media-bytes"));

    rmSync(mediaDir, { recursive: true, force: true });
  });

  test("客服入站媒体：KF 客户端未注入时原样分发不阻塞", async () => {
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    store.createSubscription("http://127.0.0.1:1/kf-hook", SECRET, ["wecom.kf.message.received"]);
    store.insertInboundJob({
      id: "in_kf_media2",
      dedupeKey: "dedupe_kf_media2",
      corpId: "ww_test_corp",
      externalUserId: "ext_user",
      conversationKey: "wecom:ww_test_corp:kf:kf_1:ext_user",
      msgType: "image",
      payload: JSON.stringify({
        event_id: "in_kf_media2",
        event_type: "wecom.kf.message.received",
        channel: "wecom_kf",
        msg_type: "image",
        media: { media_id: "mm_kf_2", media_type: "image" },
      }),
      maxAttempts: 2,
    });

    const worker = new DispatchWorker(config, store);
    await worker.tick();

    expect(store.stats().delivery).toEqual({ PENDING: 1 });
    const [delivery] = store.listDeliveries({ status: "PENDING", limit: 10 });
    const body = JSON.parse(delivery!.body) as { media?: { media_id?: string } };
    expect(body.media?.media_id).toBe("mm_kf_2");
  });
});
