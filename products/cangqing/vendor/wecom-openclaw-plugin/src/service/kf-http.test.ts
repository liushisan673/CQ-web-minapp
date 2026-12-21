import { describe, expect, test } from "vitest";
import { createHttpKfClient } from "./kf-http.js";

type Call = { url: string; body?: Record<string, unknown> };

function stub(handler: (call: Call) => unknown) {
  const calls: Call[] = [];
  const fetchImpl = (async (input: string | URL | Request, init?: RequestInit) => {
    const url = String(input);
    const body =
      typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : undefined;
    const call = { url, body };
    calls.push(call);
    return new Response(JSON.stringify(handler(call)), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
  return { fetchImpl, calls };
}

function clientOf(fetchImpl: typeof fetch) {
  return createHttpKfClient({
    corpId: "corp",
    secret: "kf_secret",
    baseUrl: "https://qy.test",
    fetchImpl,
    now: () => 1000,
  });
}

const TOKEN_OK = { errcode: 0, access_token: "tok", expires_in: 7200 };

describe("HTTP 微信客服客户端", () => {
  test("查询会话状态：token 与状态接口参数正确", async () => {
    const { fetchImpl, calls } = stub((call) => {
      if (call.url.includes("/cgi-bin/gettoken")) return TOKEN_OK;
      return { errcode: 0, service_state: 2, servicer_userid: "servicer1" };
    });

    const state = await clientOf(fetchImpl).getServiceState({
      openKfId: "kf_1",
      externalUserId: "ext_1",
    });

    expect(state).toEqual({ serviceState: 2, servicerUserId: "servicer1" });
    expect(calls[0]!.url).toContain("corpsecret=kf_secret");
    expect(calls[1]!.url).toContain("/cgi-bin/kf/service_state/get?access_token=tok");
    expect(calls[1]!.body).toEqual({ open_kfid: "kf_1", external_userid: "ext_1" });
  });

  test("获取客服账号列表：返回 open_kf_id 与名称", async () => {
    const { fetchImpl, calls } = stub((call) => {
      if (call.url.includes("/cgi-bin/gettoken")) return TOKEN_OK;
      return {
        errcode: 0,
        account_list: [
          { open_kfid: "wk_1", name: "售后客服", avatar: "https://avatar/1" },
          { open_kfid: "wk_2", name: "售前客服" },
        ],
      };
    });

    const accounts = await clientOf(fetchImpl).listAccounts({ offset: 0, limit: 100 });

    expect(accounts).toEqual([
      { openKfId: "wk_1", name: "售后客服", avatar: "https://avatar/1" },
      { openKfId: "wk_2", name: "售前客服" },
    ]);
    expect(calls[1]!.url).toContain("/cgi-bin/kf/account/list?access_token=tok");
    expect(calls[1]!.url).toContain("offset=0");
    expect(calls[1]!.url).toContain("limit=100");
    expect(calls[1]!.body).toBeUndefined();
  });

  test("发送文本：复用 token 并构造 send_msg 请求", async () => {
    const { fetchImpl, calls } = stub((call) => {
      if (call.url.includes("/cgi-bin/gettoken")) return TOKEN_OK;
      return { errcode: 0, msgid: "msg_1" };
    });

    const result = await clientOf(fetchImpl).sendText({
      openKfId: "kf_1",
      externalUserId: "ext_1",
      text: "你好",
    });

    expect(result).toEqual({ msgId: "msg_1" });
    expect(calls[1]!.url).toContain("/cgi-bin/kf/send_msg?access_token=tok");
    expect(calls[1]!.body).toEqual({
      touser: "ext_1",
      open_kfid: "kf_1",
      msgtype: "text",
      text: { content: "你好" },
    });
  });

  test("发送媒体：msgtype 与媒体体按类型构造，video 带标题描述", async () => {
    const { fetchImpl, calls } = stub((call) => {
      if (call.url.includes("/cgi-bin/gettoken")) return TOKEN_OK;
      return { errcode: 0, msgid: "msg_media_1" };
    });
    const client = clientOf(fetchImpl);

    const image = await client.sendMedia({
      openKfId: "kf_1",
      externalUserId: "ext_1",
      mediaType: "image",
      mediaId: "mm_1",
    });
    expect(image).toEqual({ msgId: "msg_media_1" });
    expect(calls[1]!.body).toEqual({
      touser: "ext_1",
      open_kfid: "kf_1",
      msgtype: "image",
      image: { media_id: "mm_1" },
    });

    const video = await client.sendMedia({
      openKfId: "kf_1",
      externalUserId: "ext_1",
      mediaType: "video",
      mediaId: "mm_2",
      title: "演示",
      description: "产品演示视频",
    });
    expect(calls[2]!.body).toEqual({
      touser: "ext_1",
      open_kfid: "kf_1",
      msgtype: "video",
      video: { media_id: "mm_2", title: "演示", description: "产品演示视频" },
    });
  });

  test("发送媒体：空 media_id 与非法类型在本地拒绝", async () => {
    const { fetchImpl, calls } = stub(() => TOKEN_OK);
    await expect(
      clientOf(fetchImpl).sendMedia({
        openKfId: "kf_1",
        externalUserId: "ext_1",
        mediaType: "image",
        mediaId: "  ",
      }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
    await expect(
      clientOf(fetchImpl).sendMedia({
        openKfId: "kf_1",
        externalUserId: "ext_1",
        mediaType: "sticker" as never,
        mediaId: "mm_1",
      }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
    expect(calls).toHaveLength(0);
  });

  test("转人工缺少接待人时在本地拒绝", async () => {
    const { fetchImpl, calls } = stub(() => TOKEN_OK);
    await expect(
      clientOf(fetchImpl).transfer({
        openKfId: "kf_1",
        externalUserId: "ext_1",
        serviceState: 3,
      }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
    expect(calls).toHaveLength(0);
  });

  test("42001 自动刷新 token 后重试一次", async () => {
    let tokenCalls = 0;
    let stateCalls = 0;
    const { fetchImpl } = stub((call) => {
      if (call.url.includes("/cgi-bin/gettoken")) {
        tokenCalls += 1;
        return { ...TOKEN_OK, access_token: `tok_${tokenCalls}` };
      }
      stateCalls += 1;
      return stateCalls === 1 ? { errcode: 42001, errmsg: "expired" } : { errcode: 0, service_state: 1 };
    });

    const state = await clientOf(fetchImpl).getServiceState({
      openKfId: "kf_1",
      externalUserId: "ext_1",
    });

    expect(state.serviceState).toBe(1);
    expect(tokenCalls).toBe(2);
    expect(stateCalls).toBe(2);
  });

  test("同步客服消息：映射 msg_list 并限制 limit", async () => {
    const { fetchImpl, calls } = stub((call) => {
      if (call.url.includes("/cgi-bin/gettoken")) return TOKEN_OK;
      return {
        errcode: 0,
        next_cursor: "c1",
        has_more: true,
        msg_list: [
          {
            msgid: "m1",
            open_kfid: "kf_1",
            external_userid: "ext_1",
            origin: 3,
            msgtype: "text",
            text: { content: "你好" },
            send_time: 1760000000,
          },
          {
            msgid: "m2",
            open_kfid: "kf_1",
            external_userid: "ext_1",
            origin: 4,
            msgtype: "image",
          },
        ],
      };
    });

    const result = await clientOf(fetchImpl).syncMessages({
      cursor: "c0",
      token: "tk",
      limit: 5000,
    });

    expect(calls[1]!.url).toContain("/cgi-bin/kf/sync_msg?access_token=tok");
    expect(calls[1]!.body).toEqual({ cursor: "c0", token: "tk", limit: 1000 });
    expect(result).toMatchObject({
      nextCursor: "c1",
      hasMore: true,
      messages: [
        {
          msgId: "m1",
          openKfId: "kf_1",
          externalUserId: "ext_1",
          origin: 3,
          msgType: "text",
          text: "你好",
          sendTime: 1760000000,
        },
        {
          msgId: "m2",
          origin: 4,
          msgType: "image",
          text: "[图片]",
        },
      ],
    });
  });

  test("权限错误映射为 FORBIDDEN_RESOURCE", async () => {
    const { fetchImpl } = stub((call) => {
      if (call.url.includes("/cgi-bin/gettoken")) return TOKEN_OK;
      return { errcode: 48002, errmsg: "api forbidden" };
    });
    await expect(
      clientOf(fetchImpl).getServiceState({ openKfId: "kf_1", externalUserId: "ext_1" }),
    ).rejects.toMatchObject({ code: "FORBIDDEN_RESOURCE" });
  });

  test("未知会话状态按上游错误处理", async () => {
    const { fetchImpl } = stub((call) => {
      if (call.url.includes("/cgi-bin/gettoken")) return TOKEN_OK;
      return { errcode: 0, service_state: 9 };
    });
    await expect(
      clientOf(fetchImpl).getServiceState({ openKfId: "kf_1", externalUserId: "ext_1" }),
    ).rejects.toMatchObject({ code: "WECOM_API_ERROR" });
  });

  test("同步客服消息：媒体消息提取 media_id 与文件名", async () => {
    const { fetchImpl } = stub((call) => {
      if (call.url.includes("/cgi-bin/gettoken")) return TOKEN_OK;
      return {
        errcode: 0,
        next_cursor: "",
        has_more: false,
        msg_list: [
          {
            msgid: "m1",
            open_kfid: "kf_1",
            external_userid: "ext_1",
            origin: 3,
            msgtype: "image",
            image: { media_id: "mm_img" },
          },
          {
            msgid: "m2",
            open_kfid: "kf_1",
            external_userid: "ext_1",
            origin: 3,
            msgtype: "file",
            file: { media_id: "mm_file", filename: "报告.pdf" },
          },
          {
            msgid: "m3",
            open_kfid: "kf_1",
            external_userid: "ext_1",
            origin: 3,
            msgtype: "text",
            text: { content: "纯文本" },
          },
        ],
      };
    });

    const result = await clientOf(fetchImpl).syncMessages({ token: "tk", limit: 10 });
    expect(result.messages).toMatchObject([
      { msgId: "m1", msgType: "image", media: { mediaId: "mm_img", mediaType: "image" } },
      { msgId: "m2", msgType: "file", media: { mediaId: "mm_file", mediaType: "file", fileName: "报告.pdf" } },
      { msgId: "m3", msgType: "text", text: "纯文本" },
    ]);
    // toMatchObject 不校验多余键：文本消息不应带 media
    expect(result.messages[2]).not.toHaveProperty("media");
  });

  test("下载客服媒体：二进制响应带 content-type", async () => {
    const fetchImpl = (async (input: string | URL | Request) => {
      const url = String(input);
      if (url.includes("/cgi-bin/gettoken")) {
        return new Response(JSON.stringify(TOKEN_OK), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      expect(url).toContain("/cgi-bin/kf/media/get?access_token=tok");
      expect(url).toContain("media_id=mm_1");
      return new Response(Buffer.from([1, 2, 3, 4]), {
        status: 200,
        headers: { "content-type": "image/png" },
      });
    }) as typeof fetch;

    const result = await clientOf(fetchImpl).downloadMedia({ mediaId: "mm_1" });
    expect(result.buffer).toEqual(Buffer.from([1, 2, 3, 4]));
    expect(result.contentType).toBe("image/png");
  });

  test("下载客服媒体：JSON 错误映射服务错误", async () => {
    const { fetchImpl } = stub((call) => {
      if (call.url.includes("/cgi-bin/gettoken")) return TOKEN_OK;
      return { errcode: 40056, errmsg: "invalid media_id" };
    });
    await expect(clientOf(fetchImpl).downloadMedia({ mediaId: "bad" })).rejects.toMatchObject({
      code: "WECOM_API_ERROR",
    });
  });

  test("下载客服媒体：空 media_id 本地拒绝", async () => {
    const { fetchImpl } = stub(() => TOKEN_OK);
    await expect(clientOf(fetchImpl).downloadMedia({ mediaId: "  " })).rejects.toMatchObject({
      code: "INVALID_REQUEST",
    });
  });
});
