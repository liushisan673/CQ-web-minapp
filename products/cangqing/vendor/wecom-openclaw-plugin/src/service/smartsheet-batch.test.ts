import { afterEach, describe, expect, test } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { ServiceError } from "./errors.js";
import { InboundIngestor } from "./inbound.js";
import { createRestServer } from "./rest.js";
import type {
  SmartSheetClient,
  SmartSheetQueryInput,
  SmartSheetRecord,
  SmartSheetUpsertInput,
} from "./smartsheet.js";
import { Store } from "./store.js";
import { createTools, PENDING_ACTION_TTL_MS } from "./tools.js";
import { signToken } from "./token.js";
import type { WeComClient } from "./wecom-client.js";

const DOC_ID = "s3_docid12345678";
const SHEET_TITLE = "报销记录";

const writer = {
  id: "ai-platform",
  secret: "0123456789abcdef0123456789abcdef",
  scopes: ["smartsheet.read", "smartsheet.write", "admin.manage", "audit.read"],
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

class FakeBatchClient implements SmartSheetClient {
  attempts = 0;
  upserts: SmartSheetUpsertInput[] = [];
  records = new Map<string, SmartSheetRecord>();
  /** 第 N 次调用失败（从 1 开始），用于验证中途失败停止后续条目 */
  failAtAttempt: number | null = null;
  deletedIds: string[] = [];
  deleteCalls = 0;
  deleteFail = false;
  private seq = 0;

  async queryRecords(input: SmartSheetQueryInput) {
    return { records: [...this.records.values()].slice(0, input.limit), nextCursor: null };
  }

  async getRecord(input: { docId: string; sheetTitle: string; recordId: string }) {
    return this.records.get(input.recordId) ?? null;
  }

  async upsertRecord(input: SmartSheetUpsertInput) {
    this.attempts += 1;
    if (this.failAtAttempt !== null && this.attempts === this.failAtAttempt) {
      throw new ServiceError("WECOM_API_ERROR", "上游写入失败");
    }
    this.upserts.push(input);
    this.seq += 1;
    const recordId = input.recordId ?? `rec_${this.seq}`;
    this.records.set(recordId, { record_id: recordId, values: input.values });
    return { recordId, created: !input.recordId };
  }

  async deleteRecords(input: { docId: string; sheetTitle: string; recordIds: string[] }) {
    this.deleteCalls += 1;
    if (this.deleteFail) {
      throw new ServiceError("WECOM_API_ERROR", "补偿删除失败");
    }
    for (const id of input.recordIds) {
      this.deletedIds.push(id);
      this.records.delete(id);
    }
    return { deleted: input.recordIds.length };
  }
}

const closers: (() => Promise<void>)[] = [];
afterEach(async () => {
  await Promise.all(closers.splice(0).map((close) => close()));
});

async function setup(robotSheet?: SmartSheetClient) {
  const config = makeConfig();
  const store = new Store(openDatabase(":memory:"));
  const ingestor = new InboundIngestor(config, store);
  const fake = new FakeBatchClient();
  const wecom = { sendMessage: async () => ({ chunks: 1 }) } as unknown as WeComClient;
  const tools = createTools({
    config,
    store,
    client: wecom,
    smartSheet: fake,
    robotSmartSheet: robotSheet,
  });
  const server = createRestServer({
    config,
    store,
    ingestor,
    tools,
    client: wecom,
    smartSheet: fake,
    robotSmartSheet: robotSheet,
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
    fake,
    token: signToken(writer, { ttlSeconds: 300 }),
    readerToken: signToken(reader, { ttlSeconds: 300 }),
  };
}

function auth(token: string) {
  return { authorization: `Bearer ${token}`, "content-type": "application/json" };
}

type BatchBody = {
  doc_id?: string;
  sheet_title?: string;
  items?: unknown;
  idempotency_key?: string;
};

function batchPayload(overrides: Partial<BatchBody> = {}): BatchBody {
  return {
    doc_id: DOC_ID,
    sheet_title: SHEET_TITLE,
    items: [
      { values: { 标题: "差旅 A", 金额: 100 } },
      { record_id: "rec_existing", values: { 状态: "已审" } },
    ],
    idempotency_key: "idem_batch_1",
    ...overrides,
  };
}

async function createBatch(base: string, token: string, body: BatchBody) {
  return fetch(`${base}/v1/smartsheet/batch-upsert`, {
    method: "POST",
    headers: auth(token),
    body: JSON.stringify(body),
  });
}

type ConfirmationDetails = {
  action_id: string;
  status: string;
  expires_at: string;
  confirm_endpoint: string;
};

async function createPending(base: string, token: string, body: BatchBody): Promise<ConfirmationDetails> {
  const res = await createBatch(base, token, body);
  expect(res.status).toBe(409);
  const parsed = (await res.json()) as { code: string; details: ConfirmationDetails };
  expect(parsed.code).toBe("CONFIRMATION_REQUIRED");
  return parsed.details;
}

async function confirm(base: string, token: string, actionId: string) {
  return fetch(`${base}/v1/actions/${actionId}/confirm`, {
    method: "POST",
    headers: auth(token),
  });
}

async function getAction(base: string, token: string, actionId: string) {
  return fetch(`${base}/v1/actions/${actionId}`, { headers: auth(token) });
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
  const res = await fetch(`${base}/v1/audit?limit=100`, {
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

describe("smartsheet batch upsert with confirmation", () => {
  test("创建待确认操作时不执行任何写入，并返回确认所需信息", async () => {
    const { base, token, fake } = await setup();

    const details = await createPending(base, token, batchPayload());
    expect(details.status).toBe("PENDING");
    expect(details.action_id).toMatch(/^act_/);
    expect(details.confirm_endpoint).toBe(`/v1/actions/${details.action_id}/confirm`);
    const expiresIn = Date.parse(details.expires_at) - Date.now();
    expect(expiresIn).toBeGreaterThan(PENDING_ACTION_TTL_MS - 5000);
    expect(expiresIn).toBeLessThanOrEqual(PENDING_ACTION_TTL_MS);
    expect(fake.attempts).toBe(0);

    const audit = await listAudit(base, token);
    const row = audit.find((item) => item.action === "SMARTSHEET_BATCH_UPSERT" && item.decision === "PENDING");
    expect(row).toBeTruthy();
    expect(row!.result).toBe("SUCCESS");
    expect(row!.detail).toContain(details.action_id);
    expect(row!.detail).toContain("items");
    expect(row!.resource).toContain("****");
    expect(JSON.stringify(row)).not.toContain(DOC_ID);
  });

  test("同一幂等键重复创建返回同一个 action_id，仍然不执行", async () => {
    const { base, token, fake } = await setup();

    const first = await createPending(base, token, batchPayload());
    const second = await createPending(base, token, batchPayload());
    expect(second.action_id).toBe(first.action_id);
    expect(fake.attempts).toBe(0);

    const third = await createBatch(
      base,
      token,
      batchPayload({ items: [{ values: { 标题: "换了内容" } }] }),
    );
    expect(third.status).toBe(409);
    expect(((await third.json()) as { code: string }).code).toBe("IDEMPOTENCY_CONFLICT");
    expect(fake.attempts).toBe(0);
  });

  test("确认后逐条写入、状态可查，再次确认不产生额外写入", async () => {
    const { base, token, fake } = await setup();
    const details = await createPending(base, token, batchPayload());

    const res = await confirm(base, token, details.action_id);
    expect(res.status).toBe(200);
    const body = (await res.json()) as {
      action_id: string;
      status: string;
      applied: number;
      results: { record_id: string; created: boolean }[];
    };
    expect(body.action_id).toBe(details.action_id);
    expect(body.status).toBe("SUCCEEDED");
    expect(body.applied).toBe(2);
    expect(body.results).toHaveLength(2);
    expect(body.results[0]!.created).toBe(true);
    expect(body.results[1]!.record_id).toBe("rec_existing");
    expect(fake.attempts).toBe(2);
    expect(fake.upserts.map((item) => item.values)).toEqual([
      { 标题: "差旅 A", 金额: 100 },
      { 状态: "已审" },
    ]);

    const statusRes = await getAction(base, token, details.action_id);
    expect(statusRes.status).toBe(200);
    const view = (await statusRes.json()) as Record<string, unknown>;
    expect(view.status).toBe("SUCCEEDED");
    expect(view.action).toBe("SMARTSHEET_BATCH_UPSERT");
    expect(view.confirmed_by).toBe(writer.id);
    expect(view.confirmed_at).toBeTruthy();
    expect(view.error_code).toBeNull();
    expect(view.result).toMatchObject({ applied: 2 });
    // payload 与幂等键不得对外返回
    expect(view).not.toHaveProperty("payload");
    const raw = JSON.stringify(view);
    expect(raw).not.toContain("idem_batch_1");
    expect(raw).not.toContain(DOC_ID);

    const again = await confirm(base, token, details.action_id);
    expect(again.status).toBe(200);
    expect(((await again.json()) as { applied: number }).applied).toBe(2);
    expect(fake.attempts).toBe(2);

    const repeatCreate = await createBatch(base, token, batchPayload());
    expect(repeatCreate.status).toBe(200);
    expect(((await repeatCreate.json()) as { action_id: string }).action_id).toBe(details.action_id);
    expect(fake.attempts).toBe(2);

    const audit = await listAudit(base, token);
    const replay = audit.find(
      (item) => item.action === "ACTION_CONFIRM" && item.detail?.includes("idempotent_replay"),
    );
    expect(replay).toBeTruthy();
    const confirmed = audit.find(
      (item) => item.action === "ACTION_CONFIRM" && item.result === "SUCCESS" && item.detail?.includes(writer.id),
    );
    expect(confirmed).toBeTruthy();
  });

  test("超过有效期后确认被拒绝且不执行，状态为 EXPIRED", async () => {
    const { base, token, store, fake } = await setup();
    const details = await createPending(base, token, batchPayload());

    // 用未来时间触发惰性过期
    const future = new Date(Date.parse(details.expires_at) + 1000).toISOString();
    expect(store.expirePendingActions(future)).toBe(1);

    const res = await confirm(base, token, details.action_id);
    expect(res.status).toBe(400);
    const body = (await res.json()) as { code: string; message: string };
    expect(body.code).toBe("INVALID_REQUEST");
    expect(body.message).toContain("已过期");
    expect(fake.attempts).toBe(0);

    const view = (await (await getAction(base, token, details.action_id)).json()) as { status: string };
    expect(view.status).toBe("EXPIRED");
  });

  test("无 admin.manage 的调用方确认返回 403 并留下 DENY 审计", async () => {
    const { base, token, readerToken, fake } = await setup();
    const details = await createPending(base, token, batchPayload());

    const res = await confirm(base, readerToken, details.action_id);
    expect(res.status).toBe(403);
    expect(((await res.json()) as { code: string }).code).toBe("FORBIDDEN_SCOPE");
    expect(fake.attempts).toBe(0);

    const audit = await listAudit(base, token);
    const denied = audit.filter((item) => item.action === "ACTION_CONFIRM" && item.decision === "DENY");
    expect(denied.some((item) => item.caller === reader.id)).toBe(true);
    expect(denied.every((item) => item.error_code === "FORBIDDEN_SCOPE")).toBe(true);
  });

  test("无 smartsheet.write 的调用方创建待确认操作返回 403 并留下 DENY 审计", async () => {
    const { base, readerToken, fake } = await setup();

    const res = await createBatch(base, readerToken, batchPayload());
    expect(res.status).toBe(403);
    expect(((await res.json()) as { code: string }).code).toBe("FORBIDDEN_SCOPE");
    expect(fake.attempts).toBe(0);

    const audit = await listAudit(base, readerToken);
    const denied = audit.filter(
      (item) => item.action === "SMARTSHEET_BATCH_UPSERT" && item.decision === "DENY",
    );
    expect(denied.some((item) => item.caller === reader.id)).toBe(true);
    expect(denied.every((item) => item.error_code === "FORBIDDEN_SCOPE")).toBe(true);
  });

  test("items 为空或超过 100 条返回 400，不创建待确认操作", async () => {
    const { base, token, fake } = await setup();

    const empty = await createBatch(base, token, batchPayload({ items: [] }));
    expect(empty.status).toBe(400);
    expect(((await empty.json()) as { code: string }).code).toBe("INVALID_REQUEST");

    const tooMany = await createBatch(
      base,
      token,
      batchPayload({
        idempotency_key: "idem_batch_many",
        items: Array.from({ length: 101 }, (_, index) => ({ values: { 序号: index } })),
      }),
    );
    expect(tooMany.status).toBe(400);
    expect(((await tooMany.json()) as { code: string }).code).toBe("INVALID_REQUEST");
    expect(fake.attempts).toBe(0);
  });

  test("执行中途失败时停止后续条目，action 标记 FAILED 并记录已完成条数", async () => {
    const { base, token, store, fake } = await setup();
    fake.failAtAttempt = 2;
    const details = await createPending(
      base,
      token,
      batchPayload({
        idempotency_key: "idem_batch_partial",
        items: [
          { values: { 标题: "第 1 条" } },
          { values: { 标题: "第 2 条" } },
          { values: { 标题: "第 3 条" } },
        ],
      }),
    );

    const res = await confirm(base, token, details.action_id);
    expect(res.status).toBe(502);
    const body = (await res.json()) as {
      code: string;
      details: { applied: number; rolled_back: number; rollback_failed: number };
    };
    expect(body.code).toBe("WECOM_API_ERROR");
    expect(body.details.applied).toBe(1);
    expect(body.details.rolled_back).toBe(1);
    expect(body.details.rollback_failed).toBe(0);
    expect(fake.attempts).toBe(2);
    // 已新增的记录被补偿删除
    expect(fake.deletedIds).toEqual(["rec_1"]);

    const row = store.getPendingAction(details.action_id);
    expect(row?.status).toBe("FAILED");
    expect(row?.error_code).toBe("WECOM_API_ERROR");
    const stored = JSON.parse(row!.result!) as {
      applied: number;
      results: unknown[];
      rolled_back: number;
      rollback_failed: number;
    };
    expect(stored.applied).toBe(1);
    expect(stored.results).toHaveLength(1);
    expect(stored.rolled_back).toBe(1);
    expect(stored.rollback_failed).toBe(0);

    const view = (await (await getAction(base, token, details.action_id)).json()) as {
      status: string;
      error_code: string;
      result: { applied: number };
    };
    expect(view.status).toBe("FAILED");
    expect(view.error_code).toBe("WECOM_API_ERROR");
    expect(view.result.applied).toBe(1);

    const retry = await confirm(base, token, details.action_id);
    expect(retry.status).toBe(400);
    expect(fake.attempts).toBe(2);
  });

  test("补偿删除失败时如实标记 rollback_failed，不掩盖原始错误", async () => {
    const { base, token, store, fake } = await setup();
    fake.failAtAttempt = 2;
    fake.deleteFail = true;
    const details = await createPending(
      base,
      token,
      batchPayload({
        idempotency_key: "idem_batch_rollback_fail",
        items: [{ values: { 标题: "第 1 条" } }, { values: { 标题: "第 2 条" } }],
      }),
    );

    const res = await confirm(base, token, details.action_id);
    expect(res.status).toBe(502);
    const body = (await res.json()) as {
      code: string;
      message: string;
      details: { rolled_back: number; rollback_failed: number };
    };
    expect(body.code).toBe("WECOM_API_ERROR");
    expect(body.details.rolled_back).toBe(0);
    expect(body.details.rollback_failed).toBe(1);
    expect(body.message).toContain("回滚失败");

    const row = store.getPendingAction(details.action_id);
    expect(row?.status).toBe("FAILED");
    expect((JSON.parse(row!.result!) as { rollback_failed: number }).rollback_failed).toBe(1);
  });

  test("MCP 返回 CONFIRMATION_REQUIRED 且文本带 action_id；无写权限时不暴露工具", async () => {
    const { base, token, readerToken, fake } = await setup();

    const writerList = await mcp(base, token, { method: "tools/list" });
    expect(writerList.result!.tools!.map((tool) => tool.name)).toContain("app-smartsheet");

    const readerList = await mcp(base, readerToken, { method: "tools/list" });
    expect(readerList.result!.tools!.map((tool) => tool.name)).toContain("app-smartsheet");

    const called = await mcp(base, token, {
      method: "tools/call",
      params: {
        name: "app-smartsheet",
        arguments: { action: "batch_upsert", doc_id: DOC_ID, payload: batchPayload() },
      },
    });
    expect(called.result?.isError).toBe(true);
    const text = called.result!.content![0]!.text;
    const payload = JSON.parse(text) as {
      code: string;
      details: { action_id: string; expires_at: string; confirm_endpoint: string };
    };
    expect(payload.code).toBe("CONFIRMATION_REQUIRED");
    expect(payload.details.action_id).toMatch(/^act_/);
    expect(payload.details.expires_at).toBeTruthy();
    expect(text).toContain(payload.details.action_id);
    expect(fake.attempts).toBe(0);

    const denied = await mcp(base, readerToken, {
      method: "tools/call",
      params: {
        name: "app-smartsheet",
        arguments: { action: "batch_upsert", doc_id: DOC_ID, payload: batchPayload() },
      },
    });
    expect(denied.result?.isError).toBe(true);
    expect((JSON.parse(denied.result!.content![0]!.text) as { code: string }).code).toBe("FORBIDDEN_SCOPE");
    expect(fake.attempts).toBe(0);
  });

  test("batch-upsert 支持 doc_url，确认后走 robot-plane 客户端", async () => {
    const robotSheet = new FakeBatchClient();
    const { base, token, fake } = await setup(robotSheet);

    const created = await fetch(`${base}/v1/smartsheet/batch-upsert`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({
        doc_url: `https://doc.weixin.qq.com/smartsheet/${DOC_ID}?scode=x`,
        sheet_title: SHEET_TITLE,
        items: [{ values: { 标题: "robot 写入" } }],
        idempotency_key: "idem_batch_url",
      }),
    });
    expect(created.status).toBe(409);
    const pending = (await created.json()) as {
      code: string;
      details: { action_id: string };
    };
    expect(pending.code).toBe("CONFIRMATION_REQUIRED");
    expect(fake.attempts).toBe(0);

    const confirmed = await fetch(`${base}/v1/actions/${pending.details.action_id}/confirm`, {
      method: "POST",
      headers: auth(token),
    });
    expect(confirmed.status).toBe(200);
    expect(robotSheet.upserts).toHaveLength(1);
    expect(robotSheet.upserts[0]).toMatchObject({
      docId: DOC_ID,
      docUrl: `https://doc.weixin.qq.com/smartsheet/${DOC_ID}?scode=x`,
      sheetTitle: SHEET_TITLE,
      values: { 标题: "robot 写入" },
    });
    expect(fake.attempts).toBe(0);
  });
});
