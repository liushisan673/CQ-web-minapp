import crypto from "node:crypto";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, test, vi } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { Store } from "./store.js";
import { DispatchWorker } from "./worker.js";
import { aggregateBody, decryptBotMedia, downloadAndDecryptBotMedia } from "./bot-media.js";

vi.mock("./bot-media.js", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./bot-media.js")>();
  return { ...actual, downloadAndDecryptBotMedia: vi.fn(actual.downloadAndDecryptBotMedia) };
});

const BOT_AES_KEY = "b".repeat(43);
const tempDirs: string[] = [];

afterEach(() => {
  vi.clearAllMocks();
  for (const dir of tempDirs.splice(0)) {
    rmSync(dir, { recursive: true, force: true });
  }
});

function aesKeyOf(encodingAESKey: string): Buffer {
  return Buffer.from(`${encodingAESKey}=`, "base64");
}

/** 按企微媒体加密约定构造密文：AES-256-CBC，IV=密钥前 16 字节，PKCS#7 按 32 字节块填充 */
function encryptMedia(plain: Buffer, encodingAESKey = BOT_AES_KEY): Buffer {
  const key = aesKeyOf(encodingAESKey);
  const iv = key.subarray(0, 16);
  const padLen = 32 - (plain.length % 32);
  const padded = Buffer.concat([plain, Buffer.alloc(padLen, padLen)]);
  const cipher = crypto.createCipheriv("aes-256-cbc", key, iv);
  cipher.setAutoPadding(false);
  return Buffer.concat([cipher.update(padded), cipher.final()]);
}

function pngBytes(): Buffer {
  // file-type 检测 PNG 需要 8 字节签名 + IHDR 块头
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    Buffer.from([0x00, 0x00, 0x00, 0x0d]),
    Buffer.from("IHDR"),
    Buffer.alloc(17),
  ]);
}

async function* asyncChunks(chunks: Buffer[]): AsyncGenerator<Uint8Array> {
  for (const chunk of chunks) {
    yield chunk;
  }
}

describe("decryptBotMedia", () => {
  test("解密并从内容检测 MIME", async () => {
    const plain = pngBytes();
    const encrypted = encryptMedia(plain);
    const result = await decryptBotMedia(encrypted, BOT_AES_KEY);
    expect(result.buffer.toString()).toBe(plain.toString());
    expect(result.contentType).toBe("image/png");
  });

  test("密钥错误时抛解密失败", async () => {
    const encrypted = encryptMedia(pngBytes());
    await expect(decryptBotMedia(encrypted, "c".repeat(43))).rejects.toThrow(
      /bot media decrypt failed/,
    );
  });

  test("空内容抛错", async () => {
    await expect(decryptBotMedia(Buffer.alloc(0), BOT_AES_KEY)).rejects.toThrow(
      "bot media is empty",
    );
  });
});

describe("downloadAndDecryptBotMedia", () => {
  const fetcher = vi.fn<import("./bot-media.js").BotMediaFetcher>();

  test("下载解密并提取 Content-Disposition 文件名", async () => {
    fetcher.mockResolvedValueOnce({
      status: 200,
      buffer: encryptMedia(pngBytes()),
      contentType: "application/octet-stream",
      contentDisposition: `attachment; filename*=UTF-8''%E6%8A%A5%E8%A1%A8.png`,
      url: "https://wecom.example/final/enc",
    });
    const result = await downloadAndDecryptBotMedia("https://wecom.example/enc", BOT_AES_KEY, {
      fetcher,
    });
    expect(result.buffer.toString()).toBe(pngBytes().toString());
    expect(result.contentType).toBe("image/png");
    expect(result.fileName).toBe("报表.png");
    expect(result.sourceUrl).toBe("https://wecom.example/final/enc");
  });

  test("内容检测失败时退回响应头 MIME", async () => {
    fetcher.mockResolvedValueOnce({
      status: 200,
      buffer: encryptMedia(Buffer.from("plain-text-file")),
      contentType: "text/plain; charset=utf-8",
      url: "https://wecom.example/enc",
    });
    const result = await downloadAndDecryptBotMedia("https://wecom.example/enc", BOT_AES_KEY, {
      fetcher,
    });
    expect(result.contentType).toBe("text/plain");
  });

  test("非 2xx 抛错", async () => {
    fetcher.mockResolvedValueOnce({
      status: 404,
      buffer: Buffer.alloc(0),
      url: "https://wecom.example/enc",
    });
    await expect(
      downloadAndDecryptBotMedia("https://wecom.example/enc", BOT_AES_KEY, { fetcher }),
    ).rejects.toThrow("bot media download failed: HTTP 404");
  });
});

describe("aggregateBody", () => {
  test("聚合分块", async () => {
    const buffer = await aggregateBody(
      asyncChunks([Buffer.from("ab"), Buffer.from("cd")]),
      10,
    );
    expect(buffer.toString()).toBe("abcd");
  });

  test("超限立即失败", async () => {
    await expect(aggregateBody(asyncChunks([Buffer.alloc(6), Buffer.alloc(6)]), 10)).rejects.toThrow(
      /exceeds 10 bytes/,
    );
  });
});

function workerConfig(overrides: Partial<ServiceConfig> = {}): ServiceConfig {
  return {
    enabled: true,
    host: "127.0.0.1",
    port: 0,
    dbPath: ":memory:",
    callbackPath: "/wecom/callback",
    tenantId: "tenant_1",
    corpId: "ww_bot_media_corp",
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
    mediaDir: "./data/media",
    mediaMaxBytes: 20 * 1024 * 1024,
    ...overrides,
  };
}

function insertBotMediaJob(store: Store, media: Record<string, unknown>): string {
  const { inserted, id } = store.insertInboundJob({
    dedupeKey: `bot_media_${crypto.randomUUID()}`,
    corpId: "ww_bot_media_corp",
    externalUserId: "zhangsan",
    conversationKey: "wecom:ww_bot_media_corp:user:zhangsan",
    msgType: "image",
    payload: JSON.stringify({
      event_id: "in_bot_media",
      event_type: "wecom.bot.message.received",
      channel: "wecom_bot",
      conversation_key: "wecom:ww_bot_media_corp:user:zhangsan",
      external_message_id: "BOT_MSG_1",
      msg_type: "image",
      text: "",
      media,
    }),
    maxAttempts: 5,
  });
  expect(inserted).toBe(true);
  return id;
}

describe("worker bot 媒体落盘", () => {
  const mockedDownload = vi.mocked(downloadAndDecryptBotMedia);

  test("下载解密后落盘并写 media 表", async () => {
    const dir = mkdtempSync(join(tmpdir(), "wecom-bot-media-"));
    tempDirs.push(dir);
    const cfg = workerConfig({ mediaDir: dir, botEncodingAESKey: BOT_AES_KEY });
    const store = new Store(openDatabase(":memory:"));
    const jobId = insertBotMediaJob(store, { media_type: "image", url: "https://wecom.example/enc" });
    mockedDownload.mockResolvedValueOnce({
      buffer: Buffer.from("png-bytes"),
      contentType: "image/png",
      fileName: "报表.png",
      sourceUrl: "https://wecom.example/enc",
    });

    const worker = new DispatchWorker(cfg, store);
    await worker.tick();

    expect(mockedDownload).toHaveBeenCalledTimes(1);
    expect(mockedDownload).toHaveBeenCalledWith(
      "https://wecom.example/enc",
      BOT_AES_KEY,
      { maxBytes: 20 * 1024 * 1024 },
    );
    const job = store.getInboundJob(jobId);
    const payload = JSON.parse(job!.payload) as {
      media?: { id?: string; url?: string; size_bytes?: number; content_type?: string; file_name?: string; source_url?: string; local_path?: string; aeskey?: string };
    };
    expect(payload.media?.id).toMatch(/^med_/);
    expect(payload.media?.url).toBe(`/v1/media/${payload.media!.id}`);
    expect(payload.media?.size_bytes).toBe(9);
    expect(payload.media?.content_type).toBe("image/png");
    expect(payload.media?.file_name).toBe("报表.png");
    // 内部细节不下发给订阅方
    expect(payload.media?.source_url).toBeUndefined();
    expect(payload.media?.local_path).toBeUndefined();
    expect(payload.media?.aeskey).toBeUndefined();
    const media = store.getMedia(payload.media!.id!);
    expect(media).toBeTruthy();
    expect(media!.media_id).toBe("bot");
    expect(existsSync(media!.file_path)).toBe(true);
  });

  test("未配置 Bot AESKey 时标注错误", async () => {
    const cfg = workerConfig();
    delete (cfg as Partial<ServiceConfig>).botEncodingAESKey;
    const store = new Store(openDatabase(":memory:"));
    const jobId = insertBotMediaJob(store, { media_type: "image", url: "https://wecom.example/enc" });

    const worker = new DispatchWorker(cfg, store);
    await worker.tick();

    const job = store.getInboundJob(jobId);
    const payload = JSON.parse(job!.payload) as { media?: { error?: string } };
    expect(payload.media?.error).toBe("bot_media_key_missing");
    expect(mockedDownload).not.toHaveBeenCalled();
  });

  test("已落盘的媒体（media.id 存在）不重复下载", async () => {
    const cfg = workerConfig({ botEncodingAESKey: BOT_AES_KEY });
    const store = new Store(openDatabase(":memory:"));
    const jobId = insertBotMediaJob(store, {
      media_type: "image",
      url: "/v1/media/med_existing",
      id: "med_existing",
    });

    const worker = new DispatchWorker(cfg, store);
    await worker.tick();

    const job = store.getInboundJob(jobId);
    const payload = JSON.parse(job!.payload) as { media?: { id?: string } };
    expect(payload.media?.id).toBe("med_existing");
    expect(mockedDownload).not.toHaveBeenCalled();
  });
});
