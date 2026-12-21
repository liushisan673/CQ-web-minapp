import { describe, expect, test } from "vitest";
import { ServiceError } from "./errors.js";
import { createHttpRobotSmartSheetClient } from "./robot-smartsheet-http.js";
import type { SmartSheetOperation } from "./smartsheet.js";

type Call = { body?: Record<string, unknown> };

function rpcBody(payload: unknown, isError = false) {
  return JSON.stringify({
    jsonrpc: "2.0",
    id: 1,
    result: {
      content: [{ type: "text", text: typeof payload === "string" ? payload : JSON.stringify(payload) }],
      isError,
    },
  });
}

function stub(handler: (call: Call) => { body: string; status?: number }) {
  const calls: Call[] = [];
  const fetchImpl = (async (_input: string | URL | Request, init?: RequestInit) => {
    const body =
      typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : undefined;
    const call = { body };
    calls.push(call);
    const reply = handler(call);
    return new Response(reply.body, {
      status: reply.status ?? 200,
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
  return { fetchImpl, calls };
}

function clientOf(fetchImpl: typeof fetch) {
  return createHttpRobotSmartSheetClient({
    apiKey: "robot-key",
    baseUrl: "https://robot.test/mcp/v2/bot/doc",
    fetchImpl,
  });
}

function toolName(call: Call): string {
  return String((call.body?.params as { name?: string } | undefined)?.name ?? "");
}

function toolArgs(call: Call): Record<string, unknown> {
  return ((call.body?.params as { arguments?: Record<string, unknown> } | undefined)?.arguments ??
    {}) as Record<string, unknown>;
}

describe("robot-plane 智能表格客户端", () => {
  test("查询使用 doc_url，解析 records 与 next_cursor", async () => {
    const { fetchImpl, calls } = stub(() => ({
      body: rpcBody({
        records: [{ record_id: "r1", values: { 标题: "周报" } }],
        next_cursor: "c2",
      }),
    }));
    const result = await clientOf(fetchImpl).queryRecords({
      docId: "s3_demo",
      docUrl: "https://doc.weixin.qq.com/smartsheet/s3_demo",
      sheetTitle: "智能表1",
      limit: 50,
    });
    expect(result).toMatchObject({
      nextCursor: "c2",
      records: [{ record_id: "r1", values: { 标题: "周报" } }],
    });
    expect(toolName(calls[0]!)).toBe("smartsheet_records_list");
    expect(toolArgs(calls[0]!)).toMatchObject({
      docid: "https://doc.weixin.qq.com/smartsheet/s3_demo",
      sheet_title: "智能表1",
      type: "records",
      limit: 50,
    });
  });

  test("子表与字段列表归一化", async () => {
    const { fetchImpl, calls } = stub((call) =>
      toolName(call) === "smartsheet_sheets_list"
        ? {
            body: rpcBody({
              sheets: [{ sheet_id: "s1", title: "智能表1", type: "smartsheet" }],
            }),
          }
        : {
            body: rpcBody({
              fields: [{ field_id: "f1", field_title: "标题", field_type: "FIELD_TYPE_TEXT" }],
            }),
          },
    );
    const client = clientOf(fetchImpl);
    const sheets = await client.listSheets("s3_demo", "https://doc.weixin.qq.com/smartsheet/s3_demo");
    expect(sheets).toEqual([{ sheet_id: "s1", title: "智能表1", type: "smartsheet" }]);
    const fields = await client.listFields(
      "s3_demo",
      "智能表1",
      "https://doc.weixin.qq.com/smartsheet/s3_demo",
    );
    expect(fields).toEqual([
      { field_id: "f1", field_title: "标题", field_type: "FIELD_TYPE_TEXT" },
    ]);
    expect(calls.map(toolName)).toEqual(["smartsheet_sheets_list", "smartsheet_fields_list"]);
  });

  test("写入按新增/更新传 type，并返回 record_id", async () => {
    const { fetchImpl, calls } = stub(() => ({
      body: rpcBody({ records: [{ record_id: "r2", values: { 标题: "新记录" } }] }),
    }));
    const result = await clientOf(fetchImpl).upsertRecord({
      docId: "s3_demo",
      docUrl: "https://doc.weixin.qq.com/smartsheet/s3_demo",
      sheetTitle: "智能表1",
      values: { 标题: "新记录" },
    });
    expect(result).toMatchObject({ recordId: "r2", created: true });
    expect(toolName(calls[0]!)).toBe("smartsheet_records_add");
    expect(toolArgs(calls[0]!)).toMatchObject({
      docid: "https://doc.weixin.qq.com/smartsheet/s3_demo",
      type: "add",
      records: [{ values: { 标题: "新记录" } }],
    });
  });

  test("结构化操作按文档映射到官方 MCP 工具名", async () => {
    const { fetchImpl, calls } = stub(() => ({ body: rpcBody({ ok: true }) }));
    const client = clientOf(fetchImpl);
    const cases: [SmartSheetOperation, Record<string, unknown>, string][] = [
      ["get", {}, "smartsheet_get"],
      ["sheets_add", { sheet_title: "需求池" }, "smartsheet_sheets_add"],
      ["sheets_update", { sheet_title: "需求池", new_sheet_title: "需求管理" }, "smartsheet_sheets_update"],
      ["sheets_delete", { sheet_title: "需求池" }, "smartsheet_sheets_delete"],
      ["fields_add", { sheet_title: "s", fields: [{ field_title: "标题" }] }, "smartsheet_fields_add"],
      ["fields_update", { sheet_title: "s", fields: [] }, "smartsheet_fields_update"],
      ["fields_delete", { sheet_title: "s", fields: [] }, "smartsheet_fields_delete"],
      ["records_add", { sheet_title: "s", records: [{ values: { 标题: "a" } }] }, "smartsheet_records_add"],
      ["records_update", { sheet_title: "s", records: [] }, "smartsheet_records_update"],
      ["records_delete", { sheet_title: "s", records: [] }, "smartsheet_records_delete"],
      ["views_list", { sheet_title: "s", limit: 20 }, "smartsheet_views_list"],
      ["views_add", { sheet_title: "s", views: [] }, "smartsheet_views_add"],
      ["views_update", { sheet_title: "s", views: [] }, "smartsheet_views_update"],
      ["views_delete", { sheet_title: "s", views: [] }, "smartsheet_views_delete"],
      ["charts_list", { sheet_title: "d" }, "smartsheet_charts_list"],
      ["charts_add", { sheet_title: "d", charts: [] }, "smartsheet_charts_add"],
      ["charts_update", { sheet_title: "d", charts: [] }, "smartsheet_charts_update"],
      ["charts_delete", { sheet_title: "d", charts: [] }, "smartsheet_charts_delete"],
      ["import_query", { task_id: "t1" }, "smartsheet_import_query"],
      ["records_query_submit", { sql: ["SELECT 1"] }, "smartsheet_records_query_submit"],
      ["records_query_query", { task_id: "t1" }, "smartsheet_records_query_query"],
      ["files_upload", { file_name: "a.pdf", content_base64: "AAA" }, "smartsheet_files_upload"],
      ["images_upload", { file_name: "a.png", content_base64: "AAA" }, "smartsheet_images_upload"],
    ];
    for (const [operation, args] of cases) {
      await client.invoke(operation, { docId: "s3_demo", args });
    }
    expect(calls.map(toolName)).toEqual(cases.map(([, , tool]) => tool));
    expect(toolArgs(calls[0]!)).toEqual({ docid: "s3_demo" });
  });

  test("docid 由服务端注入且不可被参数覆盖；文件级操作不传 docid", async () => {
    const { fetchImpl, calls } = stub(() => ({ body: rpcBody({ ok: true }) }));
    const client = clientOf(fetchImpl);

    await client.invoke("views_list", {
      docId: "s3_demo",
      docUrl: "https://doc.weixin.qq.com/smartsheet/s3_demo",
      args: { sheet_title: "s", docid: "s3_other" },
    });
    expect(toolArgs(calls[0]!)).toMatchObject({
      docid: "https://doc.weixin.qq.com/smartsheet/s3_demo",
      sheet_title: "s",
    });

    await client.invoke("import_submit", { args: { name: "a.xlsx", media_id: "mc1" } });
    expect(toolName(calls[1]!)).toBe("smartsheet_import_submit");
    expect(toolArgs(calls[1]!)).toEqual({ name: "a.xlsx", media_id: "mc1" });

    const missing = await client
      .invoke("sheets_delete", { args: { sheet_title: "s" } })
      .catch((err: unknown) => err);
    expect(missing).toBeInstanceOf(ServiceError);
    expect((missing as ServiceError).code).toBe("INVALID_REQUEST");
  });

  test("640008 映射为 FORBIDDEN_RESOURCE 并给出 next_action", async () => {
    const { fetchImpl } = stub(() => ({
      body: rpcBody({ errcode: 640008, errmsg: "机器人创建者暂未加入文档" }),
    }));
    const error = await clientOf(fetchImpl)
      .listSheets("s3_demo")
      .catch((err: unknown) => err);
    expect(error).toBeInstanceOf(ServiceError);
    expect((error as ServiceError).code).toBe("FORBIDDEN_RESOURCE");
    expect((error as ServiceError).details).toMatchObject({
      next_action: expect.stringContaining("加入文档"),
    });
  });
});
