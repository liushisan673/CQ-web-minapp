import { afterEach, describe, expect, test } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import type { DocClient, DocReadInput, DocReadResult } from "./doc.js";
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

const DOC_A = "s3_doc_allowed_0001";
const DOC_B = "s3_doc_denied_0002";
const DOC_TEXT_A = "w3_doc_allowed_0001";
const DOC_TEXT_B = "w3_doc_denied_0002";

const writer = {
  id: "writer",
  secret: "0123456789abcdef0123456789abcdef",
  scopes: ["smartsheet.read", "smartsheet.write", "doc.read", "admin.manage", "audit.read"],
};
const other = {
  id: "other",
  secret: "fedcba9876543210fedcba9876543210",
  scopes: ["smartsheet.read", "doc.read", "audit.read"],
};
const reader = {
  id: "reader",
  secret: "abcdef0123456789abcdef0123456789",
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
    callers: [writer, other, reader],
    mcpStdioCaller: "local",
  };
}

class FakeSmartSheet implements SmartSheetClient {
  queries: SmartSheetQueryInput[] = [];
  upsertAttempts = 0;

  async queryRecords(input: SmartSheetQueryInput) {
    this.queries.push(input);
    return { records: [] as SmartSheetRecord[], nextCursor: null };
  }

  async getRecord() {
    return null;
  }

  async upsertRecord(input: SmartSheetUpsertInput) {
    this.upsertAttempts += 1;
    return { recordId: input.recordId ?? "rec_new", created: !input.recordId };
  }

  async deleteRecords() {
    return { deleted: 0 };
  }
}

class FakeDoc implements DocClient {
  reads: DocReadInput[] = [];

  async readDoc(input: DocReadInput): Promise<DocReadResult> {
    this.reads.push(input);
    return { docId: input.docId, title: "制度", content: "正文" };
  }
}

const closers: (() => Promise<void>)[] = [];
afterEach(async () => {
  await Promise.all(closers.splice(0).map((close) => close()));
});

async function setup() {
  const config = makeConfig();
  const store = new Store(openDatabase(":memory:"));
  const ingestor = new InboundIngestor(config, store);
  const smartSheet = new FakeSmartSheet();
  const doc = new FakeDoc();
  const client = { sendMessage: async () => ({ chunks: 1 }) } as unknown as WeComClient;
  const tools = createTools({ config, store, client, smartSheet, doc });
  const server = createRestServer({ config, store, ingestor, tools, client, smartSheet, doc });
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
    smartSheet,
    doc,
    writerToken: signToken(writer, { ttlSeconds: 300 }),
    otherToken: signToken(other, { ttlSeconds: 300 }),
    readerToken: signToken(reader, { ttlSeconds: 300 }),
  };
}

function auth(token: string) {
  return { authorization: `Bearer ${token}`, "content-type": "application/json" };
}

async function grant(
  base: string,
  token: string,
  body: { caller: string; capability: string; resource: string },
) {
  return fetch(`${base}/v1/resource-acls`, {
    method: "POST",
    headers: auth(token),
    body: JSON.stringify(body),
  });
}

async function query(base: string, token: string, docId: string) {
  return fetch(`${base}/v1/smartsheet/query`, {
    method: "POST",
    headers: auth(token),
    body: JSON.stringify({ doc_id: docId, sheet_title: "报销记录" }),
  });
}

type AuditItem = { action: string; caller: string; decision: string; error_code: string | null };

async function listAudit(base: string, token: string): Promise<AuditItem[]> {
  const res = await fetch(`${base}/v1/audit?limit=100`, { headers: { authorization: `Bearer ${token}` } });
  return ((await res.json()) as { items: AuditItem[] }).items;
}

describe("resource acl", () => {
  test("未配置 ACL 时沿用 scope 授权", async () => {
    const { base, writerToken, smartSheet } = await setup();
    const res = await query(base, writerToken, DOC_B);
    expect(res.status).toBe(200);
    expect(smartSheet.queries).toHaveLength(1);
  });

  test("配置白名单后只允许列出的资源，越界返回 403 并写 DENY 审计", async () => {
    const { base, writerToken, smartSheet } = await setup();

    const grantRes = await grant(base, writerToken, {
      caller: writer.id,
      capability: "smartsheet.read",
      resource: DOC_A,
    });
    expect(grantRes.status).toBe(201);

    expect((await query(base, writerToken, DOC_A)).status).toBe(200);
    const denied = await query(base, writerToken, DOC_B);
    expect(denied.status).toBe(403);
    expect(((await denied.json()) as { code: string }).code).toBe("FORBIDDEN_RESOURCE");
    expect(smartSheet.queries).toHaveLength(1);

    const audit = await listAudit(base, writerToken);
    const row = audit.find((item) => item.action === "SMARTSHEET_QUERY" && item.decision === "DENY");
    expect(row).toBeTruthy();
    expect(row!.caller).toBe(writer.id);
    expect(row!.error_code).toBe("FORBIDDEN_RESOURCE");
  });

  test("ACL 按调用方隔离，不影响其他调用方", async () => {
    const { base, writerToken, otherToken } = await setup();
    await grant(base, writerToken, {
      caller: writer.id,
      capability: "smartsheet.read",
      resource: DOC_A,
    });

    expect((await query(base, writerToken, DOC_B)).status).toBe(403);
    expect((await query(base, otherToken, DOC_B)).status).toBe(200);
  });

  test("单条写入越界时不调用智能表格客户端", async () => {
    const { base, writerToken, smartSheet } = await setup();
    await grant(base, writerToken, {
      caller: writer.id,
      capability: "smartsheet.write",
      resource: DOC_A,
    });

    const res = await fetch(`${base}/v1/smartsheet/upsert`, {
      method: "POST",
      headers: auth(writerToken),
      body: JSON.stringify({
        doc_id: DOC_B,
        sheet_title: "报销记录",
        values: { 标题: "越界" },
        idempotency_key: "idem_acl_upsert",
      }),
    });
    expect(res.status).toBe(403);
    expect(((await res.json()) as { code: string }).code).toBe("FORBIDDEN_RESOURCE");
    expect(smartSheet.upsertAttempts).toBe(0);
  });

  test("批量写入越界时不创建待确认操作", async () => {
    const { base, writerToken, smartSheet } = await setup();
    await grant(base, writerToken, {
      caller: writer.id,
      capability: "smartsheet.write",
      resource: DOC_A,
    });

    const res = await fetch(`${base}/v1/smartsheet/batch-upsert`, {
      method: "POST",
      headers: auth(writerToken),
      body: JSON.stringify({
        doc_id: DOC_B,
        sheet_title: "报销记录",
        items: [{ values: { 标题: "越界" } }],
        idempotency_key: "idem_acl_batch",
      }),
    });
    expect(res.status).toBe(403);
    expect(((await res.json()) as { code: string }).code).toBe("FORBIDDEN_RESOURCE");
    expect(smartSheet.upsertAttempts).toBe(0);
  });

  test("文档读取越界返回 403 且不调用客户端", async () => {
    const { base, writerToken, doc } = await setup();
    await grant(base, writerToken, {
      caller: writer.id,
      capability: "doc.read",
      resource: DOC_TEXT_A,
    });

    const ok = await fetch(`${base}/v1/docs/${DOC_TEXT_A}`, { headers: auth(writerToken) });
    expect(ok.status).toBe(200);

    const denied = await fetch(`${base}/v1/docs/${DOC_TEXT_B}`, { headers: auth(writerToken) });
    expect(denied.status).toBe(403);
    expect(((await denied.json()) as { code: string }).code).toBe("FORBIDDEN_RESOURCE");
    expect(doc.reads).toHaveLength(1);
  });

  test("非 admin.manage 调用方不能管理 ACL", async () => {
    const { base, readerToken } = await setup();
    const res = await grant(base, readerToken, {
      caller: reader.id,
      capability: "smartsheet.read",
      resource: DOC_A,
    });
    expect(res.status).toBe(403);
    expect(((await res.json()) as { code: string }).code).toBe("FORBIDDEN_SCOPE");
  });

  test("非法 capability 或不存在的调用方返回 400", async () => {
    const { base, writerToken } = await setup();

    const badCapability = await grant(base, writerToken, {
      caller: writer.id,
      capability: "smartsheet.delete",
      resource: DOC_A,
    });
    expect(badCapability.status).toBe(400);

    const unknownCaller = await grant(base, writerToken, {
      caller: "ghost",
      capability: "smartsheet.read",
      resource: DOC_A,
    });
    expect(unknownCaller.status).toBe(400);
  });

  test("删除 ACL 后恢复为 scope 授权", async () => {
    const { base, writerToken } = await setup();
    const created = (await (
      await grant(base, writerToken, { caller: writer.id, capability: "smartsheet.read", resource: DOC_A })
    ).json()) as { acl: { id: string } };

    expect((await query(base, writerToken, DOC_B)).status).toBe(403);

    const del = await fetch(`${base}/v1/resource-acls/${created.acl.id}`, {
      method: "DELETE",
      headers: auth(writerToken),
    });
    expect(del.status).toBe(200);

    expect((await query(base, writerToken, DOC_B)).status).toBe(200);
  });
});
