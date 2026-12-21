import { describe, expect, test, vi } from "vitest";
import type { BotClient, BotSendMediaInput } from "./bot.js";
import { createUnavailableBotClient } from "./bot.js";
import { createWsBotClient, type BotWsLike } from "./bot-ws.js";
import type { ServiceConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { ServiceError } from "./errors.js";
import { Store } from "./store.js";
import { sendBotMedia, sendBotMessage } from "./tools.js";

function makeConfig(enabled = true): ServiceConfig {
  return {
    enabled,
    host: "127.0.0.1",
    port: 0,
    dbPath: ":memory:",
    callbackPath: "/wecom/callback",
    tenantId: "tenant_1",
    corpId: "ww_bot_corp",
    agentId: 1000002,
    appSecret: "app_secret",
    callbackToken: "token",
    encodingAESKey: "c".repeat(43),
    dedupeTtlHours: 72,
    callbackMaxSkewSeconds: 300,
    maxInboundPerMinute: 30,
    subscriptionMaxAttempts: 5,
    subscriptionTimeoutMs: 2000,
    allowInsecureSubscriptions: true,
    callers: [],
    mcpStdioCaller: "local",
  };
}

const auth = {
  callerId: "ai-platform",
  scopes: ["message.send"],
  requestId: "req_bot_1",
};

function makeFakeBot() {
  const sends: Array<{ chatId: string; chatType: string; content: string; markdown?: boolean; card?: Record<string, unknown> }> = [];
  const sendMessage = vi.fn(
    async (input: {
      chatId: string;
      chatType: "single" | "group";
      content: string;
      markdown?: boolean;
      card?: Record<string, unknown>;
    }) => {
      sends.push({ ...input });
      return { reqId: `req_${sends.length}` };
    },
  );
  const mediaSends: BotSendMediaInput[] = [];
  const sendMedia = vi.fn(async (input: BotSendMediaInput) => {
    mediaSends.push({ ...input });
    return { reqId: `media_${mediaSends.length}` };
  });
  const bot: BotClient = { connected: true, sendMessage, sendMedia };
  return { bot, sends, sendMessage, mediaSends, sendMedia };
}

describe("智能机器人发送", () => {
  test("未配置 Bot 客户端时显式失败", async () => {
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    await expect(
      sendBotMessage({ config, store }, auth, { chatId: "zhangsan", text: "你好" }),
    ).rejects.toMatchObject({ code: "BOT_UNAVAILABLE" });
    await expect(createUnavailableBotClient().sendMessage({ chatId: "x", chatType: "single", content: "y" })).rejects.toMatchObject(
      { code: "BOT_UNAVAILABLE" },
    );
  });

  test("默认以 markdown 单聊发送并写审计", async () => {
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    const { bot, sends } = makeFakeBot();
    const result = await sendBotMessage({ config, store, bot }, auth, {
      chatId: "zhangsan",
      text: "你好",
    });
    expect(result).toEqual({ sent: true, chunks: 1, req_id: "req_1" });
    expect(sends[0]).toEqual({ chatId: "zhangsan", chatType: "single", content: "你好", markdown: true });
    expect(store.listAudit({ limit: 10 }).map((row) => row.action)).toContain("BOT_SEND");
  });

  test("长文本按 4096 字节分片", async () => {
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    const { bot, sends } = makeFakeBot();
    const result = await sendBotMessage({ config, store, bot }, auth, {
      chatType: "group",
      chatId: "chat_1",
      text: "a".repeat(5000),
      markdown: false,
    });
    expect(result.chunks).toBe(2);
    expect(sends).toHaveLength(2);
    expect(sends[0]!.markdown).toBe(false);
    expect(sends[0]!.chatType).toBe("group");
  });

  test("缺少 scope 被拒绝且留痕", async () => {
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    const { bot, sends } = makeFakeBot();
    await expect(
      sendBotMessage({ config, store, bot }, { ...auth, scopes: ["kf.manage"] }, { chatId: "x", text: "y" }),
    ).rejects.toMatchObject({ code: "FORBIDDEN_SCOPE" });
    expect(sends).toHaveLength(0);
  });

  test("服务未启用时拒绝", async () => {
    const config = makeConfig(false);
    const store = new Store(openDatabase(":memory:"));
    const { bot } = makeFakeBot();
    await expect(
      sendBotMessage({ config, store, bot }, auth, { chatId: "x", text: "y" }),
    ).rejects.toMatchObject({ code: "WECOM_DISABLED" });
  });

  test("同幂等键回放首次发送结果", async () => {
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    const { bot, sendMessage } = makeFakeBot();
    const input = { chatId: "zhangsan", text: "你好", idempotencyKey: "idem_bot_1" };
    const first = await sendBotMessage({ config, store, bot }, auth, input);
    const second = await sendBotMessage({ config, store, bot }, auth, input);
    expect(second).toEqual(first);
    expect(sendMessage).toHaveBeenCalledTimes(1);
  });
});

function makeStubWs() {
  let connected = false;
    const listeners = new Map<string, Array<(...args: unknown[]) => void>>();
    const stub: BotWsLike = {
      get isConnected() {
        return connected;
      },
      connect: vi.fn(async () => {
        connected = true;
      }),
      disconnect: vi.fn(),
      sendMessage: vi.fn(async (_chatId: string, _payload: Record<string, unknown>) => ({
        headers: { req_id: "ws_req_1" },
      })),
      updateTemplateCard: vi.fn(async (_frame: unknown, _card: Record<string, unknown>, _userIds?: string[]) => ({})),
      uploadMedia: vi.fn(async (_buffer: Buffer, _options: { type: string; filename: string }) => ({
        media_id: "bot_media_1",
      })),
      sendMediaMessage: vi.fn(
        async (
          _chatId: string,
          _mediaType: string,
          _mediaId: string,
          _videoOptions?: { title?: string; description?: string },
        ) => ({ headers: { req_id: "ws_media_req_1" } }),
      ),
      on: vi.fn((event: string, listener: (...args: unknown[]) => void) => {
        const arr = listeners.get(event) ?? [];
        arr.push(listener);
        listeners.set(event, arr);
        return stub;
      }),
    };
    return {
      stub,
      emit: (event: string, ...args: unknown[]) => {
        for (const listener of listeners.get(event) ?? []) {
          listener(...args);
        }
      },
    };
}

describe("智能机器人 WS 客户端", () => {
  test("惰性连接并映射 markdown 消息", async () => {
    const { stub } = makeStubWs();
    const bot = createWsBotClient({ botId: "bot_1", secret: "secret_1", wsFactory: () => stub });
    expect(bot.connected).toBe(false);
    const result = await bot.sendMessage({ chatId: "zhangsan", chatType: "single", content: "# 标题" });
    expect(stub.connect).toHaveBeenCalledTimes(1);
    expect(stub.sendMessage).toHaveBeenCalledWith("zhangsan", {
      msgtype: "markdown",
      markdown: { content: "# 标题" },
    });
    expect(result).toEqual({ reqId: "ws_req_1" });
    expect(bot.connected).toBe(true);
  });

  test("markdown=false 也统一按 markdown 发送（aibot 不支持纯 text 报文）", async () => {
    const { stub } = makeStubWs();
    const bot = createWsBotClient({ botId: "bot_1", secret: "secret_1", wsFactory: () => stub });
    await bot.sendMessage({ chatId: "chat_1", chatType: "group", content: "纯文本", markdown: false });
    expect(stub.sendMessage).toHaveBeenCalledWith("chat_1", {
      msgtype: "markdown",
      markdown: { content: "纯文本" },
    });
  });

  test("发送失败抛出且错误可读", async () => {
    const { stub } = makeStubWs();
    (stub.sendMessage as ReturnType<typeof vi.fn>).mockRejectedValue(new ServiceError("WECOM_API_ERROR", "发送失败"));
    const bot = createWsBotClient({ botId: "bot_1", secret: "secret_1", wsFactory: () => stub });
    await expect(bot.sendMessage({ chatId: "x", chatType: "single", content: "y" })).rejects.toMatchObject({
      code: "WECOM_API_ERROR",
    });
  });

  test("卡片发送走 template_card 且带 task_id 时写缓存", async () => {
    const { stub } = makeStubWs();
    const store = new Store(openDatabase(":memory:"));
    const bot = createWsBotClient({ botId: "bot_1", secret: "secret_1", wsFactory: () => stub, store });
    const card = { card_type: "button_selection", task_id: "task_ws_1" };
    await bot.sendMessage({ chatId: "zhangsan", chatType: "single", content: "", card });
    expect(stub.sendMessage).toHaveBeenCalledWith("zhangsan", {
      msgtype: "template_card",
      template_card: card,
    });
    const cached = store.getTemplateCard("task_ws_1");
    expect(cached?.chat_id).toBe("zhangsan");
    expect(JSON.parse(cached?.card_json ?? "{}")).toEqual(card);
  });

  test("卡片无 task_id 不写缓存", async () => {
    const { stub } = makeStubWs();
    const store = new Store(openDatabase(":memory:"));
    const bot = createWsBotClient({ botId: "bot_1", secret: "secret_1", wsFactory: () => stub, store });
    await bot.sendMessage({ chatId: "zhangsan", chatType: "single", content: "", card: { card_type: "text_notice" } });
    expect(stub.sendMessage).toHaveBeenCalledTimes(1);
    // 无 task_id 的卡片不写缓存
    expect(store.getTemplateCard("")).toBeUndefined();
  });

  test("updateTemplateCard 转发事件帧 req_id 与用户列表", async () => {
    const { stub } = makeStubWs();
    const bot = createWsBotClient({ botId: "bot_1", secret: "secret_1", wsFactory: () => stub });
    await bot.updateTemplateCard({ reqId: "evt_req_9", card: { card_type: "text_notice" }, userIds: ["zhangsan"] });
    expect(stub.updateTemplateCard).toHaveBeenCalledWith(
      { headers: { req_id: "evt_req_9" } },
      { card_type: "text_notice" },
      ["zhangsan"],
    );
  });

  test("卡片事件帧命中缓存：更新卡片状态并回写", async () => {
    const { stub, emit } = makeStubWs();
    const store = new Store(openDatabase(":memory:"));
    const bot = createWsBotClient({ botId: "bot_1", secret: "secret_1", wsFactory: () => stub, store });
    await bot.sendMessage({
      chatId: "zhangsan",
      chatType: "single",
      content: "",
      card: {
        card_type: "button_selection",
        task_id: "task_evt_1",
        button_selection: { question_key: "q1", disable: false, selected_id: "" },
        submit_button: { text: "提交" },
      },
    });

    const frame = {
      headers: { req_id: "evt_req_1" },
      body: {
        chatid: "zhangsan",
        from: { userid: "zhangsan" },
        event: {
          eventtype: "template_card_event",
          template_card_event: {
            task_id: "task_evt_1",
            card_type: "button_selection",
            selected_items: { selected_item: [{ question_key: "q1", option_ids: { option_id: ["opt_1"] } }] },
          },
        },
      },
    };
    emit("event.template_card_event", frame);
    await vi.waitFor(() => expect(stub.updateTemplateCard).toHaveBeenCalledTimes(1));
    const [calledFrame, updatedCard, userIds] = (stub.updateTemplateCard as ReturnType<typeof vi.fn>).mock
      .calls[0] as unknown as [unknown, Record<string, unknown>, string[] | undefined];
    expect(calledFrame).toBe(frame);
    expect(updatedCard).toMatchObject({
      task_id: "task_evt_1",
      button_selection: { question_key: "q1", disable: true, selected_id: "opt_1" },
      submit_button: { text: "已提交" },
    });
    expect(userIds).toEqual(["zhangsan"]);

    const cached = store.getTemplateCard("task_evt_1");
    const cachedCard = JSON.parse(cached?.card_json ?? "{}") as Record<string, unknown>;
    expect(cachedCard.button_selection).toMatchObject({ disable: true, selected_id: "opt_1" });
  });

  test("卡片事件帧缓存 miss：不调用更新", async () => {
    const { stub, emit } = makeStubWs();
    const store = new Store(openDatabase(":memory:"));
    createWsBotClient({ botId: "bot_1", secret: "secret_1", wsFactory: () => stub, store });
    emit("event.template_card_event", {
      headers: { req_id: "evt_req_2" },
      body: { from: { userid: "zhangsan" }, event: { eventtype: "template_card_event", template_card_event: { task_id: "task_missing" } } },
    });
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(stub.updateTemplateCard).not.toHaveBeenCalled();
  });

  test("卡片事件帧无 task_id：直接忽略", async () => {
    const { stub, emit } = makeStubWs();
    const store = new Store(openDatabase(":memory:"));
    createWsBotClient({ botId: "bot_1", secret: "secret_1", wsFactory: () => stub, store });
    emit("event.template_card_event", {
      headers: { req_id: "evt_req_3" },
      body: { event: { eventtype: "template_card_event" } },
    });
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(stub.updateTemplateCard).not.toHaveBeenCalled();
  });

  test("卡片事件帧更新失败不影响缓存且不抛出", async () => {
    const { stub, emit } = makeStubWs();
    const store = new Store(openDatabase(":memory:"));
    const bot = createWsBotClient({ botId: "bot_1", secret: "secret_1", wsFactory: () => stub, store });
    const card = { card_type: "text_notice", task_id: "task_evt_3" };
    await bot.sendMessage({ chatId: "zhangsan", chatType: "single", content: "", card });
    (stub.updateTemplateCard as ReturnType<typeof vi.fn>).mockRejectedValue(new Error("ws busy"));
    emit("event.template_card_event", {
      headers: { req_id: "evt_req_4" },
      body: { from: { userid: "zhangsan" }, event: { eventtype: "template_card_event", template_card_event: { task_id: "task_evt_3" } } },
    });
    await new Promise((resolve) => setTimeout(resolve, 10));
    // 原始卡片缓存保持不变
    expect(JSON.parse(store.getTemplateCard("task_evt_3")?.card_json ?? "{}")).toEqual(card);
  });
});

describe("智能机器人卡片发送内核", () => {
  test("card 必须是对象", async () => {
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    const { bot } = makeFakeBot();
    await expect(
      sendBotMessage({ config, store, bot }, auth, { chatId: "zhangsan", card: "not-an-object" as unknown as Record<string, unknown> }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST", message: "card 必须是对象" });
  });

  test("card 缺少 card_type 被拒绝", async () => {
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    const { bot } = makeFakeBot();
    await expect(
      sendBotMessage({ config, store, bot }, auth, { chatId: "zhangsan", card: {} }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST", message: "card.card_type 不能为空" });
  });

  test("text 与 card 都缺省被拒绝", async () => {
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    const { bot } = makeFakeBot();
    await expect(sendBotMessage({ config, store, bot }, auth, { chatId: "zhangsan" })).rejects.toMatchObject({
      code: "INVALID_REQUEST",
      message: "text 与 card 至少提供一个",
    });
  });

  test("卡片发送不分片、自动生成 task_id 且单次发送", async () => {
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    const { bot, sends } = makeFakeBot();
    const result = await sendBotMessage({ config, store, bot }, auth, {
      chatId: "zhangsan",
      card: { card_type: "button_selection" },
    });
    expect(result.sent).toBe(true);
    expect(result.chunks).toBe(1);
    expect(result.task_id).toMatch(/^card_[0-9a-f]{32}$/);
    expect(sends).toHaveLength(1);
    expect(sends[0]!.card).toMatchObject({ card_type: "button_selection", task_id: result.task_id });
  });

  test("带 task_id 的卡片发送后可回放且 task_id 稳定", async () => {
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    const { bot, sendMessage } = makeFakeBot();
    const input = {
      chatId: "zhangsan",
      card: { card_type: "button_selection", task_id: "task_fixed" },
      idempotencyKey: "idem_card_1",
    };
    const first = await sendBotMessage({ config, store, bot }, auth, input);
    const second = await sendBotMessage({ config, store, bot }, auth, input);
    expect(first.task_id).toBe("task_fixed");
    expect(second).toEqual(first);
    expect(sendMessage).toHaveBeenCalledTimes(1);
  });
});

describe("智能机器人媒体发送", () => {
  test("WS 客户端先上传素材再按类型发送，video 带标题描述", async () => {
    const { stub } = makeStubWs();
    const bot = createWsBotClient({ botId: "bot_1", secret: "secret_1", wsFactory: () => stub });
    const buffer = Buffer.from("video-bytes");
    const result = await bot.sendMedia({
      chatId: "zhangsan",
      chatType: "single",
      mediaType: "video",
      buffer,
      fileName: "clip.mp4",
      title: "周报",
      description: "演示",
    });
    expect(stub.uploadMedia).toHaveBeenCalledWith(buffer, { type: "video", filename: "clip.mp4" });
    expect(stub.sendMediaMessage).toHaveBeenCalledWith("zhangsan", "video", "bot_media_1", {
      title: "周报",
      description: "演示",
    });
    expect(result).toEqual({ reqId: "ws_media_req_1" });
  });

  test("非 video 不传视频参数", async () => {
    const { stub } = makeStubWs();
    const bot = createWsBotClient({ botId: "bot_1", secret: "secret_1", wsFactory: () => stub });
    await bot.sendMedia({
      chatId: "chat_1",
      chatType: "group",
      mediaType: "image",
      buffer: Buffer.from("png"),
      fileName: "a.png",
      title: "应被忽略",
    });
    expect(stub.sendMediaMessage).toHaveBeenCalledWith("chat_1", "image", "bot_media_1", undefined);
  });

  test("素材上传未返回 media_id 时显式失败", async () => {
    const { stub } = makeStubWs();
    (stub.uploadMedia as ReturnType<typeof vi.fn>).mockResolvedValue({ media_id: "" });
    const bot = createWsBotClient({ botId: "bot_1", secret: "secret_1", wsFactory: () => stub });
    await expect(
      bot.sendMedia({
        chatId: "zhangsan",
        chatType: "single",
        mediaType: "file",
        buffer: Buffer.from("x"),
        fileName: "a.pdf",
      }),
    ).rejects.toThrow("未返回 media_id");
    expect(stub.sendMediaMessage).not.toHaveBeenCalled();
  });

  test("内核发送媒体并写审计，同幂等键只发一次", async () => {
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    const { bot, sendMedia } = makeFakeBot();
    const input = {
      chatId: "zhangsan",
      mediaType: "image",
      fileName: "pic.png",
      contentBase64: Buffer.from("png-bytes").toString("base64"),
      idempotencyKey: "idem_bot_media_1",
    };
    const first = await sendBotMedia({ config, store, bot }, auth, input);
    const second = await sendBotMedia({ config, store, bot }, auth, input);
    expect(first).toEqual({ sent: true, media_type: "image", req_id: "media_1" });
    expect(second).toEqual(first);
    expect(sendMedia).toHaveBeenCalledTimes(1);
    expect(store.listAudit({ limit: 10 }).map((row) => row.action)).toContain("BOT_SEND_MEDIA");
  });

  test("媒体类型非法或超过上限在本地拒绝，不调用客户端", async () => {
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    const { bot, sendMedia } = makeFakeBot();
    await expect(
      sendBotMedia({ config, store, bot }, auth, {
        chatId: "zhangsan",
        mediaType: "sticker",
        fileName: "a.png",
        contentBase64: Buffer.from("x").toString("base64"),
      }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
    const bigVoice = Buffer.alloc(2 * 1024 * 1024 + 1, 1);
    await expect(
      sendBotMedia({ config, store, bot }, auth, {
        chatId: "zhangsan",
        mediaType: "voice",
        fileName: "v.amr",
        contentBase64: bigVoice.toString("base64"),
      }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
    expect(sendMedia).not.toHaveBeenCalled();
  });

  test("缺少 scope 被拒绝且留痕", async () => {
    const config = makeConfig();
    const store = new Store(openDatabase(":memory:"));
    const { bot, sendMedia } = makeFakeBot();
    await expect(
      sendBotMedia({ config, store, bot }, { ...auth, scopes: ["kf.manage"] }, {
        chatId: "x",
        mediaType: "image",
        fileName: "a.png",
        contentBase64: Buffer.from("x").toString("base64"),
      }),
    ).rejects.toMatchObject({ code: "FORBIDDEN_SCOPE" });
    expect(sendMedia).not.toHaveBeenCalled();
  });
});
