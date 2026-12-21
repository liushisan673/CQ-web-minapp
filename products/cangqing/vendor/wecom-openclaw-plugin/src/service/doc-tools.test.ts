import { describe, expect, test } from "vitest";
import type { AuthContext } from "./auth.js";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import type { DocClient, DocReadInput, DocReadResult } from "./doc.js";
import { createDocCategoryTools, type DocToolBridges } from "./doc-tools.js";
import type { SmartSheetClient } from "./smartsheet.js";
import { Store } from "./store.js";
import type { WedocAppClient } from "./wedoc-app.js";

const DOC_ID = "doc_abcdef1234567890";

function makeConfig(): ServiceConfig {
  return {
    enabled: true,
    docRedactTerms: ["机密"],
  } as unknown as ServiceConfig;
}

function makeAuth(scopes: string[]): AuthContext {
  return { callerId: "caller_1", scopes, requestId: "req_doc_tools" };
}

class FakeWedocApp implements WedocAppClient {
  calls: { path: string; body: Record<string, unknown> }[] = [];
  webhooks: { key: string; body: Record<string, unknown> }[] = [];

  async call(path: string, body: Record<string, unknown>) {
    this.calls.push({ path, body });
    return { errcode: 0, errmsg: "ok", echo: path };
  }

  async callWebhook(key: string, body: Record<string, unknown>) {
    this.webhooks.push({ key, body });
    return { errcode: 0, errmsg: "ok" };
  }
}

class FakeDocClient implements DocClient {
  calls: DocReadInput[] = [];
  edits: Record<string, unknown>[] = [];
  invokes: { tool: string; args: Record<string, unknown> }[] = [];
  shares: Record<string, unknown>[] = [];

  async readDoc(input: DocReadInput): Promise<DocReadResult> {
    this.calls.push(input);
    return {
      docId: input.docId,
      title: "报销指引",
      content: "联系人 13812345678，邮箱 finance@example.com，机密信息",
    };
  }

  async editDoc(input: Record<string, unknown>): Promise<Record<string, unknown>> {
    this.edits.push(input);
    return { docId: input.docId, updated: true, operation: input.operation };
  }

  async createDoc(input: Record<string, unknown>): Promise<Record<string, unknown>> {
    return { docId: "robot_doc_1", title: String(input.name), pageId: "page_1" };
  }

  async updatePages(input: Record<string, unknown>): Promise<Record<string, unknown>> {
    return { docId: input.docId, operation: "create_page", pageId: "page_new" };
  }

  async invoke(tool: string, args: Record<string, unknown>): Promise<Record<string, unknown>> {
    this.invokes.push({ tool, args });
    return { ok: true, tool };
  }

  async shareDoc(input: Record<string, unknown>): Promise<Record<string, unknown>> {
    this.shares.push(input);
    return { docId: input.docId, added: 1 };
  }
}

class FakeRobotSheet {
  invokes: { operation: string; input: Record<string, unknown> }[] = [];
  listSheetsCalls: { docId: string; docUrl?: string }[] = [];

  async queryRecords() {
    return { records: [], nextCursor: null };
  }

  async getRecord() {
    return null;
  }

  async upsertRecord() {
    return { recordId: "rec_1", created: true };
  }

  async deleteRecords() {
    return { deleted: 0 };
  }

  async listSheets(docId: string, docUrl?: string) {
    this.listSheetsCalls.push({ docId, ...(docUrl ? { docUrl } : {}) });
    return [{ sheet_id: "sheet_1", title: "任务表" }];
  }

  async listFields() {
    return [{ field_id: "f1", field_title: "标题", field_type: "FIELD_TYPE_TEXT" }];
  }

  async invoke(operation: string, input: Record<string, unknown>) {
    this.invokes.push({ operation, input });
    return { ok: true, operation };
  }
}

function setup(
  options: { app?: FakeWedocApp; doc?: FakeDocClient; robotSheet?: FakeRobotSheet } = {},
) {
  const store = new Store(openDatabase(":memory:"));
  const app = options.app ?? new FakeWedocApp();
  const doc = options.doc ?? new FakeDocClient();
  const robotSheet = options.robotSheet ?? new FakeRobotSheet();
  const bridges: DocToolBridges = {
    querySmartSheet: async () => ({ count: 0 }),
    upsertSmartSheet: async () => ({ record_id: "rec_1" }),
    describeSmartSheet: async () => ({ sheets: [] }),
    batchUpsertSmartSheet: async () => ({ status: "PENDING" }),
  };
  const tools = createDocCategoryTools(
    {
      config: makeConfig(),
      store,
      wedocApp: app,
      doc,
      robotSmartSheet: robotSheet as unknown as SmartSheetClient,
    },
    bridges,
  );
  const byName = new Map(tools.map((tool) => [tool.name, tool]));
  const call = async (
    name: string,
    args: Record<string, unknown>,
    scopes = ["doc.read", "doc.write", "smartsheet.read", "smartsheet.write"],
  ) => {
    const tool = byName.get(name);
    if (!tool) throw new Error(`missing tool ${name}`);
    return tool.handler(args, { auth: makeAuth(scopes) });
  };
  return { tools, byName, call, store, app, doc, robotSheet };
}

describe("文档五类聚合工具（app / bot 分离）", () => {
  test("按平面分别暴露五个工具", () => {
    const { tools } = setup();
    expect(tools.map((tool) => tool.name)).toEqual([
      "app-doc",
      "app-sheet",
      "app-smartpage",
      "app-smartsheet",
      "app-permission",
      "bot-doc",
      "bot-sheet",
      "bot-smartpage",
      "bot-smartsheet",
      "bot-permission",
    ]);
  });

  test("app-doc：create 走 create_doc，read 注入 docid", async () => {
    const { call, app } = setup();

    await call("app-doc", {
      action: "create",
      payload: { doc_type: 3, doc_name: "项目周报" },
    });
    expect(app.calls[0]).toMatchObject({
      path: "/cgi-bin/wedoc/create_doc",
      body: { doc_type: 3, doc_name: "项目周报" },
    });

    await call("app-doc", { action: "read", doc_id: DOC_ID });
    expect(app.calls[1]).toMatchObject({
      path: "/cgi-bin/wedoc/document/get",
      body: { docid: DOC_ID },
    });
  });

  test("app-doc：doc_url 自动解析成 docid", async () => {
    const { call, app } = setup();
    await call("app-doc", {
      action: "get_base_info",
      doc_url: "https://doc.weixin.qq.com/doc/w3_abc123?scode=x",
    });
    expect(app.calls[0]!.body.docid).toBe("w3_abc123");
  });

  test("app-sheet / app-smartpage / app-smartsheet 走各自官方路径", async () => {
    const { call, app } = setup();

    await call("app-sheet", {
      action: "get_range",
      doc_id: DOC_ID,
      payload: { sheet_id: "sheet_1", range: "A1:B2" },
    });
    expect(app.calls[0]).toMatchObject({
      path: "/cgi-bin/wedoc/spreadsheet/get_sheet_range_data",
      body: { docid: DOC_ID, sheet_id: "sheet_1", range: "A1:B2" },
    });

    await call("app-smartpage", { action: "get_page_hierarchy", doc_id: DOC_ID });
    expect(app.calls[1]!.path).toBe("/cgi-bin/wedoc/smartdoc/get_page_hierarchy");

    await call("app-smartsheet", {
      action: "get_records",
      doc_id: DOC_ID,
      payload: { sheet_id: "sheet_1" },
    });
    expect(app.calls[2]!.path).toBe("/cgi-bin/wedoc/smartsheet/get_records");
  });

  test("app-smartsheet：Webhook 只带 key", async () => {
    const { call, app } = setup();
    await call("app-smartsheet", {
      action: "webhook_add",
      webhook_key: "wh_key",
      payload: { add_records: [{ values: {} }] },
    });
    expect(app.webhooks[0]).toEqual({
      key: "wh_key",
      body: { add_records: [{ values: {} }] },
    });
  });

  test("app-permission：成员与智能表格内容权限", async () => {
    const { call, app } = setup();
    await call("app-permission", {
      action: "update_members",
      doc_id: DOC_ID,
      payload: { update_file_member_list: [{ type: 1, auth: 2, userid: "zhangsan" }] },
    });
    expect(app.calls[0]!.path).toBe("/cgi-bin/wedoc/mod_doc_member");

    await call("app-permission", {
      action: "smartsheet_get_priv",
      doc_id: DOC_ID,
      payload: { type: 1 },
    });
    expect(app.calls[1]!.path).toBe(
      "/cgi-bin/wedoc/smartsheet/content_priv/get_sheet_priv",
    );
  });

  test("bot-doc：create / rename / 导入 / 媒体均按官方工具名透传", async () => {
    const { call, doc } = setup();

    const created = (await call("bot-doc", {
      action: "create",
      payload: { doc_type: 3, doc_name: "机器人文档", content: "# 标题" },
    })) as { data: { docId: string }; plane: string };
    expect(created.data.docId).toBe("robot_doc_1");
    expect(created.plane).toBe("robot");

    await call("bot-doc", {
      action: "rename",
      doc_id: DOC_ID,
      payload: { new_name: "新标题" },
    });
    expect(doc.invokes[0]).toEqual({
      tool: "doc_names_update",
      args: { new_name: "新标题", docid: DOC_ID },
    });

    await call("bot-doc", {
      action: "import_submit",
      payload: { file_name: "报告.docx", media_id: "mc_1" },
    });
    expect(doc.invokes[1]).toEqual({
      tool: "doc_import_submit",
      args: { file_name: "报告.docx", media_id: "mc_1" },
    });

    await call("bot-doc", { action: "media_download", payload: { media_id: "mc_1" } });
    expect(doc.invokes[2]!.tool).toBe("media_download");
  });

  test("bot-doc：read_markdown 做脱敏与敏感词替换", async () => {
    const { call } = setup();
    const result = (await call("bot-doc", {
      action: "read_markdown",
      doc_id: DOC_ID,
    })) as { data: { content: string } };
    expect(result.data.content).toContain("138****5678");
    expect(result.data.content).toContain("f***@example.com");
    expect(result.data.content).toContain("[REDACTED]");
  });

  test("bot-sheet：新建、写区域、追加行、范围读取与子表", async () => {
    const { call, doc } = setup();

    await call("bot-sheet", { action: "create", payload: { name: "新表格" } });
    expect(doc.invokes[0]).toEqual({ tool: "sheet_create", args: { name: "新表格" } });

    await call("bot-sheet", {
      action: "update_range",
      doc_id: DOC_ID,
      payload: { sheet_id: "sheet_1", grid_data: { start_row: 1 } },
    });
    expect(doc.edits[0]).toMatchObject({
      target: "sheet",
      operation: "range_update",
      sheetId: "sheet_1",
    });

    await call("bot-sheet", {
      action: "append_row",
      doc_id: DOC_ID,
      payload: { sheet_id: "sheet_1", row: { A: "值" } },
    });
    expect(doc.edits[1]).toMatchObject({ operation: "row_append" });

    await call("bot-sheet", {
      action: "read_range_submit",
      doc_id: DOC_ID,
      payload: { sheet_id: "sheet_1", range: "A1:B2" },
    });
    expect(doc.invokes[1]).toEqual({
      tool: "sheet_ranges_get_submit",
      args: { sheet_id: "sheet_1", range: "A1:B2", docid: DOC_ID },
    });

    await call("bot-sheet", {
      action: "add_subsheet",
      doc_id: DOC_ID,
      payload: { title: "第二张表" },
    });
    expect(doc.invokes[2]!.tool).toBe("sheet_subsheets_add");
  });

  test("bot-smartpage：页面/块读写与 Markdown 导入", async () => {
    const { call, doc } = setup();

    await call("bot-smartpage", {
      action: "read_blocks",
      doc_id: DOC_ID,
      payload: { page_id: "page_1", content_type: "block" },
    });
    expect(doc.invokes[0]).toEqual({
      tool: "smartpage_pages_get",
      args: { page_id: "page_1", content_type: "block", docid: DOC_ID },
    });

    await call("bot-smartpage", {
      action: "append_markdown",
      doc_id: DOC_ID,
      payload: { page_id: "page_1", content: "# 内容" },
    });
    expect(doc.edits[0]).toMatchObject({
      target: "smartpage",
      operation: "append",
      pageId: "page_1",
    });
  });

  test("bot-smartsheet：核心动作映射到官方 robot 工具", async () => {
    const { call, robotSheet, app } = setup();

    await call("bot-smartsheet", {
      action: "add_records",
      doc_id: DOC_ID,
      payload: { sheet_title: "任务表", records: [{ values: { 标题: "新任务" } }] },
    });
    expect(robotSheet.invokes[0]!.operation).toBe("records_add");
    expect(robotSheet.invokes[0]!.input).toMatchObject({
      docId: DOC_ID,
      args: { sheet_title: "任务表" },
    });

    await call("bot-smartsheet", { action: "get_sheets", doc_id: DOC_ID });
    expect(robotSheet.listSheetsCalls[0]).toMatchObject({ docId: DOC_ID });
    expect(app.calls).toHaveLength(0);
  });

  test("bot-smartsheet：必须用 sheet_title 定位子表", async () => {
    const { call } = setup();
    await expect(
      call("bot-smartsheet", {
        action: "get_records",
        doc_id: DOC_ID,
        payload: { sheet_id: "sheet_1" },
      }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
  });

  test("bot-permission：成员与加入规则", async () => {
    const { call, doc } = setup();
    await call("bot-permission", {
      action: "add_members",
      doc_id: DOC_ID,
      payload: { members: [{ userid: "zhangsan", permission: "read" }] },
    });
    expect(doc.shares[0]).toMatchObject({ docId: DOC_ID });

    await call("bot-permission", {
      action: "rules_update",
      doc_id: DOC_ID,
      payload: { enable_member_join_admin_check: false },
    });
    expect(doc.invokes[0]).toEqual({
      tool: "doc_rules_update",
      args: { enable_member_join_admin_check: false, docid: DOC_ID },
    });
  });

  test("缺少 scope 时不调用客户端并返回 FORBIDDEN_SCOPE", async () => {
    const { call, app } = setup();
    await expect(
      call(
        "app-doc",
        { action: "rename", doc_id: DOC_ID, payload: { new_name: "新名字" } },
        ["doc.read"],
      ),
    ).rejects.toMatchObject({ code: "FORBIDDEN_SCOPE" });
    expect(app.calls).toHaveLength(0);
  });

  test("缺少必填参数与未知 action 返回 INVALID_REQUEST", async () => {
    const { call } = setup();
    await expect(
      call("app-doc", { action: "create", payload: { doc_type: 3 } }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
    await expect(call("app-doc", { action: "nope" })).rejects.toMatchObject({
      code: "INVALID_REQUEST",
    });
  });

  test("未注入自建应用客户端时 app 动作返回 DOC_UNAVAILABLE", async () => {
    const store = new Store(openDatabase(":memory:"));
    const tools = createDocCategoryTools(
      { config: makeConfig(), store },
      {
        querySmartSheet: async () => ({}),
        upsertSmartSheet: async () => ({}),
        describeSmartSheet: async () => ({}),
        batchUpsertSmartSheet: async () => ({}),
      },
    );
    const tool = tools.find((item) => item.name === "app-sheet")!;
    await expect(
      tool.handler(
        { action: "get_properties", doc_id: DOC_ID },
        { auth: makeAuth(["doc.read"]) },
      ),
    ).rejects.toMatchObject({ code: "DOC_UNAVAILABLE" });
  });
});
