import { WecomCrypto } from "@wecom/aibot-node-sdk";
import { describe, expect, test, vi } from "vitest";
import type { ServiceConfig } from "./config.js";
import type { CardActionInput } from "./confirmation.js";
import { openDatabase } from "./db.js";
import { InboundIngestor } from "./inbound.js";
import type { SmartSheetClient } from "./smartsheet.js";
import { Store } from "./store.js";
import {
  cancelPendingAction,
  confirmPendingAction,
  createBatchUpsertAction,
  createMessagePushAction,
  createTools,
  handleCardAction,
  PENDING_ACTION_TTL_MS,
} from "./tools.js";
import type { WeComClient } from "./wecom-client.js";

const CORP_ID = "ww_card_corp";
const TOKEN = "callback_token";
const AES_KEY = "c".repeat(43);
const APPROVER = "approver1";

const auth = {
  callerId: "ai-platform",
  scopes: ["smartsheet.write", "message.push", "admin.manage"],
  requestId: "req_card_1",
};

function makeConfig(overrides: Partial<ServiceConfig> = {}): ServiceConfig {
  return {
    enabled: true,
    host: "127.0.0.1",
    port: 0,
    dbPath: ":memory:",
    callbackPath: "/wecom/callback",
    tenantId: "tenant_1",
    corpId: CORP_ID,
    agentId: 1000002,
    appSecret: "app_secret",
    callbackToken: TOKEN,
    encodingAESKey: AES_KEY,
    dedupeTtlHours: 72,
    callbackMaxSkewSeconds: 300,
    maxInboundPerMinute: 30,
    subscriptionMaxAttempts: 5,
    subscriptionTimeoutMs: 2000,
    allowInsecureSubscriptions: true,
    callers: [],
    mcpStdioCaller: "local",
    confirmApprovers: [APPROVER],
    ...overrides,
  };
}

function setup(options: { config?: Partial<ServiceConfig>; cardError?: boolean } = {}) {
  const config = makeConfig(options.config);
  const store = new Store(openDatabase(":memory:"));
  const sendConfirmationCard = options.cardError
    ? vi.fn(async () => {
        throw new Error("card send failed");
      })
    : vi.fn(async () => {});
  const pushMessage = vi.fn(async () => ({ chunks: 1 }));
  const client = { sendConfirmationCard, pushMessage } as unknown as WeComClient;
  const upsertRecord = vi.fn(async (input: { recordId?: string }) => ({
    recordId: input.recordId ?? "rec_1",
    created: !input.recordId,
  }));
  const smartSheet = {
    queryRecords: vi.fn(async () => ({ records: [], nextCursor: null })),
    getRecord: vi.fn(async () => null),
    upsertRecord,
  } as unknown as SmartSheetClient;
  const deps = { config, store, client, smartSheet };
  return {
    config,
    store,
    client,
    smartSheet,
    deps,
    sendConfirmationCard,
    upsertRecord,
    pushMessage,
  };
}

async function createAction(
  deps: ReturnType<typeof setup>["deps"],
  key: string,
): Promise<{ actionId: string; error: unknown }> {
  const error = await createBatchUpsertAction(deps, auth, {
    docId: "doc_card",
    sheetTitle: "表1",
    items: [{ values: { 标题: "A" } }],
    idempotencyKey: key,
  }).catch((err: unknown) => err);
  const actionId = (error as { details?: { action_id?: string } }).details?.action_id;
  if (!actionId) throw new Error("未创建待确认操作");
  return { actionId, error };
}

function signedEvent(fromUser: string, eventKey: string, taskId?: string) {
  const wc = new WecomCrypto(TOKEN, AES_KEY, CORP_ID);
  const timestamp = String(Math.floor(Date.now() / 1000));
  const nonce = "nonce_card";
  const inner = `<xml>
<ToUserName><![CDATA[${CORP_ID}]]></ToUserName>
<FromUserName><![CDATA[${fromUser}]]></FromUserName>
<CreateTime>${timestamp}</CreateTime>
<MsgType><![CDATA[event]]></MsgType>
<Event><![CDATA[template_card_event]]></Event>
<EventKey><![CDATA[${eventKey}]]></EventKey>
${taskId ? `<TaskId><![CDATA[${taskId}]]></TaskId>` : ""}
<AgentID>1000002</AgentID>
</xml>`;
  const { encrypt, signature } = wc.encrypt(inner, timestamp, nonce);
  const body = `<xml><ToUserName><![CDATA[${CORP_ID}]]></ToUserName><Encrypt><![CDATA[${encrypt}]]></Encrypt></xml>`;
  const query = new URLSearchParams({ msg_signature: signature, timestamp, nonce });
  return { body, query };
}

describe("人工确认卡片与取消", () => {
  test("MCP 待确认列表、确认与取消形成闭环", async () => {
    const { deps, upsertRecord } = setup();
    const tools = createTools(deps);
    const listTool = tools.find((tool) => tool.name === "wecom-action")!;
    const confirmTool = tools.find((tool) => tool.name === "wecom-action")!;
    const cancelTool = tools.find((tool) => tool.name === "wecom-action")!;
    expect(listTool).toBeTruthy();
    expect(confirmTool).toBeTruthy();
    expect(cancelTool).toBeTruthy();

    const { actionId } = await createAction(deps, "idem_mcp_1");
    const listed = (await listTool.handler(
      { action: "list", payload: { status: "PENDING" } },
      { auth },
    )) as {
      count: number;
      items: { action_id: string; status: string }[];
    };
    expect(listed.count).toBe(1);
    expect(listed.items[0]).toMatchObject({ action_id: actionId, status: "PENDING" });

    const confirmed = (await confirmTool.handler(
      { action: "confirm", payload: { action_id: actionId } },
      { auth },
    )) as {
      status: string;
    };
    expect(confirmed.status).toBe("SUCCEEDED");
    expect(upsertRecord).toHaveBeenCalledTimes(1);

    const replay = (await confirmTool.handler(
      { action: "confirm", payload: { action_id: actionId } },
      { auth },
    )) as {
      status: string;
    };
    expect(replay.status).toBe("SUCCEEDED");
    expect(upsertRecord).toHaveBeenCalledTimes(1);

    const nonAdmin = { ...auth, scopes: ["smartsheet.write"] };
    await expect(
      listTool.handler({ action: "list", payload: {} }, { auth: nonAdmin }),
    ).rejects.toMatchObject({
      code: "FORBIDDEN_SCOPE",
    });
  });

  test("MCP 取消失败/成功路径可回放", async () => {
    const { deps } = setup();
    const tools = createTools(deps);
    const cancelTool = tools.find((tool) => tool.name === "wecom-action")!;
    const { actionId } = await createAction(deps, "idem_mcp_cancel");

    const first = (await cancelTool.handler(
      { action: "cancel", payload: { action_id: actionId } },
      { auth },
    )) as {
      status: string;
    };
    expect(first.status).toBe("CANCELED");

    const second = (await cancelTool.handler(
      { action: "cancel", payload: { action_id: actionId } },
      { auth },
    )) as {
      status: string;
    };
    expect(second.status).toBe("CANCELED");
  });

  test("未配置确认人时发送卡片跳过，但留下可观测审计", async () => {
    const { deps, store, sendConfirmationCard } = setup({ config: { confirmApprovers: [] } });
    await createAction(deps, "idem_no_approver");

    expect(sendConfirmationCard).not.toHaveBeenCalled();
    const audits = store.listAudit({ action: "CONFIRMATION_CARD_SKIPPED", limit: 10 });
    expect(audits).toHaveLength(1);
    expect(audits[0]).toMatchObject({ result: "SUCCESS" });
  });

  test("创建待确认操作时发送模板卡片，确认后执行", async () => {
    const { deps, store, sendConfirmationCard, upsertRecord } = setup();

    const { actionId, error } = await createAction(deps, "idem_card_1");

    expect(error).toMatchObject({ code: "CONFIRMATION_REQUIRED" });
    expect(sendConfirmationCard).toHaveBeenCalledTimes(1);
    expect(sendConfirmationCard.mock.calls[0]![0]).toMatchObject({
      toUsers: [APPROVER],
      actionId,
      action: "SMARTSHEET_BATCH_UPSERT",
    });
    expect(store.getPendingAction(actionId)?.status).toBe("PENDING");

    await handleCardAction(deps, {
      requestId: "cb_1",
      fromUser: APPROVER,
      actionId,
      decision: "confirm",
    });

    expect(upsertRecord).toHaveBeenCalledTimes(1);
    expect(store.getPendingAction(actionId)?.status).toBe("SUCCEEDED");
    const audits = store.listAudit({ limit: 50 }).map((row) => row.action);
    expect(audits).toContain("CONFIRMATION_CARD_SENT");
    expect(audits).toContain("ACTION_CONFIRM");
  });

  test("卡片回调只接受配置的确认人，并解析按钮 key", async () => {
    const { config, store } = setup();
    const calls: CardActionInput[] = [];
    const ingestor = new InboundIngestor(config, store, {
      onCardAction: (input) => {
        calls.push(input);
      },
    });

    const ok = signedEvent(APPROVER, "confirm:act_abc123", "act_abc123");
    expect(ingestor.handleCallback(ok.body, ok.query).body).toBe("success");
    expect(calls).toEqual([
      expect.objectContaining({
        fromUser: APPROVER,
        actionId: "act_abc123",
        decision: "confirm",
        taskId: "act_abc123",
      }),
    ]);

    const denied = signedEvent("stranger", "confirm:act_abc123", "act_abc123");
    expect(ingestor.handleCallback(denied.body, denied.query).body).toBe("success");
    expect(calls).toHaveLength(1);
    const audits = store.listAudit({ limit: 20 }).map((row) => row.action);
    expect(audits).toContain("CARD_ACTION_UNAUTHORIZED");
  });

  test("TaskId 与按钮 key 不一致时拒绝执行", async () => {
    const { config, store } = setup();
    const calls: CardActionInput[] = [];
    const ingestor = new InboundIngestor(config, store, {
      onCardAction: (input) => {
        calls.push(input);
      },
    });
    const mismatch = signedEvent(APPROVER, "confirm:act_abc123", "act_other");
    ingestor.handleCallback(mismatch.body, mismatch.query);
    expect(calls).toHaveLength(0);
    expect(store.listAudit({ limit: 20 }).map((row) => row.action)).toContain(
      "CARD_ACTION_TASK_MISMATCH",
    );
  });

  test("取消后重复取消回放，确认被拒绝", async () => {
    const { deps, store } = setup();
    const { actionId } = await createAction(deps, "idem_cancel_1");

    const first = cancelPendingAction({ config: deps.config, store }, auth, actionId);
    expect(first).toEqual({ action_id: actionId, status: "CANCELED" });
    expect(store.getPendingAction(actionId)?.status).toBe("CANCELED");

    const second = cancelPendingAction({ config: deps.config, store }, auth, actionId);
    expect(second.status).toBe("CANCELED");

    await expect(confirmPendingAction(deps, auth, actionId)).rejects.toMatchObject({
      code: "INVALID_REQUEST",
    });
  });

  test("无 admin.manage 不能取消", async () => {
    const { deps, store } = setup();
    const { actionId } = await createAction(deps, "idem_cancel_2");
    expect(() =>
      cancelPendingAction(
        { config: deps.config, store },
        { ...auth, scopes: ["smartsheet.write"] },
        actionId,
      ),
    ).toThrow(/admin\.manage/);
  });

  test("卡片发送失败不阻断待确认操作", async () => {
    const { deps, store } = setup({ cardError: true });
    const { actionId, error } = await createAction(deps, "idem_card_fail");

    expect(error).toMatchObject({ code: "CONFIRMATION_REQUIRED" });
    expect(store.getPendingAction(actionId)?.status).toBe("PENDING");
    const failed = store
      .listAudit({ limit: 50 })
      .find((row) => row.action === "CONFIRMATION_CARD_SENT");
    expect(failed?.result).toBe("FAILURE");
  });

  test("多确认人：首个确认执行，后续点击回放", async () => {
    const { deps, store, sendConfirmationCard, upsertRecord } = setup({
      config: { confirmApprovers: ["a1", "a2"] },
    });
    const { actionId } = await createAction(deps, "idem_multi_approver");

    expect(sendConfirmationCard.mock.calls[0]![0]).toMatchObject({ toUsers: ["a1", "a2"] });

    await handleCardAction(deps, {
      requestId: "cb_a1",
      fromUser: "a1",
      actionId,
      decision: "confirm",
    });
    await handleCardAction(deps, {
      requestId: "cb_a2",
      fromUser: "a2",
      actionId,
      decision: "confirm",
    });

    expect(upsertRecord).toHaveBeenCalledTimes(1);
    expect(store.getPendingAction(actionId)?.status).toBe("SUCCEEDED");
  });

  test("过期后卡片确认与取消都拒绝", async () => {
    const { deps, store, upsertRecord } = setup();
    const { actionId } = await createAction(deps, "idem_expired");
    store.expirePendingActions(
      new Date(Date.now() + PENDING_ACTION_TTL_MS + 1000).toISOString(),
    );

    await handleCardAction(deps, {
      requestId: "cb_expired_confirm",
      fromUser: APPROVER,
      actionId,
      decision: "confirm",
    });
    await handleCardAction(deps, {
      requestId: "cb_expired_cancel",
      fromUser: APPROVER,
      actionId,
      decision: "cancel",
    });

    expect(upsertRecord).not.toHaveBeenCalled();
    expect(store.getPendingAction(actionId)?.status).toBe("EXPIRED");
  });

  test("重复点击只执行一次", async () => {
    const { deps, store, upsertRecord } = setup();
    const { actionId } = await createAction(deps, "idem_duplicate_click");

    await handleCardAction(deps, {
      requestId: "cb_dup_1",
      fromUser: APPROVER,
      actionId,
      decision: "confirm",
    });
    await handleCardAction(deps, {
      requestId: "cb_dup_2",
      fromUser: APPROVER,
      actionId,
      decision: "confirm",
    });

    expect(upsertRecord).toHaveBeenCalledTimes(1);
    expect(store.getPendingAction(actionId)?.status).toBe("SUCCEEDED");
  });

  test("卡片取消后不执行", async () => {
    const { deps, store, upsertRecord } = setup();
    const { actionId } = await createAction(deps, "idem_card_cancel");

    await handleCardAction(deps, {
      requestId: "cb_cancel",
      fromUser: APPROVER,
      actionId,
      decision: "cancel",
    });

    expect(upsertRecord).not.toHaveBeenCalled();
    expect(store.getPendingAction(actionId)?.status).toBe("CANCELED");
    expect(store.listAudit({ limit: 50 }).map((row) => row.action)).toContain("ACTION_CANCEL");
  });

  test("主动推送的卡片确认后发送", async () => {
    const { deps, store, pushMessage } = setup();
    const error = await createMessagePushAction(deps, auth, {
      users: ["u1"],
      text: "发布通知",
      idempotencyKey: "idem_push_card",
    }).catch((err: unknown) => err);
    const actionId = (error as { details?: { action_id?: string } }).details?.action_id;
    if (!actionId) throw new Error("未创建推送待确认操作");

    await handleCardAction(deps, {
      requestId: "cb_push",
      fromUser: APPROVER,
      actionId,
      decision: "confirm",
    });

    expect(pushMessage).toHaveBeenCalledTimes(1);
    expect(store.getPendingAction(actionId)?.status).toBe("SUCCEEDED");
  });
});
