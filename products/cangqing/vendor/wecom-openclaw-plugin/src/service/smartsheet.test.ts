import { afterEach, describe, expect, test } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { ServiceError } from "./errors.js";
import { InboundIngestor } from "./inbound.js";
import { createRestServer } from "./rest.js";
import type {
  SmartSheetClient,
  SmartSheetField,
  SmartSheetInvokeInput,
  SmartSheetOperation,
  SmartSheetQueryInput,
  SmartSheetRecord,
  SmartSheetSheet,
  SmartSheetUpsertInput,
} from "./smartsheet.js";
import { createUnavailableSmartSheetClient } from "./smartsheet.js";
import { Store } from "./store.js";
import { createTools } from "./tools.js";
import { signToken } from "./token.js";
import type { WeComClient } from "./wecom-client.js";

const DOC_ID = "s3_docid12345678";
const SHEET_TITLE = "报销记录";

const writer = {
  id: "ai-platform",
  secret: "0123456789abcdef0123456789abcdef",
  scopes: ["smartsheet.read", "smartsheet.write", "audit.read"],
};
const reader = {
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
    callers: [writer, reader],
    mcpStdioCaller: "local",
  };
}

class FakeSmartSheetClient implements SmartSheetClient {
  records = new Map<string, SmartSheetRecord>();
  queries: SmartSheetQueryInput[] = [];
  upserts: SmartSheetUpsertInput[] = [];
  upsertAttempts = 0;
  getCalls = 0;
  failGet = false;
  failUpsert: Error | null = null;
  sheets: SmartSheetSheet[] = [{ sheet_id: "s1", title: SHEET_TITLE, type: "smartsheet" }];
  fields: SmartSheetField[] = [
    { field_id: "f1", field_title: "标题", field_type: "FIELD_TYPE_TEXT" },
    { field_id: "f2", field_title: "薪资", field_type: "FIELD_TYPE_NUMBER" },
  ];
  invokes: { operation: SmartSheetOperation; input: SmartSheetInvokeInput }[] = [];
  private seq = 0;

  async invoke(operation: SmartSheetOperation, input: SmartSheetInvokeInput) {
    this.invokes.push({ operation, input });
    return { operation, ok: true };
  }

  async listSheets() {
    return this.sheets;
  }

  async listFields() {
    return this.fields;
  }

  async queryRecords(input: SmartSheetQueryInput) {
    this.queries.push(input);
    let rows = [...this.records.values()];
    if (input.fieldTitles) {
      const titles = input.fieldTitles;
      rows = rows.map((row) => ({
        record_id: row.record_id,
        values: Object.fromEntries(titles.filter((title) => title in row.values).map((title) => [title, row.values[title]])),
      }));
    }
    return { records: rows.slice(0, input.limit), nextCursor: rows.length > input.limit ? "cursor_2" : null };
  }

  async getRecord(input: { docId: string; sheetTitle: string; recordId: string }) {
    this.getCalls += 1;
    if (this.failGet) throw new Error("read back failed");
    return this.records.get(input.recordId) ?? null;
  }

  async upsertRecord(input: SmartSheetUpsertInput) {
    this.upsertAttempts += 1;
    if (this.failUpsert) throw this.failUpsert;
    this.upserts.push(input);
    if (input.recordId) {
      const existing = this.records.get(input.recordId);
      this.records.set(input.recordId, {
        record_id: input.recordId,
        values: { ...(existing?.values ?? {}), ...input.values },
      });
      return { recordId: input.recordId, created: false };
    }
    this.seq += 1;
    const recordId = `rec_${this.seq}`;
    this.records.set(recordId, { record_id: recordId, values: input.values });
    return { recordId, created: true };
  }

  async deleteRecords(input: { docId: string; sheetTitle: string; recordIds: string[] }) {
    for (const id of input.recordIds) this.records.delete(id);
    return { deleted: input.recordIds.length };
  }
}

const closers: (() => Promise<void>)[] = [];
afterEach(async () => {
  await Promise.all(closers.splice(0).map((close) => close()));
});

async function setup(
  smartSheet: SmartSheetClient = new FakeSmartSheetClient(),
  overrides: Partial<ServiceConfig> = {},
  robotSmartSheet?: SmartSheetClient,
) {
  const config = { ...makeConfig(), ...overrides };
  const store = new Store(openDatabase(":memory:"));
  const ingestor = new InboundIngestor(config, store);
  const wecom = { sendMessage: async () => ({ chunks: 1 }) } as unknown as WeComClient;
  const tools = createTools({ config, store, client: wecom, smartSheet, robotSmartSheet });
  const server = createRestServer({
    config,
    store,
    ingestor,
    tools,
    client: wecom,
    smartSheet,
    robotSmartSheet,
  });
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
    fake: smartSheet as FakeSmartSheetClient,
    token: signToken(writer, { ttlSeconds: 300 }),
    readerToken: signToken(reader, { ttlSeconds: 300 }),
  };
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

describe("smartsheet capability", () => {
  test("REST 查询返回记录，审计中的 docid 已脱敏", async () => {
    const { base, token, fake } = await setup();
    fake.records.set("rec_1", {
      record_id: "rec_1",
      values: { 标题: "差旅报销", 金额: 100, 状态: "待审" },
    });

    const res = await fetch(`${base}/v1/smartsheet/query`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({
        doc_id: DOC_ID,
        sheet_title: SHEET_TITLE,
        field_titles: ["标题", "状态"],
        limit: 10,
      }),
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as {
      count: number;
      records: SmartSheetRecord[];
      next_cursor: string | null;
    };
    expect(body.count).toBe(1);
    expect(body.records[0]!.values).toEqual({ 标题: "差旅报销", 状态: "待审" });
    expect(body.next_cursor).toBeNull();
    expect(fake.queries[0]).toMatchObject({ docId: DOC_ID, sheetTitle: SHEET_TITLE, limit: 10 });

    const audit = await listAudit(base, token);
    const row = audit.find((item) => item.action === "SMARTSHEET_QUERY" && item.caller === writer.id);
    expect(row).toBeTruthy();
    expect(row!.resource).toContain("****");
    expect(JSON.stringify(row)).not.toContain(DOC_ID);
  });

  test("结构发现：先列子表再列字段，并应用字段黑名单", async () => {
    const { base, token } = await setup(undefined, { smartsheetFieldBlacklist: ["薪资"] });

    const sheetsRes = await fetch(`${base}/v1/smartsheet/describe`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({ doc_id: DOC_ID }),
    });
    expect(sheetsRes.status).toBe(200);
    const sheetsBody = (await sheetsRes.json()) as {
      sheets: SmartSheetSheet[];
      count: number;
    };
    expect(sheetsBody.count).toBe(1);
    expect(sheetsBody.sheets[0]).toMatchObject({ sheet_id: "s1", title: SHEET_TITLE });

    const fieldsRes = await fetch(`${base}/v1/smartsheet/describe`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({ doc_id: DOC_ID, sheet_title: SHEET_TITLE }),
    });
    expect(fieldsRes.status).toBe(200);
    const fieldsBody = (await fieldsRes.json()) as {
      sheet_title: string;
      fields: SmartSheetField[];
      count: number;
    };
    expect(fieldsBody.sheet_title).toBe(SHEET_TITLE);
    expect(fieldsBody.fields.map((field) => field.field_title)).toEqual(["标题"]);
    expect(fieldsBody.count).toBe(1);

    const audit = await listAudit(base, token);
    const row = audit.find(
      (item) => item.action === "SMARTSHEET_DESCRIBE" && item.caller === writer.id,
    );
    expect(row).toBeTruthy();
    expect(JSON.stringify(row)).not.toContain(DOC_ID);
  });

  test("缺少 smartsheet.write 的调用方写入返回 403，且留下拒绝审计", async () => {
    const { base, readerToken, fake } = await setup();

    const res = await fetch(`${base}/v1/smartsheet/upsert`, {
      method: "POST",
      headers: auth(readerToken),
      body: JSON.stringify({
        doc_id: DOC_ID,
        sheet_title: SHEET_TITLE,
        values: { 标题: "越权写入" },
        idempotency_key: "idem_denied",
      }),
    });
    expect(res.status).toBe(403);
    const body = (await res.json()) as { code: string };
    expect(body.code).toBe("FORBIDDEN_SCOPE");
    expect(fake.upserts).toHaveLength(0);

    const audit = await listAudit(base, readerToken);
    const denied = audit.filter(
      (item) => item.action === "SMARTSHEET_UPSERT" && item.decision === "DENY",
    );
    expect(denied.some((item) => item.caller === reader.id)).toBe(true);
    expect(denied.every((item) => item.error_code === "FORBIDDEN_SCOPE")).toBe(true);
  });

  test("写入缺少幂等键返回 400，不调用客户端", async () => {
    const { base, token, fake } = await setup();

    const res = await fetch(`${base}/v1/smartsheet/upsert`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({
        doc_id: DOC_ID,
        sheet_title: SHEET_TITLE,
        values: { 标题: "无幂等键" },
      }),
    });
    expect(res.status).toBe(400);
    expect(((await res.json()) as { code: string }).code).toBe("INVALID_REQUEST");
    expect(fake.upserts).toHaveLength(0);
  });

  test("重复幂等键只写入一次，第二次直接返回首次结果", async () => {
    const { base, token, fake } = await setup();
    const payload = {
      doc_id: DOC_ID,
      sheet_title: SHEET_TITLE,
      values: { 标题: "重复提交", 金额: 88 },
      idempotency_key: "idem_upsert_1",
    };

    const first = await fetch(`${base}/v1/smartsheet/upsert`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify(payload),
    });
    const firstBody = (await first.json()) as { record_id: string; created: boolean; verified: boolean };
    expect(first.status).toBe(200);
    expect(firstBody.created).toBe(true);
    expect(firstBody.verified).toBe(true);

    const second = await fetch(`${base}/v1/smartsheet/upsert`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify(payload),
    });
    const secondBody = (await second.json()) as { record_id: string };
    expect(second.status).toBe(200);
    expect(secondBody.record_id).toBe(firstBody.record_id);
    expect(fake.upserts).toHaveLength(1);
    expect(fake.records.size).toBe(1);

    const audit = await listAudit(base, token);
    expect(
      audit.some((item) => item.action === "SMARTSHEET_UPSERT" && item.detail?.includes("idempotent_replay")),
    ).toBe(true);
  });

  test("相同幂等键复用不同请求内容返回 409，不重复写入", async () => {
    const { base, token, fake } = await setup();
    const headers = { ...auth(token), "idempotency-key": "idem_mismatch" };

    const first = await fetch(`${base}/v1/smartsheet/upsert`, {
      method: "POST",
      headers,
      body: JSON.stringify({ doc_id: DOC_ID, sheet_title: SHEET_TITLE, values: { 标题: "A" } }),
    });
    expect(first.status).toBe(200);

    const second = await fetch(`${base}/v1/smartsheet/upsert`, {
      method: "POST",
      headers,
      body: JSON.stringify({ doc_id: DOC_ID, sheet_title: SHEET_TITLE, values: { 标题: "B" } }),
    });
    expect(second.status).toBe(409);
    expect(((await second.json()) as { code: string }).code).toBe("IDEMPOTENCY_CONFLICT");
    expect(fake.upsertAttempts).toBe(1);
    expect(fake.records.size).toBe(1);
  });

  test("上游写入失败后同一幂等键不重复调用上游，新键可以重试", async () => {
    const { base, token, fake } = await setup();
    fake.failUpsert = new ServiceError("WECOM_API_ERROR", "上游写入失败");
    const payload = {
      doc_id: DOC_ID,
      sheet_title: SHEET_TITLE,
      values: { 标题: "失败重试" },
      idempotency_key: "idem_upstream_fail",
    };

    const first = await fetch(`${base}/v1/smartsheet/upsert`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify(payload),
    });
    expect(first.status).toBe(502);
    expect(((await first.json()) as { code: string }).code).toBe("WECOM_API_ERROR");

    const second = await fetch(`${base}/v1/smartsheet/upsert`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify(payload),
    });
    expect(second.status).toBe(502);
    expect(((await second.json()) as { code: string }).code).toBe("WECOM_API_ERROR");
    expect(fake.upsertAttempts).toBe(1);

    const retry = await fetch(`${base}/v1/smartsheet/upsert`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({ ...payload, idempotency_key: "idem_upstream_fail_2" }),
    });
    expect(retry.status).toBe(502);
    expect(fake.upsertAttempts).toBe(2);
  });

  test("写入后读取校验失败时仍返回写入结果，但标记 verified=false", async () => {
    const { base, token, fake } = await setup();
    fake.failGet = true;

    const res = await fetch(`${base}/v1/smartsheet/upsert`, {
      method: "POST",
      headers: { ...auth(token), "idempotency-key": "idem_verify_fail" },
      body: JSON.stringify({
        doc_id: DOC_ID,
        sheet_title: SHEET_TITLE,
        values: { 标题: "校验失败" },
      }),
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as { verified: boolean; record_id: string };
    expect(body.verified).toBe(false);
    expect(body.record_id).toBe("rec_1");
    expect(fake.getCalls).toBe(1);

    const audit = await listAudit(base, token);
    const row = audit.find((item) => item.action === "SMARTSHEET_UPSERT" && item.result === "SUCCESS");
    expect(row?.detail).toContain("verify_error");
  });

  test("MCP 工具按 scope 暴露，查询结果与 REST 语义一致", async () => {
    const { base, token, readerToken, fake } = await setup();
    fake.records.set("rec_1", { record_id: "rec_1", values: { 标题: "MCP 查询" } });

    const writerList = await mcp(base, token, { method: "tools/list" });
    const writerTools = writerList.result!.tools!.map((tool) => tool.name);
    expect(writerTools).toContain("app-smartsheet");

    const readerList = await mcp(base, readerToken, { method: "tools/list" });
    const readerTools = readerList.result!.tools!.map((tool) => tool.name);
    expect(readerTools).toContain("app-smartsheet");

    const called = await mcp(base, token, {
      method: "tools/call",
      params: {
        name: "app-smartsheet",
        arguments: {
          action: "query_records",
          doc_id: DOC_ID,
          payload: { sheet_title: SHEET_TITLE, limit: 5 },
        },
      },
    });
    expect(called.result?.isError).toBeUndefined();
    const mcpPayload = JSON.parse(called.result!.content![0]!.text) as {
      doc_id: string;
      data: { count: number; records: SmartSheetRecord[] };
    };
    expect(mcpPayload.data.count).toBe(1);
    expect(mcpPayload.data.records[0]!.values).toEqual({ 标题: "MCP 查询" });
    expect(mcpPayload.doc_id).toBe(DOC_ID);

    const restRes = await fetch(`${base}/v1/smartsheet/query`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({ doc_id: DOC_ID, sheet_title: SHEET_TITLE, limit: 5 }),
    });
    const restPayload = (await restRes.json()) as { count: number; records: SmartSheetRecord[] };
    expect(restPayload.count).toBe(mcpPayload.data.count);
    expect(restPayload.records).toEqual(mcpPayload.data.records);

    const denied = await mcp(base, readerToken, {
      method: "tools/call",
      params: {
        name: "app-smartsheet",
        arguments: {
          action: "upsert_record",
          doc_id: DOC_ID,
          payload: {
            sheet_title: SHEET_TITLE,
            values: { 标题: "越权" },
            idempotency_key: "idem_mcp_denied",
          },
        },
      },
    });
    // 工具存在但调用方无 scope：返回结构化拒绝并写审计，不再伪装成未知工具
    expect(denied.result?.isError).toBe(true);
    const deniedPayload = JSON.parse(denied.result!.content![0]!.text) as { code: string };
    expect(deniedPayload.code).toBe("FORBIDDEN_SCOPE");
    expect(fake.upsertAttempts).toBe(0);

    const audit = await listAudit(base, token);
    expect(
      audit.some(
        (item) =>
          item.action === "APP_SMARTSHEET_UPSERT_RECORD" &&
          item.caller === reader.id &&
          item.decision === "DENY",
      ),
    ).toBe(true);
  });

  test("未注入 SmartSheetClient 时返回 503 SMARTSHEET_UNAVAILABLE", async () => {
    const { base, token } = await setup(createUnavailableSmartSheetClient());

    const res = await fetch(`${base}/v1/smartsheet/query`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({ doc_id: DOC_ID, sheet_title: SHEET_TITLE }),
    });
    expect(res.status).toBe(503);
    expect(((await res.json()) as { code: string }).code).toBe("SMARTSHEET_UNAVAILABLE");
  });

  test("doc_url 自动路由到 robot-plane 智能表格客户端", async () => {
    const appSheet = new FakeSmartSheetClient();
    const robotSheet = new FakeSmartSheetClient();
    const { base, token } = await setup(appSheet, {}, robotSheet);

    const res = await fetch(`${base}/v1/smartsheet/query`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({
        doc_url: `https://doc.weixin.qq.com/smartsheet/${DOC_ID}?scode=x`,
        sheet_title: SHEET_TITLE,
      }),
    });

    expect(res.status).toBe(200);
    const body = (await res.json()) as { plane: string; doc_id: string; doc_url: string };
    expect(body).toMatchObject({
      plane: "robot",
      doc_id: DOC_ID,
      doc_url: `https://doc.weixin.qq.com/smartsheet/${DOC_ID}?scode=x`,
    });
    expect(appSheet.queries).toHaveLength(0);
    expect(robotSheet.queries).toHaveLength(1);
    expect(robotSheet.queries[0]).toMatchObject({
      docId: DOC_ID,
      docUrl: `https://doc.weixin.qq.com/smartsheet/${DOC_ID}?scode=x`,
      sheetTitle: SHEET_TITLE,
    });
  });

  test("结构化操作走 /v1/smartsheet/op，按 scope 校验并记录审计", async () => {
    const appSheet = new FakeSmartSheetClient();
    const robotSheet = new FakeSmartSheetClient();
    const { base, token, readerToken } = await setup(appSheet, {}, robotSheet);
    const docUrl = `https://doc.weixin.qq.com/smartsheet/${DOC_ID}`;

    const res = await fetch(`${base}/v1/smartsheet/op`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({
        operation: "views_list",
        doc_url: docUrl,
        sheet_title: SHEET_TITLE,
        limit: 20,
      }),
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as { operation: string; plane: string; doc_id: string };
    expect(body).toMatchObject({ operation: "views_list", plane: "robot", doc_id: DOC_ID });
    expect(robotSheet.invokes).toHaveLength(1);
    expect(robotSheet.invokes[0]).toMatchObject({
      operation: "views_list",
      input: { docId: DOC_ID, docUrl, args: { sheet_title: SHEET_TITLE, limit: 20 } },
    });
    expect(appSheet.invokes).toHaveLength(0);

    const audit = await listAudit(base, token);
    expect(
      audit.some((item) => item.action === "SMARTSHEET_VIEWS_LIST" && item.result === "SUCCESS"),
    ).toBe(true);

    const denied = await fetch(`${base}/v1/smartsheet/op`, {
      method: "POST",
      headers: auth(readerToken),
      body: JSON.stringify({ operation: "sheets_delete", doc_url: docUrl, sheet_title: SHEET_TITLE }),
    });
    expect(denied.status).toBe(403);
    expect(((await denied.json()) as { code: string }).code).toBe("FORBIDDEN_SCOPE");
    expect(robotSheet.invokes).toHaveLength(1);

    const writerTools = (await mcp(base, token, { method: "tools/list" })).result!.tools!.map(
      (tool) => tool.name,
    );
    expect(writerTools).toContain("bot-smartsheet");
    const readerTools = (await mcp(base, readerToken, { method: "tools/list" })).result!.tools!.map(
      (tool) => tool.name,
    );
    expect(readerTools).toContain("bot-smartsheet");

    const called = await mcp(base, token, {
      method: "tools/call",
      params: {
        name: "bot-smartsheet",
        arguments: {
          action: "op",
          doc_url: docUrl,
          payload: { operation: "views_list", sheet_title: SHEET_TITLE },
        },
      },
    });
    expect(called.result?.isError).toBeUndefined();
    expect(robotSheet.invokes).toHaveLength(2);
  });
});
