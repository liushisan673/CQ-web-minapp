import { afterEach, describe, expect, test } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { ServiceError } from "./errors.js";
import { InboundIngestor } from "./inbound.js";
import { createRestServer } from "./rest.js";
import { Store } from "./store.js";
import { createTools } from "./tools.js";
import { signToken } from "./token.js";
import type { WeComClient } from "./wecom-client.js";

const pusher = {
  id: "notify-service",
  secret: "0123456789abcdef0123456789abcdef",
  scopes: ["message.push", "admin.manage", "audit.read"],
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
    callers: [pusher, reader],
    mcpStdioCaller: "local",
  };
}

type SendParams = { toUser?: string; chatId?: string; text: string; markdown?: boolean };
type PushParams = {
  users?: string[];
  departments?: string[];
  tags?: string[];
  text: string;
  markdown?: boolean;
};

class FakeWeComClient {
  sends: SendParams[] = [];
  pushes: PushParams[] = [];
  /** 第 N 次群聊发送失败（从 0 开始） */
  failChatIndex: number | null = null;
  failPush = false;

  async sendMessage(params: SendParams) {
    if (params.chatId && this.failChatIndex !== null && this.sends.length === this.failChatIndex) {
      throw new ServiceError("WECOM_API_ERROR", "群聊发送失败");
    }
    this.sends.push(params);
    return { chunks: 1 };
  }

  async pushMessage(params: PushParams) {
    if (this.failPush) throw new ServiceError("WECOM_API_ERROR", "群发失败");
    this.pushes.push(params);
    return { chunks: 1 };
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
  const fake = new FakeWeComClient();
  const client = fake as unknown as WeComClient;
  const tools = createTools({ config, store, client });
  const server = createRestServer({ config, store, ingestor, tools, client });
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
    token: signToken(pusher, { ttlSeconds: 300 }),
    readerToken: signToken(reader, { ttlSeconds: 300 }),
  };
}

function auth(token: string) {
  return { authorization: `Bearer ${token}`, "content-type": "application/json" };
}

type PushBody = {
  users?: string[];
  departments?: string[];
  tags?: string[];
  chat_ids?: string[];
  text?: string;
  markdown?: boolean;
  idempotency_key?: string;
};

function pushPayload(overrides: Partial<PushBody> = {}): PushBody {
  return {
    users: ["zhangsan", "lisi"],
    departments: ["1"],
    chat_ids: ["chat_abcdef123456"],
    text: "本周报销截止周五",
    idempotency_key: "idem_push_1",
    ...overrides,
  };
}

async function createPush(base: string, token: string, body: PushBody) {
  return fetch(`${base}/v1/messages/push`, {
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

async function createPending(base: string, token: string, body: PushBody): Promise<ConfirmationDetails> {
  const res = await createPush(base, token, body);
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

describe("message push with confirmation", () => {
  test("创建待确认操作时不发送任何消息，审计只落接收方数量", async () => {
    const { base, token, fake } = await setup();

    const details = await createPending(base, token, pushPayload());
    expect(details.status).toBe("PENDING");
    expect(details.action_id).toMatch(/^act_/);
    expect(fake.sends).toHaveLength(0);
    expect(fake.pushes).toHaveLength(0);

    const audit = await listAudit(base, token);
    const row = audit.find((item) => item.action === "MESSAGE_PUSH" && item.decision === "PENDING");
    expect(row).toBeTruthy();
    expect(row!.detail).toContain(details.action_id);
    expect(row!.detail).toContain('"users":2');
    expect(row!.detail).not.toContain("zhangsan");
    expect(row!.detail).not.toContain("chat_abcdef123456");
  });

  test("同一幂等键返回同一 action_id，仍不发送；同键不同参 409", async () => {
    const { base, token, fake } = await setup();

    const first = await createPending(base, token, pushPayload());
    const second = await createPending(base, token, pushPayload());
    expect(second.action_id).toBe(first.action_id);
    expect(fake.sends).toHaveLength(0);
    expect(fake.pushes).toHaveLength(0);

    const conflict = await createPush(
      base,
      token,
      pushPayload({ idempotency_key: "idem_push_1", text: "换了内容" }),
    );
    expect(conflict.status).toBe(409);
    expect(((await conflict.json()) as { code: string }).code).toBe("IDEMPOTENCY_CONFLICT");
  });

  test("确认后逐个群聊与聚合群发，状态可查，再次确认不重复发送", async () => {
    const { base, token, fake } = await setup();
    const details = await createPending(base, token, pushPayload());

    const res = await confirm(base, token, details.action_id);
    expect(res.status).toBe(200);
    const body = (await res.json()) as {
      action_id: string;
      status: string;
      applied: number;
      delivered: { users: number; departments: number; tags: number; chats: number };
      results: { target: string; chunks: number }[];
    };
    expect(body.action_id).toBe(details.action_id);
    expect(body.status).toBe("SUCCEEDED");
    expect(body.applied).toBe(2);
    expect(body.delivered).toEqual({ users: 2, departments: 1, tags: 0, chats: 1 });
    expect(body.results.map((item) => item.target)).toEqual(["chat:chat****3456", "broadcast"]);

    expect(fake.sends).toHaveLength(1);
    expect(fake.sends[0]).toMatchObject({ chatId: "chat_abcdef123456", text: "本周报销截止周五" });
    expect(fake.pushes).toHaveLength(1);
    expect(fake.pushes[0]).toMatchObject({ users: ["zhangsan", "lisi"], departments: ["1"] });

    const view = (await (await getAction(base, token, details.action_id)).json()) as Record<string, unknown>;
    expect(view.status).toBe("SUCCEEDED");
    expect(view.action).toBe("MESSAGE_PUSH");
    expect(view.confirmed_by).toBe(pusher.id);
    expect(view.result).toMatchObject({ applied: 2 });
    expect(view).not.toHaveProperty("payload");
    const raw = JSON.stringify(view);
    expect(raw).not.toContain("idem_push_1");
    expect(raw).not.toContain("zhangsan");

    const again = await confirm(base, token, details.action_id);
    expect(again.status).toBe(200);
    expect(((await again.json()) as { applied: number }).applied).toBe(2);
    expect(fake.sends).toHaveLength(1);
    expect(fake.pushes).toHaveLength(1);

    const replay = await createPush(base, token, pushPayload());
    expect(replay.status).toBe(200);
    expect(((await replay.json()) as { action_id: string }).action_id).toBe(details.action_id);
    expect(fake.sends).toHaveLength(1);
    expect(fake.pushes).toHaveLength(1);

    const audit = await listAudit(base, token);
    const confirmed = audit.find(
      (item) => item.action === "ACTION_CONFIRM" && item.result === "SUCCESS" && item.detail?.includes(pusher.id),
    );
    expect(confirmed).toBeTruthy();
    expect(
      audit.some((item) => item.action === "ACTION_CONFIRM" && item.detail?.includes("idempotent_replay")),
    ).toBe(true);
  });

  test("群聊中途失败时停止后续发送，action 标记 FAILED", async () => {
    const { base, token, store, fake } = await setup();
    fake.failChatIndex = 1;
    const details = await createPending(
      base,
      token,
      pushPayload({
        idempotency_key: "idem_push_partial",
        users: [],
        departments: [],
        tags: [],
        chat_ids: ["chat_1_abcdefgh", "chat_2_abcdefgh", "chat_3_abcdefgh"],
      }),
    );

    const res = await confirm(base, token, details.action_id);
    expect(res.status).toBe(502);
    const body = (await res.json()) as { code: string; details: { applied: number; failed_target: string } };
    expect(body.code).toBe("WECOM_API_ERROR");
    expect(body.details.applied).toBe(1);
    expect(body.details.failed_target).toBe("chat:chat****efgh");
    expect(fake.sends).toHaveLength(1);

    const row = store.getPendingAction(details.action_id);
    expect(row?.status).toBe("FAILED");
    expect(row?.error_code).toBe("WECOM_API_ERROR");
    const stored = JSON.parse(row!.result!) as { applied: number; failed_target: string };
    expect(stored.applied).toBe(1);
    expect(stored.failed_target).toBe("chat:chat****efgh");

    const retry = await confirm(base, token, details.action_id);
    expect(retry.status).toBe(400);
    expect(fake.sends).toHaveLength(1);
  });

  test("超过有效期后确认被拒绝且不发送", async () => {
    const { base, token, store, fake } = await setup();
    const details = await createPending(base, token, pushPayload());

    const future = new Date(Date.parse(details.expires_at) + 1000).toISOString();
    expect(store.expirePendingActions(future)).toBe(1);

    const res = await confirm(base, token, details.action_id);
    expect(res.status).toBe(400);
    expect(((await res.json()) as { message: string }).message).toContain("已过期");
    expect(fake.sends).toHaveLength(0);
    expect(fake.pushes).toHaveLength(0);
  });

  test("无 message.push 的调用方创建返回 403 并写 DENY 审计", async () => {
    const { base, readerToken, fake } = await setup();

    const res = await createPush(base, readerToken, pushPayload());
    expect(res.status).toBe(403);
    expect(((await res.json()) as { code: string }).code).toBe("FORBIDDEN_SCOPE");
    expect(fake.sends).toHaveLength(0);

    const audit = await listAudit(base, readerToken);
    const denied = audit.filter((item) => item.action === "MESSAGE_PUSH" && item.decision === "DENY");
    expect(denied.some((item) => item.caller === reader.id)).toBe(true);
    expect(denied.every((item) => item.error_code === "FORBIDDEN_SCOPE")).toBe(true);
  });

  test("无 admin.manage 的调用方确认返回 403", async () => {
    const { base, token, readerToken, fake } = await setup();
    const details = await createPending(base, token, pushPayload());

    const res = await confirm(base, readerToken, details.action_id);
    expect(res.status).toBe(403);
    expect(fake.sends).toHaveLength(0);

    const audit = await listAudit(base, token);
    const denied = audit.filter((item) => item.action === "ACTION_CONFIRM" && item.decision === "DENY");
    expect(denied.some((item) => item.caller === reader.id)).toBe(true);
  });

  test("接收方为空、超限或文本超长返回 400，不创建待确认操作", async () => {
    const { base, token, fake } = await setup();

    const noTarget = await createPush(base, token, pushPayload({ users: [], departments: [], tags: [], chat_ids: [] }));
    expect(noTarget.status).toBe(400);

    const tooManyUsers = await createPush(
      base,
      token,
      pushPayload({
        idempotency_key: "idem_push_many",
        users: Array.from({ length: 101 }, (_, index) => `user_${index}`),
      }),
    );
    expect(tooManyUsers.status).toBe(400);

    const bigText = await createPush(
      base,
      token,
      pushPayload({ idempotency_key: "idem_push_bigtext", text: "a".repeat(9000) }),
    );
    expect(bigText.status).toBe(400);

    expect(fake.sends).toHaveLength(0);
    expect(fake.pushes).toHaveLength(0);
  });

  test("MCP 返回 CONFIRMATION_REQUIRED 且文本带 action_id；无权限时调用被拒绝", async () => {
    const { base, token, readerToken, fake } = await setup();

    const tools = await mcp(base, token, { method: "tools/list" });
    expect(tools.result!.tools!.map((tool) => tool.name)).toContain("app-message");

    // 聚合工具本身对任意已认证调用方可见，权限在 action 内按 scope 校验
    const readerTools = await mcp(base, readerToken, { method: "tools/list" });
    expect(readerTools.result!.tools!.map((tool) => tool.name)).toContain("app-message");

    const called = await mcp(base, token, {
      method: "tools/call",
      params: {
        name: "app-message",
        arguments: { action: "push", payload: pushPayload() },
      },
    });
    expect(called.result?.isError).toBe(true);
    const text = called.result!.content![0]!.text;
    const parsed = JSON.parse(text) as {
      code: string;
      details: { action_id: string; expires_at: string; confirm_endpoint: string };
    };
    expect(parsed.code).toBe("CONFIRMATION_REQUIRED");
    expect(parsed.details.action_id).toMatch(/^act_/);
    expect(parsed.details.expires_at).toBeTruthy();
    expect(text).toContain(parsed.details.action_id);
    expect(fake.sends).toHaveLength(0);

    const denied = await mcp(base, readerToken, {
      method: "tools/call",
      params: {
        name: "app-message",
        arguments: { action: "push", payload: pushPayload() },
      },
    });
    expect(denied.result?.isError).toBe(true);
    expect((JSON.parse(denied.result!.content![0]!.text) as { code: string }).code).toBe("FORBIDDEN_SCOPE");
  });
});
