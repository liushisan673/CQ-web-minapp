import { describe, expect, test } from "vitest";
import { ServiceError } from "./errors.js";
import { createHttpSmartSheetClient } from "./smartsheet-http.js";

type Call = { url: string; body?: Record<string, unknown> };

const SHEETS = {
  errcode: 0,
  sheet_list: [
    { sheet_id: "s1", title: "智能表1", type: "smartsheet" },
    { sheet_id: "s2", title: "仪表盘", type: "smartsheet_dashboard" },
  ],
};

const FIELDS = {
  errcode: 0,
  fields: [
    { field_id: "f1", field_title: "标题", field_type: "FIELD_TYPE_TEXT" },
    { field_id: "f2", field_title: "负责人", field_type: "FIELD_TYPE_USER" },
    { field_id: "f3", field_title: "金额", field_type: "FIELD_TYPE_NUMBER" },
    { field_id: "f4", field_title: "截止时间", field_type: "FIELD_TYPE_DATE_TIME" },
    { field_id: "f5", field_title: "状态", field_type: "FIELD_TYPE_SINGLE_SELECT" },
    { field_id: "f6", field_title: "是否完成", field_type: "FIELD_TYPE_CHECKBOX" },
    { field_id: "f7", field_title: "邮箱", field_type: "FIELD_TYPE_EMAIL" },
    { field_id: "f8", field_title: "进度", field_type: "FIELD_TYPE_PROGRESS" },
  ],
};

function stub(handler: (url: string, body?: Record<string, unknown>) => unknown) {
  const calls: Call[] = [];
  const fetchImpl = (async (input: string | URL | Request, init?: RequestInit) => {
    const url = String(input);
    const body =
      typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : undefined;
    calls.push({ url, body });
    return new Response(JSON.stringify(handler(url, body)), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
  return { fetchImpl, calls };
}

function tokenOk() {
  return { errcode: 0, access_token: "tok", expires_in: 7200 };
}

function clientOf(fetchImpl: typeof fetch) {
  return createHttpSmartSheetClient({ corpId: "corp", appSecret: "secret", fetchImpl, now: () => 1000 });
}

describe("HTTP 智能表格客户端", () => {
  test("查询记录：复用 token、按标题解析子表、展开文本 cell", async () => {
    let tokenCalls = 0;
    const { fetchImpl, calls } = stub((url) => {
      if (url.includes("/cgi-bin/gettoken")) {
        tokenCalls += 1;
        return tokenOk();
      }
      if (url.includes("get_sheet")) return SHEETS;
      if (url.includes("get_records")) {
        return {
          errcode: 0,
          records: [
            {
              record_id: "r1",
              values: {
                标题: [{ type: "text", text: "A" }],
                负责人: [{ userid: "u1" }],
              },
            },
          ],
          total: 1,
          has_more: false,
          next: 1,
        };
      }
      throw new Error(`unexpected ${url}`);
    });

    const client = clientOf(fetchImpl);
    const first = await client.queryRecords({ docId: "d1", sheetTitle: "智能表1", limit: 10 });
    expect(first.records).toEqual([
      { record_id: "r1", values: { 标题: "A", 负责人: [{ userid: "u1" }] } },
    ]);
    expect(first.nextCursor).toBeNull();

    await client.queryRecords({ docId: "d1", sheetTitle: "智能表1", limit: 10 });
    expect(tokenCalls).toBe(1);
    expect(calls.filter((call) => call.url.includes("get_sheet"))).toHaveLength(1);
  });

  test("cursor 映射 offset，limit 收敛到 1000", async () => {
    const { fetchImpl, calls } = stub((url) => {
      if (url.includes("/cgi-bin/gettoken")) return tokenOk();
      if (url.includes("get_sheet")) return SHEETS;
      if (url.includes("get_records")) return { errcode: 0, records: [], has_more: true, next: 30 };
      throw new Error(`unexpected ${url}`);
    });

    const result = await clientOf(fetchImpl).queryRecords({
      docId: "d1",
      sheetTitle: "智能表1",
      limit: 5000,
      cursor: "30",
    });
    const body = calls.find((call) => call.url.includes("get_records"))?.body;
    expect(body?.offset).toBe(30);
    expect(body?.limit).toBe(1000);
    expect(result.nextCursor).toBe("30");
  });

  test("结构发现：列出数据子表并读取字段", async () => {
    const { fetchImpl, calls } = stub((url, body) => {
      if (url.includes("/cgi-bin/gettoken")) return tokenOk();
      if (url.includes("get_sheet")) return SHEETS;
      if (url.includes("get_fields")) {
        expect(body?.sheet_id).toBe("s1");
        return FIELDS;
      }
      throw new Error(`unexpected ${url}`);
    });
    const client = clientOf(fetchImpl);

    const sheets = await client.listSheets("d1");
    expect(sheets).toEqual([{ sheet_id: "s1", title: "智能表1", type: "smartsheet" }]);

    const fields = await client.listFields("d1", "智能表1");
    expect(fields).toHaveLength(8);
    expect(fields[0]).toMatchObject({ field_title: "标题", field_type: "FIELD_TYPE_TEXT" });
    expect(calls.filter((call) => call.url.includes("get_sheet"))).toHaveLength(1);
    expect(calls.filter((call) => call.url.includes("get_fields"))).toHaveLength(1);

    await expect(client.listFields("d1", "不存在的子表")).rejects.toMatchObject({
      code: "INVALID_REQUEST",
    });
  });

  test("filter / sort 原样透传，limit 非法时拒绝", async () => {
    const { fetchImpl, calls } = stub((url) => {
      if (url.includes("/cgi-bin/gettoken")) return tokenOk();
      if (url.includes("get_sheet")) return SHEETS;
      if (url.includes("get_records")) return { errcode: 0, records: [], has_more: false };
      throw new Error(`unexpected ${url}`);
    });
    const filter = { conditions: [{ field_title: "状态", operator: "is", value: ["完成"] }] };
    const sort = [{ field_title: "标题", desc: true }];
    const client = clientOf(fetchImpl);

    await client.queryRecords({
      docId: "d1",
      sheetTitle: "智能表1",
      limit: 10,
      filter,
      sort,
    });
    const body = calls.find((call) => call.url.includes("get_records"))?.body;
    expect(body).toMatchObject({ filter, sort });

    await expect(
      client.queryRecords({ docId: "d1", sheetTitle: "智能表1", limit: 0 }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
  });

  test("field_titles 在服务侧本地投影", async () => {
    const { fetchImpl } = stub((url) => {
      if (url.includes("/cgi-bin/gettoken")) return tokenOk();
      if (url.includes("get_sheet")) return SHEETS;
      if (url.includes("get_records")) {
        return {
          errcode: 0,
          records: [{ record_id: "r1", values: { 标题: [{ type: "text", text: "A" }], 负责人: [] } }],
          has_more: false,
          next: 1,
        };
      }
      throw new Error(`unexpected ${url}`);
    });

    const result = await clientOf(fetchImpl).queryRecords({
      docId: "d1",
      sheetTitle: "智能表1",
      fieldTitles: ["标题"],
      limit: 10,
    });
    expect(result.records[0]?.values).toEqual({ 标题: "A" });
  });

  test("新增记录：文本字符串包装为官方 cell 数组", async () => {
    const { fetchImpl, calls } = stub((url) => {
      if (url.includes("/cgi-bin/gettoken")) return tokenOk();
      if (url.includes("get_sheet")) return SHEETS;
      if (url.includes("get_fields")) return FIELDS;
      if (url.includes("add_records")) return { errcode: 0, records: [{ record_id: "r9" }] };
      throw new Error(`unexpected ${url}`);
    });

    const result = await clientOf(fetchImpl).upsertRecord({
      docId: "d1",
      sheetTitle: "智能表1",
      values: { 标题: "你好" },
    });

    const body = calls.find((call) => call.url.includes("add_records"))?.body;
    expect(body).toMatchObject({
      key_type: "CELL_VALUE_KEY_TYPE_FIELD_TITLE",
      records: [{ values: { 标题: [{ type: "text", text: "你好" }] } }],
    });
    expect(result).toEqual({ recordId: "r9", created: true });
  });

  test("更新记录：带 record_id 走 update_records", async () => {
    const { fetchImpl, calls } = stub((url) => {
      if (url.includes("/cgi-bin/gettoken")) return tokenOk();
      if (url.includes("get_sheet")) return SHEETS;
      if (url.includes("get_fields")) return FIELDS;
      if (url.includes("update_records")) return { errcode: 0, records: [{ record_id: "r9" }] };
      throw new Error(`unexpected ${url}`);
    });

    const result = await clientOf(fetchImpl).upsertRecord({
      docId: "d1",
      sheetTitle: "智能表1",
      recordId: "r9",
      values: { 标题: "改过" },
    });

    expect(calls.some((call) => call.url.includes("add_records"))).toBe(false);
    const body = calls.find((call) => call.url.includes("update_records"))?.body;
    expect(body).toMatchObject({ records: [{ record_id: "r9", values: { 标题: [{ type: "text", text: "改过" }] } }] });
    expect(result).toEqual({ recordId: "r9", created: false });
  });

  test("删除记录：调用 delete_records 并返回删除数量", async () => {
    const { fetchImpl, calls } = stub((url) => {
      if (url.includes("/cgi-bin/gettoken")) return tokenOk();
      if (url.includes("get_sheet")) return SHEETS;
      if (url.includes("delete_records")) return { errcode: 0 };
      throw new Error(`unexpected ${url}`);
    });
    const client = clientOf(fetchImpl);

    const result = await client.deleteRecords({
      docId: "d1",
      sheetTitle: "智能表1",
      recordIds: ["r1", " r2 ", ""],
    });
    expect(result).toEqual({ deleted: 2 });
    const call = calls.find((item) => item.url.includes("delete_records"));
    expect(call?.body).toMatchObject({ record_ids: ["r1", "r2"] });
  });

  test("删除记录：空列表不发请求", async () => {
    const { fetchImpl, calls } = stub((url) => {
      if (url.includes("/cgi-bin/gettoken")) return tokenOk();
      throw new Error(`unexpected ${url}`);
    });
    await clientOf(fetchImpl).deleteRecords({ docId: "d1", sheetTitle: "智能表1", recordIds: [] });
    expect(calls).toHaveLength(0);
  });

  test("便捷转换：非文本标量按官方值格式转换，数组直通", async () => {
    const { fetchImpl, calls } = stub((url) => {
      if (url.includes("/cgi-bin/gettoken")) return tokenOk();
      if (url.includes("get_sheet")) return SHEETS;
      if (url.includes("get_fields")) return FIELDS;
      if (url.includes("add_records")) return { errcode: 0, records: [{ record_id: "r9" }] };
      throw new Error(`unexpected ${url}`);
    });

    await clientOf(fetchImpl).upsertRecord({
      docId: "d1",
      sheetTitle: "智能表1",
      values: {
        标题: "任务",
        负责人: "张三",
        金额: "123.45",
        进度: 75.5,
        截止时间: "2026-11-02 10:00:00",
        状态: "进行中",
        是否完成: true,
        邮箱: "a@b.com",
      },
    });

    const body = calls.find((call) => call.url.includes("add_records"))?.body;
    expect(body).toMatchObject({
      records: [
        {
          values: {
            标题: [{ type: "text", text: "任务" }],
            负责人: [{ userName: "张三" }],
            金额: 123.45,
            进度: 75.5,
            截止时间: "2026-11-02 10:00:00",
            状态: [{ text: "进行中" }],
            是否完成: true,
            邮箱: "a@b.com",
          },
        },
      ],
    });
  });

  test("便捷转换：非法值给出明确错误", async () => {
    const { fetchImpl } = stub((url) => {
      if (url.includes("/cgi-bin/gettoken")) return tokenOk();
      if (url.includes("get_sheet")) return SHEETS;
      if (url.includes("get_fields")) return FIELDS;
      throw new Error(`unexpected ${url}`);
    });
    const client = clientOf(fetchImpl);

    await expect(
      client.upsertRecord({ docId: "d1", sheetTitle: "智能表1", values: { 金额: "abc" } }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
    await expect(
      client.upsertRecord({ docId: "d1", sheetTitle: "智能表1", values: { 截止时间: "2026/11/02" } }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
    await expect(
      client.upsertRecord({ docId: "d1", sheetTitle: "智能表1", values: { 是否完成: "yes" } }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
  });

  test("coerce=false 时非文本字段字符串明确拒绝，数组仍直通", async () => {
    const { fetchImpl, calls } = stub((url) => {
      if (url.includes("/cgi-bin/gettoken")) return tokenOk();
      if (url.includes("get_sheet")) return SHEETS;
      if (url.includes("get_fields")) return FIELDS;
      if (url.includes("add_records")) return { errcode: 0, records: [{ record_id: "r9" }] };
      throw new Error(`unexpected ${url}`);
    });
    const client = createHttpSmartSheetClient({
      corpId: "corp",
      appSecret: "secret",
      fetchImpl,
      now: () => 1000,
      coerce: false,
    });

    await expect(
      client.upsertRecord({ docId: "d1", sheetTitle: "智能表1", values: { 负责人: "u1" } }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
    expect(calls.some((call) => call.url.includes("add_records"))).toBe(false);

    await client.upsertRecord({
      docId: "d1",
      sheetTitle: "智能表1",
      values: { 负责人: [{ userId: "u1" }] },
    });
    const body = calls.find((call) => call.url.includes("add_records"))?.body;
    expect(body).toMatchObject({ records: [{ values: { 负责人: [{ userId: "u1" }] } }] });
  });

  test("官方错误码映射为服务错误", async () => {
    const badDoc = stub((url) => {
      if (url.includes("/cgi-bin/gettoken")) return tokenOk();
      if (url.includes("get_sheet")) return { errcode: 301085, errmsg: "invalid docid" };
      throw new Error(`unexpected ${url}`);
    });
    await expect(
      clientOf(badDoc.fetchImpl).queryRecords({ docId: "bad", sheetTitle: "智能表1", limit: 10 }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });

    const forbidden = stub((url) => {
      if (url.includes("/cgi-bin/gettoken")) return tokenOk();
      if (url.includes("get_sheet")) return SHEETS;
      if (url.includes("get_records")) return { errcode: 48002, errmsg: "api forbidden" };
      throw new Error(`unexpected ${url}`);
    });
    await expect(
      clientOf(forbidden.fetchImpl).queryRecords({ docId: "d1", sheetTitle: "智能表1", limit: 10 }),
    ).rejects.toMatchObject({ code: "WECOM_API_ERROR" });
  });

  test("token 失效时刷新一次并重试", async () => {
    let tokenCalls = 0;
    let recordCalls = 0;
    const { fetchImpl } = stub((url) => {
      if (url.includes("/cgi-bin/gettoken")) {
        tokenCalls += 1;
        return { errcode: 0, access_token: `tok${tokenCalls}`, expires_in: 7200 };
      }
      if (url.includes("get_sheet")) return SHEETS;
      if (url.includes("get_records")) {
        recordCalls += 1;
        if (recordCalls === 1) return { errcode: 42001, errmsg: "access_token expired" };
        return { errcode: 0, records: [{ record_id: "r1", values: {} }], has_more: false, next: 1 };
      }
      throw new Error(`unexpected ${url}`);
    });

    const result = await clientOf(fetchImpl).queryRecords({
      docId: "d1",
      sheetTitle: "智能表1",
      limit: 10,
    });
    expect(tokenCalls).toBe(2);
    expect(result.records).toHaveLength(1);
  });

  test("子表不存在时返回 INVALID_REQUEST", async () => {
    const { fetchImpl } = stub((url) => {
      if (url.includes("/cgi-bin/gettoken")) return tokenOk();
      if (url.includes("get_sheet")) return SHEETS;
      throw new Error(`unexpected ${url}`);
    });

    const error = await clientOf(fetchImpl)
      .queryRecords({ docId: "d1", sheetTitle: "不存在的表", limit: 10 })
      .catch((err: unknown) => err);
    expect(error).toBeInstanceOf(ServiceError);
    expect((error as ServiceError).code).toBe("INVALID_REQUEST");
  });
});
