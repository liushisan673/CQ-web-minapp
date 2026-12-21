import { describe, expect, test } from "vitest";
import type { AuthContext } from "./auth.js";
import { openDatabase } from "./db.js";
import type { KfClient } from "./kf.js";
import {
  createKfCategoryTools,
  listKfToolActions,
  type KfBridges,
} from "./kf-tools.js";
import { Store } from "./store.js";

function makeAuth(scopes: string[]): AuthContext {
  return { callerId: "caller_1", scopes, requestId: "req_kf_tools" };
}

class FakeKf implements KfClient {
  calls: { path: string; body: Record<string, unknown>; method: "GET" | "POST" }[] = [];

  async getServiceState() {
    return { serviceState: 2 };
  }
  async sendText() {
    return {};
  }
  async sendMedia() {
    return {};
  }
  async transfer() {
    return { serviceState: 3 };
  }
  async syncMessages() {
    return { messages: [], nextCursor: "", hasMore: false };
  }
  async downloadMedia() {
    return { buffer: Buffer.from([]) };
  }
  async listAccounts() {
    return [];
  }
  async call(path: string, body: Record<string, unknown> = {}, method: "GET" | "POST" = "POST") {
    this.calls.push({ path, body, method });
    return { errcode: 0, errmsg: "ok", echo: path };
  }
}

function setup(options: { withClient?: boolean } = {}) {
  const store = new Store(openDatabase(":memory:"));
  const kf = new FakeKf();
  const bridged: { name: string; payload: Record<string, unknown> }[] = [];
  const bridge = (name: string) => async (payload: Record<string, unknown>) => {
    bridged.push({ name, payload });
    return { bridge: name, payload };
  };
  const bridges: KfBridges = {
    listAccounts: bridge("listAccounts"),
    getState: bridge("getState"),
    sendText: bridge("sendText"),
    sendMedia: bridge("sendMedia"),
    handoff: bridge("handoff"),
  };
  const tools = createKfCategoryTools(
    { store, ...(options.withClient === false ? {} : { kf }) },
    bridges,
  );
  const call = (
    toolName: string,
    args: Record<string, unknown>,
    scopes = ["kf.manage"],
  ) => {
    const tool = tools.find((item) => item.name === toolName)!;
    return tool.handler(args, { auth: makeAuth(scopes) });
  };
  return { store, kf, tools, bridged, call };
}

describe("chat-kf-* 工具", () => {
  test("六个工具按官方客服类拆分", () => {
    const actions = listKfToolActions();
    expect(Object.keys(actions)).toEqual([
      "chat-kf-account",
      "chat-kf-servicer",
      "chat-kf-session",
      "chat-kf-customer",
      "chat-kf-statistic",
      "chat-kf-knowledge",
    ]);
    expect(actions["chat-kf-account"]).toHaveLength(5);
    expect(actions["chat-kf-servicer"]).toHaveLength(3);
    expect(actions["chat-kf-session"]).toHaveLength(9);
    expect(actions["chat-kf-customer"]).toHaveLength(1);
    expect(actions["chat-kf-statistic"]).toHaveLength(2);
    expect(actions["chat-kf-knowledge"]).toHaveLength(8);
  });

  test("账号管理动作按官方路径透传", async () => {
    const { kf, call } = setup();
    await call("chat-kf-account", {
      action: "account_add",
      payload: { name: "售后客服", media_id: "MEDIA" },
    });
    await call("chat-kf-account", {
      action: "account_update",
      payload: { open_kfid: "wk_1", name: "新名字" },
    });
    await call("chat-kf-account", {
      action: "account_delete",
      payload: { open_kfid: "wk_1" },
    });
    await call("chat-kf-account", {
      action: "account_link",
      payload: { open_kfid: "wk_1", scene: "ad" },
    });

    expect(kf.calls.map((item) => `${item.method} ${item.path}`)).toEqual([
      "POST /cgi-bin/kf/account/add",
      "POST /cgi-bin/kf/account/update",
      "POST /cgi-bin/kf/account/del",
      "POST /cgi-bin/kf/add_contact_way",
    ]);
  });

  test("接待人员列表走 GET，增删走 POST 并校验成员或部门", async () => {
    const { kf, call } = setup();
    await call("chat-kf-servicer", {
      action: "servicer_list",
      payload: { open_kfid: "wk_1" },
    });
    await call("chat-kf-servicer", {
      action: "servicer_add",
      payload: { open_kfid: "wk_1", userid_list: ["zhangsan"] },
    });
    expect(kf.calls[0]).toMatchObject({ method: "GET", path: "/cgi-bin/kf/servicer/list" });
    expect(kf.calls[1]).toMatchObject({ method: "POST", path: "/cgi-bin/kf/servicer/add" });

    await expect(
      call("chat-kf-servicer", { action: "servicer_delete", payload: { open_kfid: "wk_1" } }),
    ).rejects.toThrow("userid_list / department_id_list");
  });

  test("会话类桥接动作复用既有内核", async () => {
    const { bridged, call } = setup();
    await call("chat-kf-session", {
      action: "service_state_get",
      payload: { open_kf_id: "wk_1", external_user_id: "ext_1" },
    });
    await call("chat-kf-session", {
      action: "send_text",
      payload: { open_kf_id: "wk_1", external_user_id: "ext_1", text: "你好" },
    });
    await call("chat-kf-session", {
      action: "send_media",
      payload: {
        open_kf_id: "wk_1",
        external_user_id: "ext_1",
        media_id: "mm_1",
        media_type: "image",
      },
    });
    await call("chat-kf-session", {
      action: "service_state_trans",
      payload: { open_kf_id: "wk_1", external_user_id: "ext_1", servicer_user_id: "servicer1" },
    });
    await call("chat-kf-account", { action: "account_list", payload: { limit: 10 } });

    expect(bridged.map((item) => item.name)).toEqual([
      "getState",
      "sendText",
      "sendMedia",
      "handoff",
      "listAccounts",
    ]);
    expect(bridged[1].payload).toMatchObject({ text: "你好" });
  });

  test("sync_msg / 欢迎语 / 升级服务 / 统计 / 知识库按官方路径透传", async () => {
    const { kf, call } = setup();
    await call("chat-kf-session", { action: "sync_msg", payload: { token: "tk", limit: 100 } });
    await call("chat-kf-session", {
      action: "send_welcome",
      payload: { code: "WELCOME", msgtype: "text", text: { content: "欢迎" } },
    });
    await call("chat-kf-session", {
      action: "upgrade_service",
      payload: { open_kfid: "wk_1", external_userid: "ext_1", upgrade_service: "up_1" },
    });
    await call("chat-kf-customer", {
      action: "customer_batchget",
      payload: { external_userid_list: ["ext_1"] },
    });
    await call("chat-kf-statistic", {
      action: "corp_statistic",
      payload: { start_time: 1760000000, end_time: 1760086400 },
    });
    await call("chat-kf-knowledge", {
      action: "knowledge_intent_add",
      payload: { group_id: "g1", question: "怎么退货", answers: ["在订单页申请"] },
    });

    expect(kf.calls.map((item) => item.path)).toEqual([
      "/cgi-bin/kf/sync_msg",
      "/cgi-bin/kf/send_msg_on_event",
      "/cgi-bin/kf/customer/upgrade_service",
      "/cgi-bin/kf/customer/batchget",
      "/cgi-bin/kf/get_corp_statistic",
      "/cgi-bin/kf/knowledge/add_intent",
    ]);
  });

  test("缺必填参数时不发请求", async () => {
    const { kf, bridged, call } = setup();
    await expect(
      call("chat-kf-account", { action: "account_add", payload: { name: "客服" } }),
    ).rejects.toThrow("media_id");
    await expect(
      call("chat-kf-session", { action: "send_welcome", payload: { code: "C" } }),
    ).rejects.toThrow("msgtype");
    await expect(
      call("chat-kf-statistic", { action: "corp_statistic", payload: { start_time: 1 } }),
    ).rejects.toThrow("end_time");
    await expect(
      call("chat-kf-knowledge", { action: "knowledge_intent_add", payload: { group_id: "g1" } }),
    ).rejects.toThrow("question");
    expect(kf.calls).toHaveLength(0);
    expect(bridged).toHaveLength(0);
  });

  test("scope 不足时拒绝并留痕", async () => {
    const { call, store } = setup();
    await expect(
      call(
        "chat-kf-account",
        { action: "account_add", payload: { name: "客服", media_id: "M" } },
        [],
      ),
    ).rejects.toThrow("kf.manage");
    const audits = store.listAudit({ requestId: "req_kf_tools", limit: 20 });
    expect(
      audits.some((item) => item.action === "KF_ACCOUNT_ADD" && item.result === "REJECTED"),
    ).toBe(true);
  });

  test("未配置客服客户端时返回 KF_UNAVAILABLE", async () => {
    const { call } = setup({ withClient: false });
    await expect(
      call("chat-kf-account", { action: "account_delete", payload: { open_kfid: "wk_1" } }),
    ).rejects.toMatchObject({ code: "KF_UNAVAILABLE" });
  });
});
