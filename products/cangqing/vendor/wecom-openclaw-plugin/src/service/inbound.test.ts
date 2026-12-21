import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { WecomCrypto } from "@wecom/aibot-node-sdk";
import { describe, expect, test, vi } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { InboundIngestor, type InboundOptions } from "./inbound.js";
import { Store } from "./store.js";

const CORP_ID = "ww_test_corp";
const TOKEN = "callback_token";
const AES_KEY = "a".repeat(43);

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
  };
}

function encryptedCallback(msgId: string, from = "zhangsan") {
  const wc = new WecomCrypto(TOKEN, AES_KEY, CORP_ID);
  const timestamp = String(Math.floor(Date.now() / 1000));
  const nonce = "nonce_1";
  const inner = `<xml>
<ToUserName><![CDATA[${CORP_ID}]]></ToUserName>
<FromUserName><![CDATA[${from}]]></FromUserName>
<CreateTime>${timestamp}</CreateTime>
<MsgType><![CDATA[text]]></MsgType>
<Content><![CDATA[帮我查一下本周记录]]></Content>
<MsgId>${msgId}</MsgId>
<AgentID>1000002</AgentID>
</xml>`;
  const { encrypt, signature } = wc.encrypt(inner, timestamp, nonce);
  const body = `<xml>
<ToUserName><![CDATA[${CORP_ID}]]></ToUserName>
<Encrypt><![CDATA[${encrypt}]]></Encrypt>
<AgentID><![CDATA[1000002]]></AgentID>
</xml>`;
  const query = new URLSearchParams({ msg_signature: signature, timestamp, nonce });
  return { body, query };
}

function setup(options: InboundOptions = {}) {
  const config = makeConfig();
  const store = new Store(openDatabase(":memory:"));
  const ingestor = new InboundIngestor(config, store, options);
  return { config, store, ingestor };
}

describe("inbound callback", () => {
  test("URL 校验返回明文 echostr", () => {
    const { ingestor } = setup();
    const wc = new WecomCrypto(TOKEN, AES_KEY, CORP_ID);
    const timestamp = String(Math.floor(Date.now() / 1000));
    const nonce = "nonce_echo";
    const { encrypt, signature } = wc.encrypt("echo-123", timestamp, nonce);
    const query = new URLSearchParams({
      msg_signature: signature,
      timestamp,
      nonce,
      echostr: encrypt,
    });
    const result = ingestor.verifyUrl(query);
    expect(result.status).toBe(200);
    expect(result.body).toBe("echo-123");
  });

  test("未绑定用户被拒绝且只落一条任务", () => {
    const { store, ingestor } = setup();
    const first = encryptedCallback("MSG_1");
    const result = ingestor.handleCallback(first.body, first.query);
    expect(result.body).toBe("success");
    expect(store.stats().inbound).toEqual({ REJECTED: 1 });
  });

  test("未绑定用户触发一次回执，重复消息不重复触发", () => {
    const received: unknown[] = [];
    const { ingestor } = setup({
      onUnbound: (input) => {
        received.push(input);
      },
    });
    const { body, query } = encryptedCallback("MSG_UNBOUND");
    expect(ingestor.handleCallback(body, query).body).toBe("success");
    expect(ingestor.handleCallback(body, query).body).toBe("success");

    expect(received).toHaveLength(1);
    expect(received[0]).toMatchObject({ channel: "app", externalUserId: "zhangsan" });
  });

  test("auto 模式首次消息自动绑定并放行，重复消息不重复建绑定", () => {
    const config = { ...makeConfig(), bindingMode: "auto" as const };
    const store = new Store(openDatabase(":memory:"));
    const ingestor = new InboundIngestor(config, store);

    const first = encryptedCallback("MSG_AUTO_1", "newbie");
    expect(ingestor.handleCallback(first.body, first.query).body).toBe("success");
    expect(store.stats().inbound).toEqual({ PENDING: 1 });
    expect(store.getBinding("newbie")?.subject_id).toBe("newbie");

    const second = encryptedCallback("MSG_AUTO_2", "newbie");
    expect(ingestor.handleCallback(second.body, second.query).body).toBe("success");
    expect(store.listBindings()).toHaveLength(1);
    expect(store.listAudit({ action: "CHANNEL_BINDING_AUTO_CREATED", limit: 10 })).toHaveLength(1);
  });

  test("已绑定用户产生会话与待分发任务", () => {
    const { store, ingestor } = setup();
    store.createBinding("zhangsan", "user_1");
    const { body, query } = encryptedCallback("MSG_2");
    ingestor.handleCallback(body, query);

    expect(store.stats().inbound).toEqual({ PENDING: 1 });
    const conversation = store.getConversation(`wecom:${CORP_ID}:user:zhangsan`);
    expect(conversation?.external_user_id).toBe("zhangsan");
    expect(conversation?.channel).toBe("app");
  });

  test("重复 MsgId 不会重复入队", () => {
    const { store, ingestor } = setup();
    store.createBinding("zhangsan", "user_1");
    const { body, query } = encryptedCallback("MSG_3");
    ingestor.handleCallback(body, query);
    ingestor.handleCallback(body, query);
    ingestor.handleCallback(body, query);
    expect(store.stats().inbound).toEqual({ PENDING: 1 });
  });

  test("签名错误被拒绝", () => {
    const { ingestor } = setup();
    const { body, query } = encryptedCallback("MSG_4");
    query.set("msg_signature", "0".repeat(40));
    expect(() => ingestor.handleCallback(body, query)).toThrow(/验签/);
  });

  test("服务重启后重复消息仍被识别", () => {
    const dir = mkdtempSync(join(tmpdir(), "wecom-dedupe-"));
    const dbPath = join(dir, "service.db");
    try {
      const config = makeConfig();
      const store1 = new Store(openDatabase(dbPath));
      store1.createBinding("zhangsan", "user_1");
      const ingestor1 = new InboundIngestor(config, store1);
      const { body, query } = encryptedCallback("MSG_RESTART");
      ingestor1.handleCallback(body, query);
      expect(store1.stats().inbound).toEqual({ PENDING: 1 });
      store1.close();

      const store2 = new Store(openDatabase(dbPath));
      const ingestor2 = new InboundIngestor(config, store2);
      ingestor2.handleCallback(body, query);
      expect(store2.stats().inbound).toEqual({ PENDING: 1 });
      store2.close();
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  test("kf_msg_or_event 事件委托给客服入站处理器并立即应答", () => {
    const wc = new WecomCrypto(TOKEN, AES_KEY, CORP_ID);
    const timestamp = String(Math.floor(Date.now() / 1000));
    const nonce = "nonce_kfev";
    const inner = `<xml>
<ToUserName><![CDATA[${CORP_ID}]]></ToUserName>
<FromUserName><![CDATA[${CORP_ID}]]></FromUserName>
<CreateTime>${timestamp}</CreateTime>
<MsgType><![CDATA[event]]></MsgType>
<Event><![CDATA[kf_msg_or_event]]></Event>
<Token><![CDATA[tk_1]]></Token>
<OpenKfId><![CDATA[kf_1]]></OpenKfId>
</xml>`;
    const { encrypt, signature } = wc.encrypt(inner, timestamp, nonce);
    const body = `<xml>
<ToUserName><![CDATA[${CORP_ID}]]></ToUserName>
<Encrypt><![CDATA[${encrypt}]]></Encrypt>
<AgentID>1000002</AgentID>
</xml>`;
    const query = new URLSearchParams({ msg_signature: signature, timestamp, nonce });

    const onKfEvent = vi.fn(async () => ({ status: 200, body: "success" }));
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    const ingestor = new InboundIngestor(config, store, { onKfEvent });

    const result = ingestor.handleCallback(body, query);
    expect(result.status).toBe(200);
    expect(result.body).toBe("success");
    expect(onKfEvent).toHaveBeenCalledTimes(1);
    const [parsed, requestId] = onKfEvent.mock.calls[0]!;
    expect((parsed as Record<string, unknown>).OpenKfId).toBe("kf_1");
    expect((parsed as Record<string, unknown>).Token).toBe("tk_1");
    expect(String(requestId)).toMatch(/^cb_/);
  });

  test("未配置 onKfEvent 时 kf 事件按忽略处理", () => {
    const wc = new WecomCrypto(TOKEN, AES_KEY, CORP_ID);
    const timestamp = String(Math.floor(Date.now() / 1000));
    const nonce = "nonce_kfev2";
    const inner = `<xml>
<ToUserName><![CDATA[${CORP_ID}]]></ToUserName>
<FromUserName><![CDATA[${CORP_ID}]]></FromUserName>
<CreateTime>${timestamp}</CreateTime>
<MsgType><![CDATA[event]]></MsgType>
<Event><![CDATA[kf_msg_or_event]]></Event>
<Token><![CDATA[tk_2]]></Token>
<OpenKfId><![CDATA[kf_1]]></OpenKfId>
</xml>`;
    const { encrypt, signature } = wc.encrypt(inner, timestamp, nonce);
    const body = `<xml>
<ToUserName><![CDATA[${CORP_ID}]]></ToUserName>
<Encrypt><![CDATA[${encrypt}]]></Encrypt>
<AgentID>1000002</AgentID>
</xml>`;
    const query = new URLSearchParams({ msg_signature: signature, timestamp, nonce });

    const { store, ingestor } = setup();
    const result = ingestor.handleCallback(body, query);
    expect(result.body).toBe("success");
    const ignored = store.listAudit({ limit: 10 }).find((row) => row.action === "CHANNEL_EVENT_IGNORED");
    expect(ignored?.detail).toContain("kf_msg_or_event");
  });
});
