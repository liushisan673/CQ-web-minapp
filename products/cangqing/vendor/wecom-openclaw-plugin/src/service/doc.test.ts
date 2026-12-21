import { afterEach, describe, expect, test } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import type { DocClient, DocReadInput, DocReadResult } from "./doc.js";
import { createUnavailableDocClient } from "./doc.js";
import { InboundIngestor } from "./inbound.js";
import { createRestServer } from "./rest.js";
import { Store } from "./store.js";
import { createTools } from "./tools.js";
import { signToken } from "./token.js";
import type { WeComClient } from "./wecom-client.js";

const DOC_ID = "doc_abcdef1234567890";

const docReader = {
  id: "doc-reader",
  secret: "0123456789abcdef0123456789abcdef",
  scopes: ["doc.read", "audit.read"],
};
const otherCaller = {
  id: "report-reader",
  secret: "fedcba9876543210fedcba9876543210",
  scopes: ["smartsheet.read", "audit.read"],
};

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
    subscriptionMaxAttempts: 5,
    subscriptionTimeoutMs: 2000,
    allowInsecureSubscriptions: true,
    callers: [docReader, otherCaller],
    mcpStdioCaller: "local",
  };
}

class FakeDocClient implements DocClient {
  calls: DocReadInput[] = [];
  content = "本周报销指引。联系电话 13812345678，邮箱 finance@example.com。";
  title = "报销制度";
  fail: Error | null = null;

  async readDoc(input: DocReadInput): Promise<DocReadResult> {
    this.calls.push(input);
    if (this.fail) throw this.fail;
    return { docId: input.docId, title: this.title, content: this.content };
  }
}

const closers: (() => Promise<void>)[] = [];
afterEach(async () => {
  await Promise.all(closers.splice(0).map((close) => close()));
});

async function setup(
  doc: DocClient | null = new FakeDocClient(),
  overrides: Partial<ServiceConfig> = {},
) {
  const config = { ...makeConfig(), ...overrides };
  const store = new Store(openDatabase(":memory:"));
  const ingestor = new InboundIngestor(config, store);
  const wecom = { sendMessage: async () => ({ chunks: 1 }) } as unknown as WeComClient;
  const client = doc ?? undefined;
  const tools = createTools({ config, store, client: wecom, doc: client });
  const server = createRestServer({ config, store, ingestor, tools, client: wecom, doc: client });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  closers.push(
    () =>
      new Promise<void>((resolve) => {
        server.close(() => resolve());
      }),
  );
  const address = server.address();
  const port = typeof address === "object" && address ? address.port : 0;
  return {
    base: `http://127.0.0.1:${port}`,
    store,
    fake: client as FakeDocClient | undefined,
    token: signToken(docReader, { ttlSeconds: 300 }),
    otherToken: signToken(otherCaller, { ttlSeconds: 300 }),
  };
}

function auth(token: string) {
  return { authorization: `Bearer ${token}`, "content-type": "application/json" };
}

type AuditItem = {
  action: string;
  caller: string;
  resource: string | null;
  decision: string;
  result: string;
  error_code: string | null;
  detail: string | null;
};

async function listAudit(base: string, token: string): Promise<AuditItem[]> {
  const res = await fetch(`${base}/v1/audit?limit=50`, {
    headers: { authorization: `Bearer ${token}` },
  });
  return ((await res.json()) as { items: AuditItem[] }).items;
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

describe("doc read capability", () => {
  test("REST 读取文档并脱敏手机号与邮箱，审计只落脱敏标识", async () => {
    const { base, token, fake } = await setup();

    const res = await fetch(`${base}/v1/docs/${DOC_ID}`, { headers: auth(token) });
    expect(res.status).toBe(200);
    const body = (await res.json()) as {
      doc_id: string;
      title: string;
      content: string;
      truncated: boolean;
      redactions: { phone: number; email: number; terms: number };
    };
    expect(body.doc_id).toBe(DOC_ID);
    expect(body.title).toBe("报销制度");
    expect(body.truncated).toBe(false);
    expect(body.redactions).toEqual({ phone: 1, email: 1, terms: 0 });
    expect(body.content).toContain("138****5678");
    expect(body.content).toContain("f***@example.com");
    expect(body.content).not.toContain("13812345678");
    expect(body.content).not.toContain("finance@example.com");
    expect(fake!.calls).toEqual([{ docId: DOC_ID }]);

    const audit = await listAudit(base, token);
    const row = audit.find((item) => item.action === "DOC_READ");
    expect(row).toBeTruthy();
    expect(row!.result).toBe("SUCCESS");
    expect(row!.resource).toContain("****");
    expect(row!.detail).toContain('"phone":1');
    expect(JSON.stringify(row)).not.toContain(DOC_ID);
  });

  test("可配置敏感词黑名单在服务端替换并计数", async () => {
    const fake = new FakeDocClient();
    fake.content = "内部机密：本周薪酬明细如下，内部机密不可外传。联系电话 13812345678。";
    const { base, token } = await setup(fake, { docRedactTerms: ["内部机密", "薪酬明细"] });

    const res = await fetch(`${base}/v1/docs/${DOC_ID}`, { headers: auth(token) });
    expect(res.status).toBe(200);
    const body = (await res.json()) as {
      content: string;
      redactions: { phone: number; email: number; terms: number };
    };
    expect(body.content).not.toContain("内部机密");
    expect(body.content).not.toContain("薪酬明细");
    expect(body.content).toContain("[REDACTED]");
    expect(body.redactions).toEqual({ phone: 1, email: 0, terms: 3 });
  });

  test("缺少 doc.read 的调用方返回 403，且不调用文档客户端", async () => {
    const { base, otherToken, fake } = await setup();

    const res = await fetch(`${base}/v1/docs/${DOC_ID}`, { headers: auth(otherToken) });
    expect(res.status).toBe(403);
    expect(((await res.json()) as { code: string }).code).toBe("FORBIDDEN_SCOPE");
    expect(fake!.calls).toHaveLength(0);

    const audit = await listAudit(base, otherToken);
    const denied = audit.filter((item) => item.action === "DOC_READ" && item.decision === "DENY");
    expect(denied.some((item) => item.caller === otherCaller.id)).toBe(true);
    expect(denied.every((item) => item.error_code === "FORBIDDEN_SCOPE")).toBe(true);
  });

  test("未注入 DocClient 时返回 503 DOC_UNAVAILABLE", async () => {
    const { base, token } = await setup(createUnavailableDocClient());

    const res = await fetch(`${base}/v1/docs/${DOC_ID}`, { headers: auth(token) });
    expect(res.status).toBe(503);
    expect(((await res.json()) as { code: string }).code).toBe("DOC_UNAVAILABLE");
  });

  test("doc_id 为空返回 400", async () => {
    const { base, token, fake } = await setup();

    const res = await fetch(`${base}/v1/docs/%20`, { headers: auth(token) });
    expect(res.status).toBe(400);
    expect(((await res.json()) as { code: string }).code).toBe("INVALID_REQUEST");
    expect(fake!.calls).toHaveLength(0);
  });

  test("按文档链接读取：解析 docid、忽略 scode，并支持 GET 编码链接", async () => {
    const { base, token, fake } = await setup();
    const url = "https://doc.weixin.qq.com/doc/w3_link123?scode=abc";

    const res = await fetch(`${base}/v1/docs/read`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({ doc_url: url }),
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as { doc_id: string };
    expect(body.doc_id).toBe("w3_link123");
    expect(fake!.calls[0]).toEqual({ docId: "w3_link123" });

    const direct = await fetch(`${base}/v1/docs/${encodeURIComponent(url)}`, {
      headers: auth(token),
    });
    expect(direct.status).toBe(200);
    expect(fake!.calls[1]).toEqual({ docId: "w3_link123" });

    const audit = await listAudit(base, token);
    const row = audit.find(
      (item) => item.action === "DOC_READ" && String(item.detail).includes('"source":"link"'),
    );
    expect(row).toBeTruthy();
  });

  test("智能表格链接不能走文档读取，返回明确错误", async () => {
    const { base, token, fake } = await setup();

    const res = await fetch(`${base}/v1/docs/read`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({
        doc_url: "https://doc.weixin.qq.com/smartsheet/s3_x1?scode=abc",
      }),
    });
    expect(res.status).toBe(400);
    const body = (await res.json()) as { code: string; message: string };
    expect(body.code).toBe("INVALID_REQUEST");
    expect(body.message).toContain("智能表格");
    expect(fake!.calls).toHaveLength(0);
  });

  test("超大正文按字节截断并标记 truncated", async () => {
    const { base, token, fake } = await setup();
    fake!.content = "a".repeat(300 * 1024);

    const res = await fetch(`${base}/v1/docs/${DOC_ID}`, { headers: auth(token) });
    expect(res.status).toBe(200);
    const body = (await res.json()) as { content: string; truncated: boolean };
    expect(body.truncated).toBe(true);
    expect(Buffer.byteLength(body.content, "utf8")).toBeLessThanOrEqual(256 * 1024);
  });

  test("MCP 按 scope 暴露工具，调用结果与 REST 一致", async () => {
    const { base, token, otherToken } = await setup();

    const tools = await mcp(base, token, { method: "tools/list" });
    expect(tools.result!.tools!.map((tool) => tool.name)).toContain("bot-doc");

    const called = await mcp(base, token, {
      method: "tools/call",
      params: {
        name: "bot-doc",
        arguments: { action: "read_markdown", doc_id: DOC_ID },
      },
    });
    expect(called.result?.isError).toBeUndefined();
    const payload = JSON.parse(called.result!.content![0]!.text) as {
      doc_id: string;
      data: { content: string };
    };
    expect(payload.doc_id).toBe(DOC_ID);
    expect(payload.data.content).toContain("138****5678");

    const linked = await mcp(base, token, {
      method: "tools/call",
      params: {
        name: "bot-doc",
        arguments: {
          action: "read_markdown",
          doc_url: "https://doc.weixin.qq.com/sheet/w3_mcp1?scode=x",
        },
      },
    });
    expect(linked.result?.isError).toBeUndefined();
    const linkedPayload = JSON.parse(linked.result!.content![0]!.text) as { doc_id: string };
    expect(linkedPayload.doc_id).toBe("w3_mcp1");

    const denied = await mcp(base, otherToken, {
      method: "tools/call",
      params: {
        name: "bot-doc",
        arguments: { action: "read_markdown", doc_id: DOC_ID },
      },
    });
    expect(denied.result?.isError).toBe(true);
    expect((JSON.parse(denied.result!.content![0]!.text) as { code: string }).code).toBe("FORBIDDEN_SCOPE");

    const unknown = await mcp(base, token, {
      method: "tools/call",
      params: { name: "wecom_unknown_tool", arguments: {} },
    });
    expect(unknown.error?.code).toBe(-32602);
  });
});
