import { mkdtempSync, existsSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { WecomCrypto } from "@wecom/aibot-node-sdk";
import { afterEach, describe, expect, test, vi } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { InboundIngestor } from "./inbound.js";
import { Store } from "./store.js";
import { DispatchWorker } from "./worker.js";
import type { WeComClient } from "./wecom-client.js";
import {
  extractFileName,
  extractFormat,
  extractMediaId,
  extractMixed,
  extractPicUrl,
  extractQuote,
  parseXml,
} from "./xml.js";

const CORP_ID = "ww_media_corp";
const TOKEN = "media_callback_token";
const AES_KEY = "a".repeat(43);
const tempDirs: string[] = [];

afterEach(() => {
  vi.unstubAllGlobals();
  for (const dir of tempDirs.splice(0)) {
    rmSync(dir, { recursive: true, force: true });
  }
});

function config(overrides: Partial<ServiceConfig> = {}): ServiceConfig {
  return {
    enabled: true,
    host: "127.0.0.1",
    port: 0,
    dbPath: ":memory:",
    callbackPath: "/wecom/callback",
    tenantId: "tenant_1",
    corpId: CORP_ID,
    agentId: 1000002,
    appSecret: "secret",
    callbackToken: TOKEN,
    encodingAESKey: AES_KEY,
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

function encryptedImageCallback(msgId: string, from = "zhangsan") {
  const wc = new WecomCrypto(TOKEN, AES_KEY, CORP_ID);
  const timestamp = String(Math.floor(Date.now() / 1000));
  const nonce = "nonce_media";
  const inner = `<xml>
<ToUserName><![CDATA[${CORP_ID}]]></ToUserName>
<FromUserName><![CDATA[${from}]]></FromUserName>
<CreateTime>${timestamp}</CreateTime>
<MsgType><![CDATA[image]]></MsgType>
<MediaId><![CDATA[MEDIA_1]]></MediaId>
<PicUrl><![CDATA[https://example.com/a.png]]></PicUrl>
<FileName><![CDATA[a.png]]></FileName>
<Format><![CDATA[png]]></Format>
<MsgId>${msgId}</MsgId>
<AgentID>1000002</AgentID>
</xml>`;
  const { encrypt, signature } = wc.encrypt(inner, timestamp, nonce);
  const body = `<xml><ToUserName><![CDATA[${CORP_ID}]]></ToUserName><Encrypt><![CDATA[${encrypt}]]></Encrypt></xml>`;
  return { body, query: new URLSearchParams({ msg_signature: signature, timestamp, nonce }) };
}

describe("media parsing", () => {
  test("解析媒体字段", () => {
    const parsed = parseXml(`<xml>
<MsgType>image</MsgType>
<MediaId>MEDIA_1</MediaId>
<PicUrl>https://example.com/a.png</PicUrl>
<FileName>a.png</FileName>
<Format>png</Format>
</xml>`);
    expect(extractMediaId(parsed)).toBe("MEDIA_1");
    expect(extractPicUrl(parsed)).toBe("https://example.com/a.png");
    expect(extractFileName(parsed)).toBe("a.png");
    expect(extractFormat(parsed)).toBe("png");
  });

  test("解析引用消息与图文混排", () => {
    const parsed = parseXml(`<xml>
<MsgType>text</MsgType>
<Content>当前问题</Content>
<Quote>
  <MsgType>text</MsgType>
  <Content>被引用的消息</Content>
</Quote>
<Mixed>
  <MsgItem><MsgType>text</MsgType><Content>第一段</Content></MsgItem>
  <MsgItem><MsgType>image</MsgType><MediaId>M2</MediaId></MsgItem>
</Mixed>
</xml>`);
    expect(extractQuote(parsed)).toEqual({
      msg_type: "text",
      text: "被引用的消息",
    });
    expect(extractMixed(parsed)).toEqual([
      { msg_type: "text", text: "第一段" },
      { msg_type: "image", text: "[图片] ", media_id: "M2" },
    ]);
  });
});

describe("inbound media", () => {
  test("回调把媒体信息写入入站 payload", () => {
    const cfg = config();
    const store = new Store(openDatabase(":memory:"));
    store.createBinding("zhangsan", "user_1");
    const ingestor = new InboundIngestor(cfg, store);
    const { body, query } = encryptedImageCallback("MSG_MEDIA_1");
    ingestor.handleCallback(body, query);

    const jobs = store.claimInboundJobs(10, 60_000);
    expect(jobs).toHaveLength(1);
    const payload = JSON.parse(jobs[0]!.payload) as { media?: Record<string, unknown> };
    expect(payload.media).toMatchObject({
      media_id: "MEDIA_1",
      media_type: "image",
      file_name: "a.png",
      format: "png",
      pic_url: "https://example.com/a.png",
    });
  });

  test("worker 下载媒体并落盘，事件里带可访问 URL", async () => {
    const dir = mkdtempSync(join(tmpdir(), "wecom-media-"));
    tempDirs.push(dir);
    const cfg = config({ mediaDir: dir });
    const store = new Store(openDatabase(":memory:"));
    store.createBinding("zhangsan", "user_1");
    store.ensureConversation({
      conversationKey: `wecom:${CORP_ID}:user:zhangsan`,
      corpId: CORP_ID,
      externalUserId: "zhangsan",
      externalChatId: null,
    });
    const { inserted, id } = store.insertInboundJob({
      dedupeKey: "dedupe_media_1",
      corpId: CORP_ID,
      externalUserId: "zhangsan",
      conversationKey: `wecom:${CORP_ID}:user:zhangsan`,
      msgType: "image",
      payload: JSON.stringify({
        event_id: "in_media",
        event_type: "wecom.message.received",
        conversation_key: `wecom:${CORP_ID}:user:zhangsan`,
        external_message_id: "MSG_MEDIA_1",
        msg_type: "image",
        text: "[图片] https://example.com/a.png",
        media: { media_id: "MEDIA_1", media_type: "image", file_name: "a.png" },
      }),
      maxAttempts: 5,
    });
    expect(inserted).toBe(true);

    store.createSubscription("https://example.com/hook", "0123456789abcdef", [
      "wecom.message.received",
    ]);
    vi.stubGlobal("fetch", async () => new Response("ok", { status: 200 }));

    const client = {
      downloadMedia: async () => ({
        buffer: Buffer.from("png-bytes"),
        contentType: "image/png",
        filename: "a.png",
      }),
      sendMessage: async () => ({ chunks: 0 }),
    } as unknown as WeComClient;

    const worker = new DispatchWorker(cfg, store, client);
    await worker.tick();

    const job = store.getInboundJob(id);
    const payload = JSON.parse(job!.payload) as {
      media?: { id?: string; url?: string; size_bytes?: number; content_type?: string };
    };
    expect(payload.media?.url).toMatch(/^\/v1\/media\/med_/);
    expect(payload.media?.size_bytes).toBe(9);
    expect(payload.media?.content_type).toBe("image/png");
    const media = store.getMedia(payload.media!.id!);
    expect(media).toBeTruthy();
    expect(existsSync(media!.file_path)).toBe(true);
    expect(readFileSync(media!.file_path).toString()).toBe("png-bytes");
    const deliveries = store.listDeliveries({ status: "DONE", limit: 10 });
    expect(deliveries).toHaveLength(1);
    expect(deliveries[0]!.body).toContain("/v1/media/med_");
  });
});
