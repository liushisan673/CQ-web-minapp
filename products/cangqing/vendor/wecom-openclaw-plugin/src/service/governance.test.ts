import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, test } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { InboundIngestor } from "./inbound.js";
import { createRestServer } from "./rest.js";
import type { SmartSheetClient } from "./smartsheet.js";
import { Store } from "./store.js";
import {
  createBatchUpsertAction,
  createTools,
  querySmartSheet,
  sendConversationMessage,
} from "./tools.js";
import { signToken } from "./token.js";
import type { WeComClient } from "./wecom-client.js";

const caller = {
  id: "ai-platform",
  secret: "0123456789abcdef0123456789abcdef",
  scopes: [
    "message.send",
    "admin.manage",
    "audit.read",
    "smartsheet.read",
    "smartsheet.write",
    "media.read",
    "media.write",
  ],
};

const closers: (() => Promise<void>)[] = [];
const tempDirs: string[] = [];

afterEach(async () => {
  await Promise.all(closers.splice(0).map((close) => close()));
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
    corpId: "ww_test",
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
    callers: [caller],
    mcpStdioCaller: "local",
    ...overrides,
  };
}

const smartSheet: SmartSheetClient = {
  queryRecords: async () => ({
    records: [
      { record_id: "r1", values: { 姓名: "张三", 手机号: "13800000000", 部门: "研发" } },
    ],
    nextCursor: null,
  }),
  getRecord: async () => null,
  upsertRecord: async () => ({ recordId: "r1", created: true }),
};

async function setup(overrides: Partial<ServiceConfig> = {}) {
  const cfg = config(overrides);
  const store = new Store(openDatabase(":memory:"));
  const calls: unknown[] = [];
  const client = {
    sendMessage: async (params: unknown) => {
      calls.push({ type: "text", params });
      return { chunks: 1 };
    },
    sendMedia: async (params: unknown) => {
      calls.push({ type: "media", params });
      return { chunks: 0 };
    },
    uploadMedia: async (params: unknown) => {
      calls.push({ type: "upload", params });
      return { mediaId: "media_1", type: "image" };
    },
    sendTemplateCard: async (params: unknown) => {
      calls.push({ type: "card", params });
    },
    downloadMedia: async () => ({
      buffer: Buffer.from("media"),
      contentType: "application/octet-stream",
    }),
  } as unknown as WeComClient;
  const tools = createTools({ config: cfg, store, client, smartSheet });
  const ingestor = new InboundIngestor(cfg, store);
  const server = createRestServer({ config: cfg, store, ingestor, tools, client, smartSheet });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  closers.push(
    () =>
      new Promise<void>((resolve) => {
        server.close(() => resolve());
      }),
  );
  const address = server.address();
  const port = typeof address === "object" && address ? address.port : 0;
  const token = signToken(caller, { ttlSeconds: 300 });
  return {
    config: cfg,
    store,
    calls,
    base: `http://127.0.0.1:${port}`,
    token,
    auth: { authorization: `Bearer ${token}`, "content-type": "application/json" },
    tools,
    client,
  };
}

describe("new service capabilities", () => {
  test("订阅地址拒绝云元数据/内网地址", async () => {
    const { base, auth } = await setup({ allowInsecureSubscriptions: false });
    const res = await fetch(`${base}/v1/subscriptions`, {
      method: "POST",
      headers: auth,
      body: JSON.stringify({ url: "http://169.254.169.254/latest", secret: "0123456789abcdef" }),
    });
    expect(res.status).toBe(400);
    const body = (await res.json()) as { code: string };
    expect(body.code).toBe("INVALID_REQUEST");
  });

  test("审计支持 caller/action/decision 过滤", async () => {
    const { base, store, auth } = await setup();
    store.recordAudit({
      requestId: "r1",
      caller: "a",
      action: "X",
      decision: "ALLOW",
      result: "SUCCESS",
    });
    store.recordAudit({
      requestId: "r2",
      caller: "b",
      action: "Y",
      decision: "DENY",
      result: "REJECTED",
    });
    const res = await fetch(`${base}/v1/audit?caller=a&action=X`, { headers: auth });
    expect(res.status).toBe(200);
    const body = (await res.json()) as { items: { caller: string; action: string }[] };
    expect(body.items).toHaveLength(1);
    expect(body.items[0]).toMatchObject({ caller: "a", action: "X" });
  });

  test("媒体上传返回 media_id，媒体下载返回二进制", async () => {
    const { base, store, auth } = await setup();
    const upload = await fetch(`${base}/v1/media/upload`, {
      method: "POST",
      headers: auth,
      body: JSON.stringify({
        media_type: "image",
        file_name: "a.png",
        content_base64: Buffer.from("hello").toString("base64"),
      }),
    });
    expect(upload.status).toBe(200);
    expect(await upload.json()).toMatchObject({ media_id: "media_1", media_type: "image" });

    const dir = mkdtempSync(join(tmpdir(), "wecom-rest-media-"));
    tempDirs.push(dir);
    const filePath = join(dir, "med_test");
    writeFileSync(filePath, "hello");
    store.createMedia({
      id: "med_test",
      mediaId: "MEDIA_1",
      mediaType: "image",
      fileName: "a.png",
      contentType: "image/png",
      sizeBytes: 5,
      filePath,
    });
    const download = await fetch(`${base}/v1/media/med_test`, { headers: auth });
    expect(download.status).toBe(200);
    expect(download.headers.get("content-type")).toContain("image/png");
    expect(await download.text()).toBe("hello");
  });

  test("发送媒体与会话卡片走对应客户端方法", async () => {
    const { store, calls, tools, auth, config } = await setup();
    store.ensureConversation({
      conversationKey: "wecom:ww_test:user:zhangsan",
      corpId: "ww_test",
      externalUserId: "zhangsan",
      externalChatId: null,
    });
    const sendMediaTool = tools.find((tool) => tool.name === "app-message");
    const sendCardTool = tools.find((tool) => tool.name === "app-message");
    expect(sendMediaTool).toBeTruthy();
    expect(sendCardTool).toBeTruthy();

    const mediaResult = await sendMediaTool!.handler(
      {
        action: "send_media",
        payload: {
          conversation_key: "wecom:ww_test:user:zhangsan",
          media_id: "media_1",
          media_type: "image",
        },
      },
      { auth: { callerId: caller.id, scopes: caller.scopes, requestId: "r_media" } },
    );
    expect(mediaResult).toMatchObject({ sent: true, media_id: "media_1" });

    const cardResult = await sendCardTool!.handler(
      {
        action: "send_card",
        payload: {
          conversation_key: "wecom:ww_test:user:zhangsan",
          template_card: { card_type: "text_notice", main_title: { title: "通知" } },
        },
      },
      { auth: { callerId: caller.id, scopes: caller.scopes, requestId: "r_card" } },
    );
    expect(cardResult).toMatchObject({ sent: true });
    expect(calls.some((item) => (item as { type: string }).type === "media")).toBe(true);
    expect(calls.some((item) => (item as { type: string }).type === "card")).toBe(true);
    expect(config.enabled).toBe(true);
  });

  test("待确认操作 TTL 可按配置生效", async () => {
    const cfg = config({ pendingActionTtlSeconds: 60 });
    const store = new Store(openDatabase(":memory:"));
    const client = {} as unknown as WeComClient;
    const before = Date.now();
    let expiresAt = 0;
    try {
      await createBatchUpsertAction(
        { config: cfg, store, smartSheet, client },
        { callerId: caller.id, scopes: caller.scopes, requestId: "r_ttl" },
        {
          docId: "doc_1234567890",
          sheetTitle: "智能表1",
          items: [{ values: { 姓名: "张三" } }],
          idempotencyKey: "idem_ttl",
        },
      );
    } catch (err) {
      const details = (err as { details?: { expires_at?: string } }).details;
      expiresAt = details?.expires_at ? Date.parse(details.expires_at) : 0;
    }
    expect(expiresAt).toBeGreaterThan(0);
    expect(expiresAt - before).toBeLessThanOrEqual(60_000 + 1000);
    expect(expiresAt - before).toBeGreaterThan(50_000);
  });

  test("智能表格字段黑名单在返回前裁剪", async () => {
    const cfg = config({ smartsheetFieldBlacklist: ["手机号"] });
    const store = new Store(openDatabase(":memory:"));
    const result = await querySmartSheet(
      { config: cfg, store, smartSheet },
      { callerId: caller.id, scopes: caller.scopes, requestId: "r_blacklist" },
      { docId: "doc_1234567890", sheetTitle: "智能表1" },
    );
    expect(result.records[0]!.values).toEqual({ 姓名: "张三", 部门: "研发" });
  });

  test("文本与媒体只能二选一", async () => {
    const { store, client, config } = await setup();
    store.ensureConversation({
      conversationKey: "wecom:ww_test:user:zhangsan",
      corpId: "ww_test",
      externalUserId: "zhangsan",
      externalChatId: null,
    });
    await expect(
      sendConversationMessage(
        { config, store, client },
        { callerId: caller.id, scopes: caller.scopes, requestId: "r_conflict" },
        {
          conversationKey: "wecom:ww_test:user:zhangsan",
          text: "配文",
          mediaId: "media_1",
          mediaType: "image",
        },
      ),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
  });
});
