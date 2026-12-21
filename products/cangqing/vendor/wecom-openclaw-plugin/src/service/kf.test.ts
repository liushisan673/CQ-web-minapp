import { describe, expect, test, vi } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { ServiceError } from "./errors.js";
import type { KfClient } from "./kf.js";
import { Store } from "./store.js";
import { createTools, getKfState, handoffKf, sendKfMedia, sendKfText } from "./tools.js";
import type { WeComClient } from "./wecom-client.js";

function makeConfig(): ServiceConfig {
  return {
    enabled: true,
    host: "127.0.0.1",
    port: 0,
    dbPath: ":memory:",
    callbackPath: "/wecom/callback",
    tenantId: "tenant_1",
    corpId: "ww_kf_corp",
    agentId: 1000002,
    appSecret: "app_secret",
    callbackToken: "token",
    encodingAESKey: "d".repeat(43),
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

const auth = {
  callerId: "ai-platform",
  scopes: ["kf.manage"],
  requestId: "req_kf_1",
};

function setup() {
  const config = makeConfig();
  const store = new Store(openDatabase(":memory:"));
  const getServiceState = vi.fn(async () => ({ serviceState: 2 }));
  const sendText = vi.fn(async () => ({ msgId: "msg_1" }));
  const sendMedia = vi.fn(async () => ({ msgId: "msg_media_1" }));
  const transfer = vi.fn(async () => ({ serviceState: 3, servicerUserId: "servicer1" }));
  const syncMessages = vi.fn(async () => ({ messages: [], nextCursor: "", hasMore: false }));
  const kf = { getServiceState, sendText, sendMedia, transfer, syncMessages } as unknown as KfClient;
  return { config, store, kf, getServiceState, sendText, sendMedia, transfer };
}

describe("微信客服工具", () => {
  test("查询会话状态并写审计", async () => {
    const { config, store, kf, getServiceState } = setup();
    const result = await getKfState({ config, store, kf }, auth, {
      openKfId: "kf_1",
      externalUserId: "external_user_1",
    });
    expect(result).toEqual({
      open_kf_id: "kf_1",
      external_user_id: "external_user_1",
      service_state: 2,
    });
    expect(getServiceState).toHaveBeenCalledWith({
      openKfId: "kf_1",
      externalUserId: "external_user_1",
    });
    expect(store.listAudit({ limit: 10 }).map((row) => row.action)).toContain("KF_STATE");
  });

  test("长文本按 2048 字节分片发送", async () => {
    const { config, store, kf, sendText } = setup();
    const result = await sendKfText({ config, store, kf }, auth, {
      openKfId: "kf_1",
      externalUserId: "external_user_1",
      text: "a".repeat(3000),
    });
    expect(result).toEqual({ sent: true, chunks: 2 });
    expect(sendText).toHaveBeenCalledTimes(2);
    expect((sendText.mock.calls[0]![0] as { text: string }).text).toHaveLength(2048);
  });

  test("同幂等键回放首次发送结果", async () => {
    const { config, store, kf, sendText } = setup();
    const input = {
      openKfId: "kf_1",
      externalUserId: "external_user_1",
      text: "你好",
      idempotencyKey: "idem_kf_1",
    };
    const first = await sendKfText({ config, store, kf }, auth, input);
    const second = await sendKfText({ config, store, kf }, auth, input);

    expect(first).toEqual({ sent: true, chunks: 1 });
    expect(second).toEqual(first);
    expect(sendText).toHaveBeenCalledTimes(1);
  });

  test("同幂等键不同内容返回冲突", async () => {
    const { config, store, kf, sendText } = setup();
    await sendKfText({ config, store, kf }, auth, {
      openKfId: "kf_1",
      externalUserId: "external_user_1",
      text: "第一条",
      idempotencyKey: "idem_kf_conflict",
    });

    await expect(
      sendKfText({ config, store, kf }, auth, {
        openKfId: "kf_1",
        externalUserId: "external_user_1",
        text: "第二条",
        idempotencyKey: "idem_kf_conflict",
      }),
    ).rejects.toMatchObject({ code: "IDEMPOTENCY_CONFLICT" });
    expect(sendText).toHaveBeenCalledTimes(1);
  });

  test("发送失败缓存，同键不再重复发送", async () => {
    const { config, store, kf, sendText } = setup();
    sendText.mockRejectedValueOnce(new ServiceError("WECOM_API_ERROR", "上游失败"));
    const input = {
      openKfId: "kf_1",
      externalUserId: "external_user_1",
      text: "失败消息",
      idempotencyKey: "idem_kf_fail",
    };

    await expect(sendKfText({ config, store, kf }, auth, input)).rejects.toMatchObject({
      code: "WECOM_API_ERROR",
    });
    await expect(sendKfText({ config, store, kf }, auth, input)).rejects.toMatchObject({
      code: "WECOM_API_ERROR",
    });
    expect(sendText).toHaveBeenCalledTimes(1);
  });

  test("发送媒体：单发不分片，写审计与幂等回放", async () => {
    const { config, store, kf, sendMedia } = setup();
    const input = {
      openKfId: "kf_1",
      externalUserId: "external_user_1",
      mediaId: "mm_1",
      mediaType: "image",
      idempotencyKey: "idem_kf_media",
    };
    const first = await sendKfMedia({ config, store, kf }, auth, input);
    expect(first).toMatchObject({ sent: true, media_type: "image", media_id: "mm_1", msg_id: "msg_media_1" });
    expect(sendMedia).toHaveBeenCalledWith({ openKfId: "kf_1", externalUserId: "external_user_1", mediaType: "image", mediaId: "mm_1" });
    expect(store.listAudit({ limit: 10 }).map((row) => row.action)).toContain("KF_SEND_MEDIA");

    const replay = await sendKfMedia({ config, store, kf }, auth, input);
    expect(replay).toEqual(first);
    expect(sendMedia).toHaveBeenCalledTimes(1);
  });

  test("发送媒体：缺 media_id 或非法类型在本地拒绝", async () => {
    const { config, store, kf, sendMedia } = setup();
    await expect(
      sendKfMedia({ config, store, kf }, auth, {
        openKfId: "kf_1",
        externalUserId: "external_user_1",
        mediaType: "image",
      }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
    await expect(
      sendKfMedia({ config, store, kf }, auth, {
        openKfId: "kf_1",
        externalUserId: "external_user_1",
        mediaId: "mm_1",
        mediaType: "sticker",
      }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
    expect(sendMedia).not.toHaveBeenCalled();
  });

  test("发送媒体：缺少 kf.manage scope 被拒绝", async () => {
    const { config, store, kf, sendMedia } = setup();
    await expect(
      sendKfMedia({ config, store, kf }, { ...auth, scopes: [] }, {
        openKfId: "kf_1",
        externalUserId: "external_user_1",
        mediaId: "mm_1",
        mediaType: "image",
      }),
    ).rejects.toMatchObject({ code: "FORBIDDEN_SCOPE" });
    expect(sendMedia).not.toHaveBeenCalled();
  });

  test("转人工指定接待人进入 state=3，否则进入待接入 state=2", async () => {
    const { config, store, kf, transfer } = setup();
    const withServicer = await handoffKf({ config, store, kf }, auth, {
      openKfId: "kf_1",
      externalUserId: "external_user_1",
      servicerUserId: "servicer1",
    });
    expect(withServicer.service_state).toBe(3);
    expect(transfer.mock.calls[0]![0]).toMatchObject({
      serviceState: 3,
      servicerUserId: "servicer1",
    });

    await handoffKf({ config, store, kf }, auth, {
      openKfId: "kf_1",
      externalUserId: "external_user_1",
    });
    expect(transfer.mock.calls[1]![0]).toMatchObject({ serviceState: 2 });
  });

  test("未注入客服客户端返回 KF_UNAVAILABLE", async () => {
    const { config, store } = setup();
    await expect(
      getKfState({ config, store }, auth, { openKfId: "kf_1", externalUserId: "ext_1" }),
    ).rejects.toMatchObject({ code: "KF_UNAVAILABLE" });
  });

  test("缺少 kf.manage 时拒绝并写 DENY 审计", async () => {
    const { config, store, kf } = setup();
    await expect(
      sendKfText(
        { config, store, kf },
        { ...auth, scopes: [] },
        { openKfId: "kf_1", externalUserId: "ext_1", text: "hi" },
      ),
    ).rejects.toMatchObject({ code: "FORBIDDEN_SCOPE" });
    const audits = store.listAudit({ limit: 20 });
    expect(audits.some((row) => row.decision === "DENY" && row.action === "KF_SEND")).toBe(true);
  });

  test("MCP 工具列表包含客服工具", () => {
    const { config, store } = setup();
    const tools = createTools({ config, store, client: {} as WeComClient });
    expect(tools.map((tool) => tool.name)).toEqual(
      expect.arrayContaining(["chat-kf-session", "chat-kf-account", "chat-kf-servicer"]),
    );
  });
});
