import { WecomCrypto } from "@wecom/aibot-node-sdk";
import { readFileSync, readdirSync } from "node:fs";
import { createServer } from "node:http";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, test } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { InboundIngestor } from "./inbound.js";
import { createRestServer } from "./rest.js";
import type {
  SmartSheetClient,
  SmartSheetQueryInput,
  SmartSheetRecord,
  SmartSheetUpsertInput,
} from "./smartsheet.js";
import { Store } from "./store.js";
import { createTools } from "./tools.js";
import { signToken } from "./token.js";
import type { WeComClient } from "./wecom-client.js";
import { DispatchWorker } from "./worker.js";

const CORP_ID = "ww_p4_corp";
const TOKEN = "p4_callback_token";
const AES_KEY = "c".repeat(43);
const SUB_SECRET = "p4_subscription_secret_1234";
const DOC_ID = "s3_p4_docid123456";

/** 中台侧调用方：MCP 为主 */
const platformCaller = {
  id: "ai-platform",
  secret: "0123456789abcdef0123456789abcdef",
  scopes: ["message.send", "admin.manage", "audit.read", "smartsheet.read", "smartsheet.write"],
};

/** 第二个调用方：完全不依赖中台插件，只走 REST */
const backendCaller = {
  id: "business-backend",
  secret: "fedcba9876543210fedcba9876543210",
  scopes: ["message.send", "admin.manage", "audit.read", "smartsheet.read"],
};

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
    callers: [platformCaller, backendCaller],
    mcpStdioCaller: "local",
  };
}

class FakeSmartSheet implements SmartSheetClient {
  records: SmartSheetRecord[] = [
    { record_id: "rec_1", values: { 标题: "差旅报销", 金额: 100, 状态: "待审" } },
  ];

  async queryRecords(input: SmartSheetQueryInput) {
    const rows = this.records.map((record) => ({ ...record, values: { ...record.values } }));
    return { records: rows.slice(0, input.limit), nextCursor: null };
  }

  async getRecord(input: { docId: string; sheetTitle: string; recordId: string }) {
    return this.records.find((record) => record.record_id === input.recordId) ?? null;
  }

  async upsertRecord(input: SmartSheetUpsertInput) {
    return { recordId: input.recordId ?? "rec_new", created: !input.recordId };
  }

  async deleteRecords() {
    return { deleted: 0 };
  }
}

function signedCallback(msgId: string, text: string) {
  const wc = new WecomCrypto(TOKEN, AES_KEY, CORP_ID);
  const timestamp = String(Math.floor(Date.now() / 1000));
  const nonce = "nonce_p4";
  const inner = `<xml>
<ToUserName><![CDATA[${CORP_ID}]]></ToUserName>
<FromUserName><![CDATA[zhangsan]]></FromUserName>
<CreateTime>${timestamp}</CreateTime>
<MsgType><![CDATA[text]]></MsgType>
<Content><![CDATA[${text}]]></Content>
<MsgId>${msgId}</MsgId>
<AgentID>1000002</AgentID>
</xml>`;
  const { encrypt, signature } = wc.encrypt(inner, timestamp, nonce);
  const body = `<xml><ToUserName><![CDATA[${CORP_ID}]]></ToUserName><Encrypt><![CDATA[${encrypt}]]></Encrypt></xml>`;
  const query = new URLSearchParams({ msg_signature: signature, timestamp, nonce });
  return { body, query };
}

const closers: (() => Promise<void>)[] = [];
afterEach(async () => {
  await Promise.all(closers.splice(0).map((close) => close()));
});

async function listen(server: ReturnType<typeof createServer>): Promise<number> {
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  closers.push(
    () =>
      new Promise<void>((resolve) => {
        server.close(() => resolve());
      }),
  );
  const address = server.address();
  return typeof address === "object" && address ? address.port : 0;
}

async function setup() {
  const config = makeConfig();
  const store = new Store(openDatabase(":memory:"));
  const ingestor = new InboundIngestor(config, store);
  const smartSheet = new FakeSmartSheet();
  const sent: unknown[] = [];
  const client = {
    sendMessage: async (params: unknown) => {
      sent.push(params);
      return { chunks: 1 };
    },
  } as unknown as WeComClient;
  const tools = createTools({ config, store, client, smartSheet });
  const server = createRestServer({ config, store, ingestor, tools, client, smartSheet });
  const port = await listen(server);
  return {
    base: `http://127.0.0.1:${port}`,
    config,
    store,
    sent,
    platformToken: signToken(platformCaller, { ttlSeconds: 300 }),
    backendToken: signToken(backendCaller, { ttlSeconds: 300 }),
  };
}

function auth(token: string) {
  return { authorization: `Bearer ${token}`, "content-type": "application/json" };
}

async function mcp(base: string, token: string, payload: Record<string, unknown>) {
  const res = await fetch(`${base}/mcp`, {
    method: "POST",
    headers: auth(token),
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, ...payload }),
  });
  return (await res.json()) as {
    result?: { tools?: { name: string }[]; content?: { text: string }[]; isError?: boolean };
    error?: { code: number; message: string };
  };
}

type AuditItem = { action: string; caller: string; decision: string; result: string };

async function listAudit(base: string, token: string): Promise<AuditItem[]> {
  const res = await fetch(`${base}/v1/audit?limit=100`, { headers: { authorization: `Bearer ${token}` } });
  return ((await res.json()) as { items: AuditItem[] }).items;
}

describe("P4 解耦验收", () => {
  test("第二个调用方仅用 REST 完成「收消息 → 查询表格 → 回复」", async () => {
    const { base, config, store, sent, backendToken } = await setup();

    let delivered: {
      conversation_key: string;
      text: string;
      event_id: string;
    } | null = null;
    const subscriber = createServer((req, res) => {
      const chunks: Buffer[] = [];
      req.on("data", (chunk: Buffer) => chunks.push(chunk));
      req.on("end", () => {
        delivered = JSON.parse(Buffer.concat(chunks).toString("utf8")) as typeof delivered;
        res.statusCode = 200;
        res.end("ok");
      });
    });
    const subscriberPort = await listen(subscriber);

    // 1) 第二个调用方通过 REST 完成身份绑定与订阅注册，不经过任何中台组件
    const bindRes = await fetch(`${base}/v1/bindings`, {
      method: "POST",
      headers: auth(backendToken),
      body: JSON.stringify({ external_user_id: "zhangsan", subject_id: "user_1" }),
    });
    expect(bindRes.status).toBe(201);

    const subscribeRes = await fetch(`${base}/v1/subscriptions`, {
      method: "POST",
      headers: auth(backendToken),
      body: JSON.stringify({
        url: `http://127.0.0.1:${subscriberPort}/hook`,
        secret: SUB_SECRET,
        event_types: ["wecom.message.received"],
      }),
    });
    expect(subscribeRes.status).toBe(201);

    // 2) 企微回调入站
    const { body, query } = signedCallback("P4_MSG_1", "帮我查一下本周报销");
    const callbackRes = await fetch(`${base}${config.callbackPath}?${query.toString()}`, {
      method: "POST",
      body,
    });
    expect(callbackRes.status).toBe(200);
    expect(await callbackRes.text()).toBe("success");

    const worker = new DispatchWorker(config, store);
    await worker.tick();
    expect(delivered).not.toBeNull();
    const event = delivered as unknown as { conversation_key: string; text: string };
    expect(event.text).toBe("帮我查一下本周报销");

    // 3) 第二个调用方查询智能表格
    const queryRes = await fetch(`${base}/v1/smartsheet/query`, {
      method: "POST",
      headers: auth(backendToken),
      body: JSON.stringify({ doc_id: DOC_ID, sheet_title: "报销记录", limit: 10 }),
    });
    expect(queryRes.status).toBe(200);
    const queryBody = (await queryRes.json()) as { count: number; records: SmartSheetRecord[] };
    expect(queryBody.count).toBe(1);
    expect(queryBody.records[0]!.values["状态"]).toBe("待审");

    // 4) 第二个调用方回复原会话
    const replyRes = await fetch(`${base}/v1/messages`, {
      method: "POST",
      headers: auth(backendToken),
      body: JSON.stringify({
        conversation_key: event.conversation_key,
        text: "本周 1 条报销，状态待审",
        idempotency_key: "p4_reply_1",
      }),
    });
    expect(replyRes.status).toBe(200);
    expect(sent).toHaveLength(1);

    // 5) 全链路审计都能按调用方查到
    const audit = await listAudit(base, backendToken);
    const mine = audit.filter((item) => item.caller === backendCaller.id);
    expect(mine.some((item) => item.action === "CHANNEL_BINDING_CREATED")).toBe(true);
    expect(mine.some((item) => item.action === "SUBSCRIPTION_CREATED")).toBe(true);
    expect(mine.some((item) => item.action === "SMARTSHEET_QUERY" && item.result === "SUCCESS")).toBe(true);
    expect(mine.some((item) => item.action === "MESSAGE_SEND" && item.result === "SUCCESS")).toBe(true);
    expect(audit.some((item) => item.caller === platformCaller.id)).toBe(false);
  });

  test("同一业务操作经 MCP 与 REST 返回一致结果，越权判定也一致", async () => {
    const { base, platformToken, backendToken } = await setup();
    const args = { doc_id: DOC_ID, sheet_title: "报销记录", limit: 10 };

    const restRes = await fetch(`${base}/v1/smartsheet/query`, {
      method: "POST",
      headers: auth(backendToken),
      body: JSON.stringify(args),
    });
    const restBody = (await restRes.json()) as { count: number; records: SmartSheetRecord[] };

    const mcpRes = await mcp(base, platformToken, {
      method: "tools/call",
      params: {
        name: "app-smartsheet",
        arguments: {
          action: "query_records",
          doc_id: args.doc_id,
          payload: { sheet_title: args.sheet_title, limit: args.limit },
        },
      },
    });
    expect(mcpRes.result?.isError).toBeUndefined();
    const mcpBody = JSON.parse(mcpRes.result!.content![0]!.text) as {
      data: { count: number; records: SmartSheetRecord[] };
    };
    expect(mcpBody.data.count).toBe(restBody.count);
    expect(mcpBody.data.records).toEqual(restBody.records);

    // 第二个调用方没有写权限：调用被拒，REST 同样 403
    const mcpDenied = await mcp(base, backendToken, {
      method: "tools/call",
      params: {
        name: "app-smartsheet",
        arguments: {
          action: "upsert_record",
          doc_id: DOC_ID,
          payload: { sheet_title: "报销记录", values: { 标题: "越权" } },
        },
      },
    });
    expect(mcpDenied.result?.isError).toBe(true);
    expect((JSON.parse(mcpDenied.result!.content![0]!.text) as { code: string }).code).toBe("FORBIDDEN_SCOPE");

    const restDenied = await fetch(`${base}/v1/smartsheet/upsert`, {
      method: "POST",
      headers: auth(backendToken),
      body: JSON.stringify({
        doc_id: DOC_ID,
        sheet_title: "报销记录",
        values: { 标题: "越权" },
        idempotency_key: "p4_denied",
      }),
    });
    expect(restDenied.status).toBe(403);
    expect(((await restDenied.json()) as { code: string }).code).toBe("FORBIDDEN_SCOPE");
  });

  test("服务代码不引用 OpenClaw 插件，移除中台侧插件不影响运行", () => {
    const dir = dirname(fileURLToPath(import.meta.url));
    const sources = readdirSync(dir).filter((name) => name.endsWith(".ts") && !name.endsWith(".test.ts"));
    expect(sources.length).toBeGreaterThan(0);

    for (const file of sources) {
      const source = readFileSync(join(dir, file), "utf8");
      const specifiers = [...source.matchAll(/(?:from\s+|import\s*\(\s*)["']([^"']+)["']/g)].map(
        (match) => match[1]!,
      );
      for (const specifier of specifiers) {
        // 服务只能依赖自身目录内的模块或 node 内置 / 第三方包，不能反向依赖插件入口
        expect(specifier.startsWith("../"), `${file} 引用了服务目录之外：${specifier}`).toBe(false);
        expect(specifier.startsWith("openclaw"), `${file} 引用了 openclaw：${specifier}`).toBe(false);
      }
    }
  });
});
