import { describe, expect, test } from "vitest";
import { createHttpDocClient } from "./doc-http.js";
import { ServiceError } from "./errors.js";

type Call = { url: string; body?: Record<string, unknown> };

function rpcBody(payload: unknown, isError = false) {
  const text = typeof payload === "string" ? payload : JSON.stringify(payload);
  return JSON.stringify({
    jsonrpc: "2.0",
    id: 1,
    result: { content: [{ type: "text", text }], isError },
  });
}

function stub(handler: (call: Call) => { body: string; status?: number; sse?: boolean }) {
  const calls: Call[] = [];
  const fetchImpl = (async (input: string | URL | Request, init?: RequestInit) => {
    const url = String(input);
    const body =
      typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : undefined;
    const call = { url, body };
    calls.push(call);
    const reply = handler(call);
    const text = reply.sse ? `event: message\ndata: ${reply.body}\n\n` : reply.body;
    return new Response(text, {
      status: reply.status ?? 200,
      headers: { "content-type": reply.sse ? "text/event-stream" : "application/json" },
    });
  }) as typeof fetch;
  return { fetchImpl, calls };
}

function clientOf(fetchImpl: typeof fetch) {
  return createHttpDocClient({
    apiKey: "robot-key",
    baseUrl: "https://robot.test/mcp/v2/bot/doc",
    fetchImpl,
    pollIntervalMs: 0,
    maxPolls: 2,
    sleepImpl: async () => {},
  });
}

function toolName(call: Call): string {
  return String((call.body?.params as { name?: string } | undefined)?.name ?? "");
}

function toolArgs(call: Call): Record<string, unknown> {
  return ((call.body?.params as { arguments?: Record<string, unknown> } | undefined)?.arguments ??
    {}) as Record<string, unknown>;
}

describe("HTTP 文档客户端（robot-doc v2 异步任务）", () => {
  test("读取成功：submit 拿 taskid，query 取正文", async () => {
    const { fetchImpl, calls } = stub((call) =>
      toolName(call) === "doc_contents_get_submit"
        ? { body: rpcBody({ taskid: "t1", errcode: 0, errmsg: "ok" }) }
        : {
            body: rpcBody({
              name: "周报",
              content: "# 标题\n正文",
              update_time: "1760000000000",
            }),
          },
    );

    const result = await clientOf(fetchImpl).readDoc({ docId: "d1" });

    expect(result).toEqual({
      docId: "d1",
      title: "周报",
      content: "# 标题\n正文",
      contentType: "markdown",
      updatedAt: new Date(1760000000000).toISOString(),
    });
    expect(calls).toHaveLength(2);
    expect(calls[0]!.url).toContain("apikey=robot-key");
    expect(toolName(calls[0]!)).toBe("doc_contents_get_submit");
    expect(toolArgs(calls[0]!)).toMatchObject({ docid: "d1", content_type: "markdown" });
    expect(toolName(calls[1]!)).toBe("doc_contents_get_query");
    expect(toolArgs(calls[1]!)).toMatchObject({ taskid: "t1" });
  });

  test("任务未完成时继续轮询，完成后返回正文", async () => {
    let queries = 0;
    const { fetchImpl, calls } = stub((call) => {
      if (toolName(call) === "doc_contents_get_submit") {
        return { body: rpcBody({ taskid: "t1", errcode: 0 }) };
      }
      queries += 1;
      return queries === 1
        ? { body: rpcBody({ errcode: 0, errmsg: "任务执行中" }) }
        : { body: rpcBody({ name: "长文", content: "最终正文" }) };
    });

    const result = await clientOf(fetchImpl).readDoc({ docId: "d2" });

    expect(result.content).toBe("最终正文");
    expect(calls).toHaveLength(3);
  });

  test("兼容 SSE 响应帧", async () => {
    const { fetchImpl } = stub((call) =>
      toolName(call) === "doc_contents_get_submit"
        ? { body: rpcBody({ taskid: "t2" }), sse: true }
        : { body: rpcBody({ content: "SSE 正文" }), sse: true },
    );
    const result = await clientOf(fetchImpl).readDoc({ docId: "d3" });
    expect(result.content).toBe("SSE 正文");
  });

  test("正文为纯 Markdown 文本时直接返回", async () => {
    const { fetchImpl } = stub((call) =>
      toolName(call) === "doc_contents_get_submit"
        ? { body: rpcBody({ taskid: "t3" }) }
        : { body: rpcBody("# 纯文本正文") },
    );
    const result = await clientOf(fetchImpl).readDoc({ docId: "d4" });
    expect(result).toEqual({ docId: "d4", title: "", content: "# 纯文本正文", contentType: "markdown" });
  });

  test("无读取权限映射为 FORBIDDEN_RESOURCE", async () => {
    const { fetchImpl } = stub(() => ({
      body: rpcBody({ errcode: 640008, errmsg: "机器人创建者暂未加入文档" }),
    }));
    await expect(clientOf(fetchImpl).readDoc({ docId: "d5" })).rejects.toMatchObject({
      code: "FORBIDDEN_RESOURCE",
    });
  });

  test("apikey 无效时按 HTTP 403 映射", async () => {
    const { fetchImpl } = stub(() => ({ body: "forbidden", status: 403 }));
    await expect(clientOf(fetchImpl).readDoc({ docId: "d6" })).rejects.toMatchObject({
      code: "FORBIDDEN_RESOURCE",
    });
  });

  test("轮询超过上限返回 WECOM_API_ERROR", async () => {
    const { fetchImpl } = stub((call) =>
      toolName(call) === "doc_contents_get_submit"
        ? { body: rpcBody({ taskid: "t4" }) }
        : { body: rpcBody({ errcode: 0, errmsg: "任务执行中" }) },
    );
    await expect(clientOf(fetchImpl).readDoc({ docId: "d7" })).rejects.toMatchObject({
      code: "WECOM_API_ERROR",
    });
  });

  test("工具返回 isError 文本时抛稳定错误", async () => {
    const { fetchImpl } = stub(() => ({ body: rpcBody("文档不存在", true) }));
    const error = await clientOf(fetchImpl)
      .readDoc({ docId: "d8" })
      .catch((err: unknown) => err);
    expect(error).toBeInstanceOf(ServiceError);
    expect((error as ServiceError).code).toBe("WECOM_API_ERROR");
  });

  test("智能文档读取返回 page_id 与 pages", async () => {
    const { fetchImpl } = stub((call) =>
      toolName(call) === "smartpage_pages_get"
        ? {
            body: rpcBody({
              doc_title: "测试",
              url: "https://doc.weixin.qq.com/smartpage/a1_x",
              pages: [{ page_id: "p1", page_name: "首页", content: "# 正文" }],
            }),
          }
        : { body: rpcBody({}) },
    );
    const result = await clientOf(fetchImpl).readDoc({ docId: "a1_x" });
    expect(result).toMatchObject({
      docId: "a1_x",
      title: "测试",
      pageId: "p1",
      url: "https://doc.weixin.qq.com/smartpage/a1_x",
      pages: [{ pageId: "p1", title: "首页", content: "# 正文" }],
    });
  });

  test("智能文档首屏是标题页时，继续向后取到正文页", async () => {
    const { fetchImpl, calls } = stub((call) => {
      if (toolName(call) !== "smartpage_pages_get") return { body: rpcBody({}) };
      const args = toolArgs(call);
      if (!args.page_id) {
        return {
          body: rpcBody({
            doc_title: "链路验证",
            url: "https://doc.weixin.qq.com/smartpage/a1_x",
            pages: [
              { page_id: "root", page_name: "链路验证" },
              { page_id: "p2", page_name: "正文" },
            ],
          }),
        };
      }
      if (args.page_id === "root") {
        return {
          body: rpcBody({ pages: [{ page_id: "root", page_name: "链路验证", content_file_inner: "" }] }),
        };
      }
      return {
        body: rpcBody({
          pages: [{ page_id: "p2", page_name: "正文", content_file_inner: "这是正文" }],
        }),
      };
    });

    const result = await clientOf(fetchImpl).readDoc({ docId: "a1_x" });
    expect(result.content).toBe("这是正文");
    expect(result.pageId).toBe("p2");
    expect(result.pages?.find((page) => page.pageId === "p2")?.content).toBe("这是正文");
    expect(calls.filter((call) => toolName(call) === "smartpage_pages_get")).toHaveLength(3);
  });

  test("创建智能文档后写入初始内容", async () => {
    const { fetchImpl, calls } = stub((call) => {
      if (toolName(call) === "smartpage_create") {
        return {
          body: rpcBody({
            docid: "a1_new",
            url: "https://doc.weixin.qq.com/smartpage/a1_new",
            pages: [{ page_id: "p1", page_name: "首页" }],
          }),
        };
      }
      return { body: rpcBody({ errcode: 0, errmsg: "ok" }) };
    });
    const result = await clientOf(fetchImpl).createDoc!({
      docType: "smartpage",
      name: "周报",
      content: "# 本周进展",
    });
    expect(result).toMatchObject({
      docId: "a1_new",
      pageId: "p1",
      url: "https://doc.weixin.qq.com/smartpage/a1_new",
    });
    expect(calls.map(toolName)).toEqual(["smartpage_create", "smartpage_pages_append"]);
    expect(toolArgs(calls[1]!)).toMatchObject({
      docid: "a1_new",
      page_id: "p1",
      content: { markdown: "# 本周进展" },
      content_type: "markdown",
    });
  });

  test("创建普通文档走 doc_create", async () => {
    const { fetchImpl, calls } = stub(() => ({
      body: rpcBody({ docid: "w3_new", url: "https://doc.weixin.qq.com/doc/w3_new" }),
    }));
    const result = await clientOf(fetchImpl).createDoc!({
      docType: "doc",
      name: "会议纪要",
      content: "正文",
    });
    expect(result).toMatchObject({ docId: "w3_new" });
    expect(toolName(calls[0]!)).toBe("doc_create");
    expect(toolArgs(calls[0]!)).toMatchObject({
      doc_name: "会议纪要",
      doc_type: "doc",
      content: "正文",
    });
  });

  test("编辑 Word / 智能文档 / 表格分别调用对应工具", async () => {
    const { fetchImpl, calls } = stub(() => ({
      body: rpcBody({ errcode: 0, errmsg: "ok" }),
    }));
    const client = clientOf(fetchImpl);
    await client.editDoc!({ docId: "w3_x", target: "doc", operation: "overwrite", content: "新正文" });
    await client.editDoc!({
      docId: "a1_x",
      target: "smartpage",
      operation: "append",
      pageId: "p1",
      content: "补充",
    });
    await client.editDoc!({
      docId: "w3_sheet",
      target: "sheet",
      operation: "range_update",
      sheetId: "s1",
      gridData: { rows: [] },
    });
    expect(calls.map(toolName)).toEqual([
      "doc_contents_overwrite",
      "smartpage_pages_append",
      "sheet_contents_update",
    ]);
    expect(toolArgs(calls[1]!)).toMatchObject({
      docid: "a1_x",
      page_id: "p1",
      content: { markdown: "补充" },
    });
    expect(toolArgs(calls[2]!)).toMatchObject({ docid: "w3_sheet", sheet_id: "s1" });
  });

  test("添加协作者使用官方 add_member_list 结构", async () => {
    const { fetchImpl, calls } = stub(() => ({
      body: rpcBody({ errcode: 0, errmsg: "ok" }),
    }));
    const result = await clientOf(fetchImpl).shareDoc!({
      docId: "a1_x",
      members: [
        { userid: "zhangsan", permission: "edit" },
        { userid: "lisi" },
      ],
    });
    expect(result).toMatchObject({ docId: "a1_x", added: 2 });
    expect(toolName(calls[0]!)).toBe("doc_members_update");
    expect(toolArgs(calls[0]!)).toMatchObject({
      docid: "a1_x",
      add_member_list: {
        items: [
          { userid: "zhangsan", user_auth: "edit", user_type: "user" },
          { userid: "lisi", user_auth: "read", user_type: "user" },
        ],
      },
    });
  });

  test("搜索文档解析 items 与 next_cursor", async () => {
    const { fetchImpl, calls } = stub(() => ({
      body: rpcBody({
        items: [
          {
            docid: "a1_x",
            doc_type: "smartpage",
            title: "周报",
            url: "https://doc.weixin.qq.com/smartpage/a1_x",
            excerpt: "本周进展",
          },
        ],
        next_cursor: "c2",
      }),
    }));
    const result = await clientOf(fetchImpl).searchDocs!({ keywords: ["周报"] });
    expect(result).toMatchObject({
      nextCursor: "c2",
      items: [
        {
          docId: "a1_x",
          type: "smartpage",
          title: "周报",
          excerpt: "本周进展",
        },
      ],
    });
    expect(toolName(calls[0]!)).toBe("doc_search");
  });

  test("搜索透传创建者、浏览者、时间窗与排序参数", async () => {
    const { fetchImpl, calls } = stub(() => ({ body: rpcBody({ items: [] }) }));
    await clientOf(fetchImpl).searchDocs!({
      keywords: ["周报"],
      limit: 20,
      docTypes: ["doc"],
      creators: ["wo_a"],
      visitors: ["wo_b"],
      createdAfter: "2026-10-28 00:00:00",
      createdBefore: "2026-11-04 23:59:59",
      openedAfter: "2026-11-01 00:00:00",
      openedBefore: "2026-11-04 23:59:59",
      sortBy: "create_time",
    });

    expect(toolName(calls[0]!)).toBe("doc_search");
    expect(toolArgs(calls[0]!)).toMatchObject({
      keywords: ["周报"],
      limit: 20,
      doc_types: ["doc"],
      creator_userids: ["wo_a"],
      visitor_userids: ["wo_b"],
      created_after: "2026-10-28 00:00:00",
      created_before: "2026-11-04 23:59:59",
      opened_after: "2026-11-01 00:00:00",
      opened_before: "2026-11-04 23:59:59",
      sort_by: "create_time",
    });
  });
});

describe("HTTP 文档客户端（智能文档导入 / 页面树 / block / 上传 / 数据表）", () => {
  test("导入：submit 拿 taskid，query 轮询到完成后返回 docid", async () => {
    let queries = 0;
    const { fetchImpl, calls } = stub((call) => {
      if (toolName(call) === "smartpage_import_submit") {
        return { body: rpcBody({ taskid: "imp1", errcode: 0 }) };
      }
      queries += 1;
      return queries === 1
        ? { body: rpcBody({ status: "processing" }) }
        : {
            body: rpcBody({
              status: "success",
              docid: "a1_new",
              doc_title: "项目周报",
              url: "https://doc.weixin.qq.com/smartpage/a1_new",
            }),
          };
    });

    const result = await clientOf(fetchImpl).importDoc!({
      name: "项目周报",
      content: "# 本周进展",
    });

    expect(result).toMatchObject({
      docId: "a1_new",
      title: "项目周报",
      url: "https://doc.weixin.qq.com/smartpage/a1_new",
      taskId: "imp1",
    });
    expect(calls.map(toolName)).toEqual([
      "smartpage_import_submit",
      "smartpage_import_query",
      "smartpage_import_query",
    ]);
    expect(toolArgs(calls[0]!)).toMatchObject({
      name: "项目周报",
      content: "# 本周进展",
      content_type: "markdown",
    });
    expect(toolArgs(calls[1]!)).toMatchObject({ taskid: "imp1" });
  });

  test("导入：提交接口同步返回 docid 时不再轮询", async () => {
    const { fetchImpl, calls } = stub(() => ({
      body: rpcBody({ docid: "a1_sync", doc_title: "同步导入" }),
    }));
    const result = await clientOf(fetchImpl).importDoc!({ name: "同步导入", content: "正文" });
    expect(result).toMatchObject({ docId: "a1_sync", title: "同步导入" });
    expect(calls.map(toolName)).toEqual(["smartpage_import_submit"]);
  });

  test("导入：轮询超过上限返回 WECOM_API_ERROR", async () => {
    const { fetchImpl } = stub((call) =>
      toolName(call) === "smartpage_import_submit"
        ? { body: rpcBody({ taskid: "imp2" }) }
        : { body: rpcBody({ status: "processing" }) },
    );
    await expect(
      clientOf(fetchImpl).importDoc!({ name: "超时", content: "正文" }),
    ).rejects.toMatchObject({ code: "WECOM_API_ERROR" });
  });

  test("导入：content 与 file_path 都为空时直接拒绝", async () => {
    const { fetchImpl, calls } = stub(() => ({ body: rpcBody({}) }));
    await expect(clientOf(fetchImpl).importDoc!({ name: "空" })).rejects.toMatchObject({
      code: "INVALID_REQUEST",
    });
    expect(calls).toHaveLength(0);
  });

  test("页面树：create_page 转成官方入参", async () => {
    const { fetchImpl, calls } = stub(() => ({
      body: rpcBody({
        page_id: "p2",
        page_title: "子页面",
        page_url: "https://doc.weixin.qq.com/smartpage/a1_x?page=p2",
      }),
    }));
    const result = await clientOf(fetchImpl).updatePages!({
      docId: "a1_x",
      createPage: { pageName: "子页面", parentPageId: "p1", index: 0 },
    });
    expect(result).toMatchObject({ docId: "a1_x", operation: "create_page", pageId: "p2" });
    expect(toolName(calls[0]!)).toBe("smartpage_pages_update");
    expect(toolArgs(calls[0]!)).toMatchObject({
      docid: "a1_x",
      create_page: { page_name: "子页面", parent_page_id: "p1", index: 0 },
    });
  });

  test("页面树：单次只允许一种操作，layout 需合法", async () => {
    const { fetchImpl, calls } = stub(() => ({ body: rpcBody({}) }));
    const client = clientOf(fetchImpl);
    await expect(
      client.updatePages!({
        docId: "a1_x",
        deletePage: { pageId: "p1" },
        renamePage: { pageId: "p1", newName: "新名" },
      }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
    await expect(
      client.updatePages!({
        docId: "a1_x",
        updatePageLayout: { pageId: "p1", layout: "wide" as "default" },
      }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
    expect(calls).toHaveLength(0);
  });

  test("block：delete 传 block_ids，insertBefore 传 block_id + mdx", async () => {
    const { fetchImpl, calls } = stub(() => ({
      body: rpcBody({ status: "success", deleted_block_ids: ["b1", "b2"] }),
    }));
    const client = clientOf(fetchImpl);
    await client.updateBlocks!({
      docId: "a1_x",
      pageId: "p1",
      method: "delete",
      blockIds: ["b1", "b2"],
    });
    await client.updateBlocks!({
      docId: "a1_x",
      pageId: "p1",
      method: "insertBefore",
      blockId: "b3",
      mdx: "## 新增段落",
    });

    expect(toolName(calls[0]!)).toBe("smartpage_blocks_update");
    expect(toolArgs(calls[0]!)).toMatchObject({
      docid: "a1_x",
      page_id: "p1",
      method: "delete",
      block_ids: ["b1", "b2"],
    });
    expect(toolArgs(calls[1]!)).toMatchObject({
      method: "insertBefore",
      block_id: "b3",
      mdx: "## 新增段落",
    });
  });

  test("block：delete 缺 block_ids / insertBefore 缺 block_id 时拒绝", async () => {
    const { fetchImpl, calls } = stub(() => ({ body: rpcBody({}) }));
    const client = clientOf(fetchImpl);
    await expect(
      client.updateBlocks!({ docId: "a1_x", pageId: "p1", method: "delete" }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
    await expect(
      client.updateBlocks!({ docId: "a1_x", pageId: "p1", method: "insertBefore", mdx: "x" }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
    expect(calls).toHaveLength(0);
  });

  test("上传：图片走 images、文件走 files，优先 file_path", async () => {
    const { fetchImpl, calls } = stub(() => ({
      body: rpcBody({ url: "https://w.qpic.cn/img.png" }),
    }));
    const client = clientOf(fetchImpl);
    const image = await client.uploadDocFile!({
      docId: "a1_x",
      kind: "image",
      filePath: "/tmp/a.png",
    });
    await client.uploadDocFile!({ docId: "a1_x", kind: "file", mediaId: "m1" });

    expect(image).toEqual({ docId: "a1_x", url: "https://w.qpic.cn/img.png" });
    expect(calls.map(toolName)).toEqual(["smartpage_images_upload", "smartpage_files_upload"]);
    expect(toolArgs(calls[0]!)).toMatchObject({ docid: "a1_x", file_path: "/tmp/a.png" });
    expect(toolArgs(calls[1]!)).toMatchObject({ docid: "a1_x", media_id: "m1" });
  });

  test("上传：file_path 与 media_id 都为空时拒绝", async () => {
    const { fetchImpl, calls } = stub(() => ({ body: rpcBody({}) }));
    await expect(
      clientOf(fetchImpl).uploadDocFile!({ docId: "a1_x", kind: "image" }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
    expect(calls).toHaveLength(0);
  });

  test("数据表：解析 database_info 并透传 table_name", async () => {
    const { fetchImpl, calls } = stub(() => ({
      body: rpcBody({
        database_info: {
          id: "db1",
          tables: [
            { id: "t1", name: "任务" },
            { id: "t2", name: "成员" },
          ],
        },
      }),
    }));
    const result = await clientOf(fetchImpl).getDocDatabases!({
      docId: "a1_x",
      tableName: "任务",
    });
    expect(result).toEqual({
      docId: "a1_x",
      databaseId: "db1",
      tables: [
        { id: "t1", name: "任务" },
        { id: "t2", name: "成员" },
      ],
    });
    expect(toolName(calls[0]!)).toBe("smartpage_databases_get");
    expect(toolArgs(calls[0]!)).toMatchObject({ docid: "a1_x", table_name: "任务" });
  });

  test("上游 10021（字段名不被接受）映射为 INVALID_REQUEST", async () => {
    const { fetchImpl } = stub(() => ({
      body: rpcBody({ errcode: 10021, errmsg: "unknown field task_id" }),
    }));
    await expect(
      clientOf(fetchImpl).getDocDatabases!({ docId: "a1_x" }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
  });
});
