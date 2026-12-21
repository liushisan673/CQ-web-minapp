import { describe, expect, test } from "vitest";
import { createHttpDirectoryClient } from "./directory-http.js";

type StubCall = { url: URL };

function stub(handler: (url: URL) => Record<string, unknown>) {
  const calls: StubCall[] = [];
  const fetchImpl = (async (input: string | URL | Request) => {
    const url = new URL(String(input));
    calls.push({ url });
    return new Response(JSON.stringify(handler(url)), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
  return { fetchImpl, calls };
}

function clientOf(fetchImpl: typeof fetch, extra: { nowImpl?: () => number } = {}) {
  const tokenCalls: boolean[] = [];
  const client = createHttpDirectoryClient({
    corpId: "ww_test",
    appSecret: "secret",
    tokenProvider: async (forceRefresh?: boolean) => {
      tokenCalls.push(Boolean(forceRefresh));
      return "token_1";
    },
    fetchImpl,
    ...(extra.nowImpl ? { nowImpl: extra.nowImpl } : {}),
  });
  return { client, tokenCalls };
}

describe("HTTP 通讯录客户端", () => {
  test("按姓名搜索：枚举部门成员并返回 userid", async () => {
    const { fetchImpl, calls } = stub((url) => {
      if (url.pathname === "/cgi-bin/department/list") {
        return { errcode: 0, department: [{ id: 1, name: "总部", parentid: 0 }] };
      }
      if (url.pathname === "/cgi-bin/user/simplelist") {
        return {
          errcode: 0,
          userlist: [
            { userid: "LiuJiaHui", name: "刘佳辉", department: [1] },
            { userid: "zhangsan", name: "张三", department: [1] },
          ],
        };
      }
      return { errcode: 0 };
    });
    const { client } = clientOf(fetchImpl);

    const users = await client.searchUsers("刘", 10);

    expect(users).toEqual([{ userid: "LiuJiaHui", name: "刘佳辉", department_ids: [1] }]);
    expect(calls[0]!.url.pathname).toBe("/cgi-bin/department/list");
    expect(calls.some((call) => call.url.searchParams.get("department_id") === "1")).toBe(true);
    expect(calls[0]!.url.searchParams.get("access_token")).toBe("token_1");
  });

  test("索引缓存：TTL 内不重复请求通讯录", async () => {
    let now = 1_000;
    const { fetchImpl, calls } = stub((url) => {
      if (url.pathname === "/cgi-bin/department/list") {
        return { errcode: 0, department: [{ id: 1, name: "总部", parentid: 0 }] };
      }
      return { errcode: 0, userlist: [{ userid: "LiuJiaHui", name: "刘佳辉", department: [1] }] };
    });
    const { client } = clientOf(fetchImpl, { nowImpl: () => now });

    await client.searchUsers("刘", 10);
    const firstCount = calls.length;
    now += 60_000;
    await client.searchUsers("刘", 10);

    expect(calls.length).toBe(firstCount);
  });

  test("成员详情对手机号与邮箱脱敏", async () => {
    const { fetchImpl } = stub((url) => {
      if (url.pathname === "/cgi-bin/user/get") {
        return {
          errcode: 0,
          userid: "LiuJiaHui",
          name: "刘佳辉",
          department: [1, 2],
          mobile: "13812345678",
          email: "liujiahui@example.com",
          position: "产品经理",
          status: 1,
        };
      }
      return { errcode: 0 };
    });
    const { client } = clientOf(fetchImpl);

    const user = await client.getUser("LiuJiaHui");

    expect(user.mobile).toBe("138****5678");
    expect(user.email).toBe("l***@example.com");
    expect(user.department_ids).toEqual([1, 2]);
  });

  test("部门与标签列表映射", async () => {
    const { fetchImpl } = stub((url) => {
      if (url.pathname === "/cgi-bin/department/list") {
        return { errcode: 0, department: [{ id: 2, name: "研发部", parentid: 1, order: 10 }] };
      }
      if (url.pathname === "/cgi-bin/tag/list") {
        return { errcode: 0, taglist: [{ tagid: 7, tagname: "管理层" }] };
      }
      return { errcode: 0 };
    });
    const { client } = clientOf(fetchImpl);

    expect(await client.listDepartments()).toEqual([
      { id: 2, name: "研发部", parent_id: 1, order: 10 },
    ]);
    expect(await client.listTags()).toEqual([{ id: 7, name: "管理层" }]);
  });

  test("缺少通讯录权限映射为 FORBIDDEN_SCOPE", async () => {
    const { fetchImpl } = stub(() => ({ errcode: 60011, errmsg: "no privilege to access contact" }));
    const { client } = clientOf(fetchImpl);

    await expect(client.searchUsers("刘", 10)).rejects.toMatchObject({
      code: "FORBIDDEN_SCOPE",
    });
  });

  test("token 失效时强刷并重试一次", async () => {
    let calls = 0;
    const fetchImpl = (async () => {
      calls += 1;
      const body = calls === 1 ? { errcode: 42001, errmsg: "access_token expired" } : { errcode: 0, department: [] };
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }) as typeof fetch;
    const { client, tokenCalls } = clientOf(fetchImpl);

    await client.listDepartments();

    expect(tokenCalls[0]).toBe(false);
    expect(tokenCalls).toContain(true);
    expect(calls).toBe(2);
  });
});
