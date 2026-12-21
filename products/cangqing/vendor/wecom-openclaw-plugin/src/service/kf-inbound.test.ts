import { WecomCrypto } from "@wecom/aibot-node-sdk";
import { describe, expect, test, vi } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import type { KfClient } from "./kf.js";
import { KfInboundIngestor } from "./kf-inbound.js";
import { Store } from "./store.js";
import { parseXml } from "./xml.js";

const CORP_ID = "ww_kf_inbound_corp";
const KF_TOKEN = "kf_callback_token";
const KF_AES_KEY = "e".repeat(43);

function makeConfig(): ServiceConfig {
  return {
    enabled: true,
    host: "127.0.0.1",
    port: 0,
    dbPath: ":memory:",
    callbackPath: "/wecom/callback",
    tenantId: "tenant_1",
    corpId: CORP_ID,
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
    kfCallbackToken: KF_TOKEN,
    kfEncodingAESKey: KF_AES_KEY,
    kfCallbackPath: "/wecom/kf/callback",
  };
}

function signedCallback(inner: string) {
  const wc = new WecomCrypto(KF_TOKEN, KF_AES_KEY, CORP_ID);
  const timestamp = String(Math.floor(Date.now() / 1000));
  const nonce = "nonce_kf";
  const { encrypt, signature } = wc.encrypt(inner, timestamp, nonce);
  const body = `<xml><ToUserName><![CDATA[${CORP_ID}]]></ToUserName><Encrypt><![CDATA[${encrypt}]]></Encrypt></xml>`;
  const query = new URLSearchParams({ msg_signature: signature, timestamp, nonce });
  return { body, query };
}

function kfEvent(token = "sync_token", openKfId = "kf_1") {
  return `<xml>
<ToUserName><![CDATA[${CORP_ID}]]></ToUserName>
<CreateTime>${Math.floor(Date.now() / 1000)}</CreateTime>
<MsgType><![CDATA[event]]></MsgType>
<Event><![CDATA[kf_msg_or_event]]></Event>
<Token><![CDATA[${token}]]></Token>
<OpenKfId><![CDATA[${openKfId}]]></OpenKfId>
</xml>`;
}

function message(msgId: string, origin = 3) {
  return {
    msgId,
    openKfId: "kf_1",
    externalUserId: "ext_1",
    origin,
    msgType: "text",
    text: `消息 ${msgId}`,
  };
}

function setup(handler?: (input: unknown) => unknown) {
  const config = makeConfig();
  const store = new Store(openDatabase(":memory:"));
  const syncMessages = vi.fn(
    handler ??
      (async () => ({
        messages: [message("m1"), message("m2", 4)],
        nextCursor: "c1",
        hasMore: false,
      })),
  );
  const kf = { syncMessages } as unknown as KfClient;
  const ingestor = new KfInboundIngestor(config, store, kf);
  return { config, store, kf, ingestor, syncMessages };
}

describe("微信客服入站回调", () => {
  test("URL 验证返回解密后的 echostr", () => {
    const { ingestor } = setup();
    const wc = new WecomCrypto(KF_TOKEN, KF_AES_KEY, CORP_ID);
    const timestamp = String(Math.floor(Date.now() / 1000));
    const nonce = "nonce_verify";
    const { encrypt, signature } = wc.encrypt("hello-kf", timestamp, nonce);
    const query = new URLSearchParams({
      msg_signature: signature,
      timestamp,
      nonce,
      echostr: encrypt,
    });
    const result = ingestor.verifyUrl(query);
    expect(result.body).toBe("hello-kf");
  });

  test("同步后只分发客户消息，重复回调不重复入队", async () => {
    const { ingestor, store, syncMessages } = setup();
    const { body, query } = signedCallback(kfEvent());

    const first = await ingestor.handleCallback(body, query);
    expect(first.body).toBe("success");
    expect(first.ingested).toBe(1);
    expect(syncMessages).toHaveBeenCalledWith({
      cursor: undefined,
      token: "sync_token",
      limit: 1000,
    });
    const conversation = store.getConversation(`wecom:${CORP_ID}:kf:kf_1:ext_1`);
    expect(conversation?.channel).toBe("wecom_kf");

    const second = await ingestor.handleCallback(body, query);
    expect(second.ingested).toBe(0);

    const actions = store.listAudit({ limit: 50 }).map((row) => row.action);
    expect(actions).toContain("KF_MESSAGE_RECEIVED");
    expect(actions).toContain("KF_MESSAGE_DUPLICATE");
  });

  test("绑定自建应用模式：应用回调解密后的事件可直接交给 handleAppEvent", async () => {
    const { ingestor, store, syncMessages } = setup();
    const parsed = parseXml(kfEvent());
    expect(parsed).toBeTruthy();

    const result = await ingestor.handleAppEvent(parsed!, "cb_app_test");

    expect(result.body).toBe("success");
    expect(result.ingested).toBe(1);
    expect(syncMessages).toHaveBeenCalledWith({ cursor: undefined, token: "sync_token", limit: 1000 });
    const actions = store.listAudit({ limit: 50 }).map((row) => row.action);
    expect(actions).toContain("KF_SYNC");
    expect(actions).toContain("KF_MESSAGE_RECEIVED");
  });

  test("绑定自建应用模式：非 kf_msg_or_event 事件忽略但返回 success", async () => {
    const { ingestor } = setup();
    const parsed = parseXml(
      `<xml>
<ToUserName><![CDATA[${CORP_ID}]]></ToUserName>
<FromUserName><![CDATA[${CORP_ID}]]></FromUserName>
<CreateTime>${Math.floor(Date.now() / 1000)}</CreateTime>
<MsgType><![CDATA[event]]></MsgType>
<Event><![CDATA[kf_account_auth_change]]></Event>
</xml>`,
    );

    const result = await ingestor.handleAppEvent(parsed!, "cb_app_ignored");

    expect(result.body).toBe("success");
    expect(result.ingested).toBeUndefined();
  });

  test("分页同步并持久化游标", async () => {
    let page = 0;
    const { ingestor, store } = setup(async () => {
      page += 1;
      return page === 1
        ? { messages: [message("m1")], nextCursor: "c1", hasMore: true }
        : { messages: [message("m2")], nextCursor: "c2", hasMore: false };
    });
    const { body, query } = signedCallback(kfEvent());

    const result = await ingestor.handleCallback(body, query);

    expect(result.ingested).toBe(2);
    expect(store.getKfCursor("kf_1")).toBe("c2");
  });

  test("非 kf_msg_or_event 事件忽略但返回 success", async () => {
    const { ingestor } = setup();
    const inner = `<xml>
<ToUserName><![CDATA[${CORP_ID}]]></ToUserName>
<MsgType><![CDATA[event]]></MsgType>
<Event><![CDATA[other_event]]></Event>
</xml>`;
    const { body, query } = signedCallback(inner);
    const result = await ingestor.handleCallback(body, query);
    expect(result.body).toBe("success");
    expect(result.ingested).toBeUndefined();
  });

  test("验签失败返回 WECOM_SIGNATURE_INVALID", async () => {
    const { ingestor } = setup();
    const { body } = signedCallback(kfEvent());
    const query = new URLSearchParams({
      msg_signature: "bad",
      timestamp: String(Math.floor(Date.now() / 1000)),
      nonce: "n",
    });
    await expect(ingestor.handleCallback(body, query)).rejects.toMatchObject({
      code: "WECOM_SIGNATURE_INVALID",
    });
  });

  test("未配置客服客户端返回 KF_UNAVAILABLE", async () => {
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    const ingestor = new KfInboundIngestor(config, store, undefined);
    const { body, query } = signedCallback(kfEvent());
    await expect(ingestor.handleCallback(body, query)).rejects.toMatchObject({
      code: "KF_UNAVAILABLE",
    });
  });

  test("同步失败写审计且不推进游标", async () => {
    const { ingestor, store } = setup(async () => {
      throw new Error("upstream down");
    });
    const { body, query } = signedCallback(kfEvent());
    await expect(ingestor.handleCallback(body, query)).rejects.toMatchObject({
      code: "WECOM_API_ERROR",
    });
    expect(store.getKfCursor("kf_1")).toBeUndefined();
    expect(store.listAudit({ limit: 20 }).map((row) => row.action)).toContain("KF_SYNC_FAILED");
  });
});
