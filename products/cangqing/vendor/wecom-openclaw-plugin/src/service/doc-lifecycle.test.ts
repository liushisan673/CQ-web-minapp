import { afterEach, describe, expect, test } from "vitest";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import type {
  DocClient,
  DocCreateInput,
  DocCreateResult,
  DocEditInput,
  DocEditResult,
  DocReadInput,
  DocReadResult,
  DocSearchInput,
  DocSearchResult,
  DocShareInput,
  DocShareResult,
} from "./doc.js";
import { InboundIngestor } from "./inbound.js";
import { createRestServer } from "./rest.js";
import { Store } from "./store.js";
import { createTools } from "./tools.js";
import { signToken } from "./token.js";
import type { WeComClient } from "./wecom-client.js";

const reader = {
  id: "doc-writer",
  secret: "0123456789abcdef0123456789abcdef",
  scopes: [
    "doc.read",
    "doc.write",
    "message.send",
    "directory.read",
    "admin.manage",
    "action.read",
    "audit.read",
  ],
};
const other = {
  id: "doc-viewer",
  secret: "fedcba9876543210fedcba9876543210",
  scopes: ["doc.read", "audit.read"],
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
    callers: [reader, other],
    mcpStdioCaller: "local",
  };
}

class FakeDocClient implements DocClient {
  readCalls: DocReadInput[] = [];
  createCalls: DocCreateInput[] = [];
  editCalls: DocEditInput[] = [];
  shareCalls: DocShareInput[] = [];
  searchCalls: DocSearchInput[] = [];

  async readDoc(input: DocReadInput): Promise<DocReadResult> {
    this.readCalls.push(input);
    return {
      docId: input.docId,
      title: "智能文档",
      content: "# 标题\n正文",
      contentType: "markdown",
      pageId: "page_1",
      pages: [{ pageId: "page_1", title: "首页" }],
      url: "https://doc.weixin.qq.com/smartpage/a1_demo",
    };
  }

  async createDoc(input: DocCreateInput): Promise<DocCreateResult> {
    this.createCalls.push(input);
    return {
      docId: "a1_created",
      title: input.name,
      url: "https://doc.weixin.qq.com/smartpage/a1_created",
      pageId: "page_1",
      pages: [{ pageId: "page_1", title: "首页" }],
    };
  }

  async editDoc(input: DocEditInput): Promise<DocEditResult> {
    this.editCalls.push(input);
    return {
      docId: input.docId,
      updated: true,
      operation: input.operation,
      ...(input.pageId ? { pageId: input.pageId } : {}),
    };
  }

  async shareDoc(input: DocShareInput): Promise<DocShareResult> {
    this.shareCalls.push(input);
    return { docId: input.docId, added: input.members.length };
  }

  async searchDocs(input: DocSearchInput): Promise<DocSearchResult> {
    this.searchCalls.push(input);
    return {
      items: [
        {
          docId: "a1_found",
          type: "smartpage",
          title: "周报",
          url: "https://doc.weixin.qq.com/smartpage/a1_found",
        },
      ],
    };
  }
}

const closers: (() => Promise<void>)[] = [];
afterEach(async () => {
  await Promise.all(closers.splice(0).map((close) => close()));
});

async function setup(doc: DocClient = new FakeDocClient()) {
  const config = makeConfig();
  const store = new Store(openDatabase(":memory:"));
  const ingestor = new InboundIngestor(config, store);
  const sent: { toUser?: string; chatId?: string; text: string }[] = [];
  const wecom = {
    sendMessage: async (input: { toUser?: string; chatId?: string; text: string }) => {
      sent.push(input);
      return { chunks: 1 };
    },
  } as unknown as WeComClient;
  const tools = createTools({ config, store, client: wecom, doc });
  const server = createRestServer({ config, store, ingestor, tools, client: wecom, doc });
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
    fake: doc as FakeDocClient,
    sent,
    token: signToken(reader, { ttlSeconds: 300 }),
    viewerToken: signToken(other, { ttlSeconds: 300 }),
  };
}

function auth(token: string) {
  return { authorization: `Bearer ${token}`, "content-type": "application/json" };
}

describe("document lifecycle", () => {
  test("链接解析返回 resource_key，并把链接写入本地索引", async () => {
    const { base, token, store } = await setup();
    const res = await fetch(`${base}/v1/resources/resolve`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({
        doc_url: "https://doc.weixin.qq.com/smartpage/a1_demo?scode=x",
      }),
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as {
      items: { resource_key: string; type: string; plane: string; doc_id: string }[];
    };
    expect(body.items[0]).toMatchObject({
      resource_key: "robot:smartpage:a1_demo",
      type: "smartpage",
      plane: "robot",
      doc_id: "a1_demo",
    });
    expect(store.getResourceRef("robot:smartpage:a1_demo")).toBeTruthy();
  });

  test("创建智能文档返回 doc_id/url/page_id/resource_key", async () => {
    const { base, token, fake, store } = await setup();
    const res = await fetch(`${base}/v1/docs/create`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({
        doc_type: "smartpage",
        name: "周报",
        content: "# 本周进展",
      }),
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as {
      doc_id: string;
      url: string;
      page_id: string;
      resource_key: string;
    };
    expect(body).toMatchObject({
      doc_id: "a1_created",
      url: "https://doc.weixin.qq.com/smartpage/a1_created",
      page_id: "page_1",
      resource_key: "robot:smartpage:a1_created",
    });
    expect(fake.createCalls[0]).toMatchObject({
      docType: "smartpage",
      name: "周报",
      content: "# 本周进展",
    });
    expect(store.getResourceRef("robot:smartpage:a1_created")).toBeTruthy();
  });

  test("按链接编辑智能文档，page_id 从 resource_ref 或入参获取", async () => {
    const { base, token, fake } = await setup();
    const res = await fetch(`${base}/v1/docs/edit`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({
        doc_url: "https://doc.weixin.qq.com/smartpage/a1_demo",
        target: "smartpage",
        operation: "append",
        page_id: "page_1",
        content: "补充内容",
      }),
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as { updated: boolean; resource_key: string };
    expect(body.updated).toBe(true);
    expect(body.resource_key).toBe("robot:smartpage:a1_demo");
    expect(fake.editCalls[0]).toMatchObject({
      docId: "a1_demo",
      target: "smartpage",
      operation: "append",
      pageId: "page_1",
      content: "补充内容",
    });
  });

  test("编辑缺少 page_id 时返回 400", async () => {
    const { base, token } = await setup();
    const res = await fetch(`${base}/v1/docs/edit`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({
        doc_url: "https://doc.weixin.qq.com/smartpage/a1_demo",
        target: "smartpage",
        operation: "append",
        content: "补充内容",
      }),
    });
    expect(res.status).toBe(400);
    expect(((await res.json()) as { code: string }).code).toBe("INVALID_REQUEST");
  });

  test("添加协作者并限制 members 不能为空", async () => {
    const { base, token, fake } = await setup();
    const ok = await fetch(`${base}/v1/docs/share`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({
        doc_id: "a1_demo",
        members: [{ userid: "zhangsan", permission: "edit" }],
      }),
    });
    expect(ok.status).toBe(200);
    expect(fake.shareCalls[0]).toMatchObject({
      docId: "a1_demo",
      members: [{ userid: "zhangsan", permission: "edit" }],
    });

    const bad = await fetch(`${base}/v1/docs/share`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({ doc_id: "a1_demo", members: [] }),
    });
    expect(bad.status).toBe(400);
  });

  test("搜索合并本地索引与 doc_search 结果", async () => {
    const { base, token, store, fake } = await setup();
    store.upsertResourceRef({
      plane: "robot",
      resourceType: "doc",
      externalId: "w3_local",
      title: "周报模板",
      source: "create",
    });
    const res = await fetch(`${base}/v1/docs/search`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({ keywords: ["周报"] }),
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as {
      items: { doc_id: string; type: string }[];
      search_available: boolean;
    };
    expect(body.search_available).toBe(true);
    expect(body.items.some((item) => item.doc_id === "w3_local")).toBe(true);
    expect(body.items.some((item) => item.doc_id === "a1_found")).toBe(true);
    expect(fake.searchCalls[0]).toMatchObject({ keywords: ["周报"] });
  });

  test("搜索支持创建者与时间窗过滤，且不合并本地索引", async () => {
    const { base, token, store, fake } = await setup();
    store.upsertResourceRef({
      plane: "robot",
      resourceType: "doc",
      externalId: "w3_local",
      title: "周报模板",
      source: "create",
    });
    const res = await fetch(`${base}/v1/docs/search`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({
        keywords: ["周报"],
        creators: ["wo_me"],
        created_after: "2026-10-28 00:00:00",
        sort_by: "create_time",
      }),
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as { items: { doc_id: string }[] };
    expect(body.items.some((item) => item.doc_id === "w3_local")).toBe(false);
    expect(fake.searchCalls[0]).toMatchObject({
      creators: ["wo_me"],
      createdAfter: "2026-10-28 00:00:00",
      sortBy: "create_time",
    });
  });

  test("搜索时间格式非法返回 400", async () => {
    const { base, token, fake } = await setup();
    const res = await fetch(`${base}/v1/docs/search`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({ keywords: ["周报"], created_after: "2026/10/28" }),
    });
    expect(res.status).toBe(400);
    expect(fake.searchCalls).toHaveLength(0);
  });

  test("没有 doc.write 的调用方不能创建文档", async () => {
    const { base, viewerToken, fake } = await setup();
    const res = await fetch(`${base}/v1/docs/create`, {
      method: "POST",
      headers: auth(viewerToken),
      body: JSON.stringify({ doc_type: "doc", name: "周报" }),
    });
    expect(res.status).toBe(403);
    expect(((await res.json()) as { code: string }).code).toBe("FORBIDDEN_SCOPE");
    expect(fake.createCalls).toHaveLength(0);
  });

  test("会话别名可解析群名", async () => {
    const { base, token, store } = await setup();
    store.upsertConversationAlias({
      aliasType: "chat",
      externalId: "chat_123",
      displayName: "大家庭群",
    });
    const res = await fetch(`${base}/v1/resources/resolve`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({ alias_type: "chat", alias_name: "大家庭群" }),
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as {
      items: { resource_key: string; type: string; doc_id: string }[];
    };
    expect(body.items[0]).toMatchObject({
      resource_key: "bot:chat:chat_123",
      type: "chat",
      doc_id: "chat_123",
    });
  });

  test("发起方只能查看自己的待确认操作", async () => {
    const { base, token, viewerToken, store } = await setup();
    const expiresAt = new Date(Date.now() + 60_000).toISOString();
    const own = store.createPendingAction({
      requestId: "req_own",
      caller: reader.id,
      action: "SMARTSHEET_BATCH_UPSERT",
      resource: "smartsheet:demo",
      payload: "{}",
      expiresAt,
    });
    const foreign = store.createPendingAction({
      requestId: "req_foreign",
      caller: "another-caller",
      action: "MESSAGE_PUSH",
      resource: "push:demo",
      payload: "{}",
      expiresAt,
    });

    const list = await fetch(`${base}/v1/actions/mine?status=ALL`, { headers: auth(token) });
    expect(list.status).toBe(200);
    const body = (await list.json()) as { items: { action_id: string }[]; count: number };
    expect(body.count).toBe(1);
    expect(body.items[0]!.action_id).toBe(own.id);

    const ownStatus = await fetch(`${base}/v1/actions/mine/${own.id}`, { headers: auth(token) });
    expect(ownStatus.status).toBe(200);

    const foreignStatus = await fetch(`${base}/v1/actions/mine/${foreign.id}`, {
      headers: auth(token),
    });
    expect(foreignStatus.status).toBe(400);

    const denied = await fetch(`${base}/v1/actions/mine`, { headers: auth(viewerToken) });
    expect(denied.status).toBe(403);
  });

  test("别名 REST 支持登记、列出、解析与删除", async () => {
    const { base, token } = await setup();
    const created = await fetch(`${base}/v1/conversation-aliases`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({
        alias_type: "chat",
        external_id: "chat_rest",
        display_name: "项目群",
      }),
    });
    expect(created.status).toBe(200);
    const alias = (await created.json()) as { id: string };

    const listed = await fetch(`${base}/v1/conversation-aliases?alias_type=chat`, {
      headers: auth(token),
    });
    expect(listed.status).toBe(200);
    const listBody = (await listed.json()) as { items: { display_name: string }[]; count: number };
    expect(listBody.count).toBe(1);
    expect(listBody.items[0]!.display_name).toBe("项目群");

    const resolved = await fetch(`${base}/v1/resources/resolve`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({ alias_type: "chat", alias_name: "项目群" }),
    });
    expect(((await resolved.json()) as { count: number }).count).toBe(1);

    const deleted = await fetch(`${base}/v1/conversation-aliases/${alias.id}`, {
      method: "DELETE",
      headers: auth(token),
    });
    expect(deleted.status).toBe(200);

    const after = await fetch(`${base}/v1/conversation-aliases`, { headers: auth(token) });
    expect(((await after.json()) as { count: number }).count).toBe(0);
  });

  test("会话目录返回别名中的 display_name", async () => {
    const { base, token, store } = await setup();
    store.upsertConversationAlias({
      aliasType: "chat",
      externalId: "chat_list",
      displayName: "项目群",
      corpId: "ww_test_corp",
    });
    store.ensureConversation({
      conversationKey: "wecom:ww_test_corp:chat:chat_list",
      corpId: "ww_test_corp",
      externalUserId: "zhangsan",
      externalChatId: "chat_list",
      channel: "app",
    });
    const res = await fetch(`${base}/v1/conversations?kind=chat`, { headers: auth(token) });
    expect(res.status).toBe(200);
    const body = (await res.json()) as { items: { display_name: string | null }[] };
    expect(body.items[0]!.display_name).toBe("项目群");
  });

  test("复合流程：创建文档、加协作者并发送链接", async () => {
    const { base, token, fake, sent } = await setup();
    const res = await fetch(`${base}/v1/flows/doc-create-share`, {
      method: "POST",
      headers: auth(token),
      body: JSON.stringify({
        doc_type: "smartpage",
        name: "周报",
        content: "# 本周进展",
        members: [{ userid: "zhangsan", permission: "edit" }],
        notify_users: ["lisi"],
        notify_chat_ids: ["chat_1"],
      }),
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as {
      doc_id: string;
      shared: number;
      notified: number;
      failures: unknown[];
    };
    expect(body).toMatchObject({
      doc_id: "a1_created",
      shared: 1,
      notified: 2,
    });
    expect(body.failures).toHaveLength(0);
    expect(fake.shareCalls).toHaveLength(1);
    expect(sent).toHaveLength(2);
    expect(sent[0]).toMatchObject({ toUser: "lisi" });
    expect(sent[1]).toMatchObject({ chatId: "chat_1" });
    expect(sent[0]!.text).toContain("https://doc.weixin.qq.com/smartpage/a1_created");
  });
});
