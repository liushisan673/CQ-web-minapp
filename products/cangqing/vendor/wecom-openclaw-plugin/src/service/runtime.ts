import type { Server } from "node:http";
import { createHttpApprovalAppClient } from "./approval-app.js";
import { createUnavailableBotClient } from "./bot.js";
import { createHttpCheckinAppClient } from "./checkin-app.js";
import { createHttpHrAppClient } from "./hr-app.js";
import { createHttpReportAppClient } from "./report-app.js";
import { BotInboundIngestor } from "./bot-inbound.js";
import { createWsBotClient, defaultWsFactory } from "./bot-ws.js";
import { WsBotInbound } from "./bot-ws-inbound.js";
import type { ServiceConfig } from "./config.js";
import { createHttpDirectoryClient } from "./directory-http.js";
import { createUnavailableDirectoryClient } from "./directory.js";
import { createHttpContactsAppClient } from "./contacts-app.js";
import { createUnavailableDocClient } from "./doc.js";
import { createHttpDocClient } from "./doc-http.js";
import { createHttpWedocAppClient } from "./wedoc-app.js";
import { createHttpExmailAppClient } from "./exmail-app.js";
import { createHttpBotMailClient } from "./bot-mail-http.js";
import { createHttpBotScheduleClient } from "./bot-schedule-http.js";
import { createHttpBotTodoClient } from "./bot-todo-http.js";
import { createHttpBotMeetingClient } from "./bot-meeting-http.js";
import { createHttpBotContactClient } from "./bot-contact-http.js";
import { createHttpScheduleAppClient } from "./schedule-app.js";
import { createHttpMeetingAppClient } from "./meeting-app.js";
import { createHttpMeetingRoomAppClient } from "./meetingroom-app.js";
import { createHttpTodoAppClient } from "./todo-app.js";
import { createHttpRobotSmartSheetClient } from "./robot-smartsheet-http.js";
import { InboundIngestor } from "./inbound.js";
import { createHttpKfClient } from "./kf-http.js";
import { createUnavailableKfClient } from "./kf.js";
import { KfInboundIngestor } from "./kf-inbound.js";
import { log } from "./logger.js";
import { createRestServer, type RestDeps } from "./rest.js";
import { runStartupProbe, startupProbeEnabled } from "./startup-probe.js";
import { createUnavailableSmartSheetClient } from "./smartsheet.js";
import { createHttpSmartSheetClient } from "./smartsheet-http.js";
import type { SetupService } from "./setup.js";
import type { Store } from "./store.js";
import { createTools, handleCardAction, type ToolDefinition } from "./tools.js";
import { sendUnboundNotice, type UnboundNoticeInput } from "./unbound-notice.js";
import { WeComClient } from "./wecom-client.js";
import { DispatchWorker } from "./worker.js";

/**
 * 一次配置版本对应的运行时快照。
 *
 * 首次配置保存后，main 会 dispose 旧快照并用新 config 重建：
 * 客户端、入站器、MCP 工具与 HTTP 服务全部重新装配，避免闭包里残留旧凭据。
 */
export type Runtime = {
  config: ServiceConfig;
  tools: ToolDefinition[];
  deps: RestDeps;
  worker: DispatchWorker;
  botWsInbound?: WsBotInbound;
  start(options: { http: boolean }): Promise<Server | undefined>;
  dispose(): Promise<void>;
};

export function createRuntime(
  config: ServiceConfig,
  store: Store,
  options: { setup?: SetupService } = {},
): Runtime {
  const client = new WeComClient(config);
  // 通讯录只读：复用 WeComClient 的 access_token，按部门枚举建本地索引
  const directory =
    config.corpId && config.appSecret
      ? createHttpDirectoryClient({
          corpId: config.corpId,
          appSecret: config.appSecret,
          tokenProvider: (forceRefresh) => client.getAccessToken(forceRefresh),
          cacheTtlMs: (config.directoryCacheTtlSeconds ?? 300) * 1000,
        })
      : createUnavailableDirectoryClient();
  // 通讯录管理（app-plane）：优先通讯录同步 secret，未配置时回落应用 secret（只读）
  const contactsSecret = config.contactsSecret ?? config.appSecret;
  const contactsApp =
    config.corpId && contactsSecret
      ? createHttpContactsAppClient({ corpId: config.corpId, secret: contactsSecret })
      : undefined;
  // 智能表格端点已核验：有企业凭据时注入真实客户端，否则保留显式失败实现
  const smartSheet =
    config.corpId && config.appSecret
      ? createHttpSmartSheetClient({
          corpId: config.corpId,
          appSecret: config.appSecret,
          coerce: config.smartsheetCoerce !== false,
        })
      : createUnavailableSmartSheetClient();
  // 自建应用文档接口（app-plane）：复用 WeComClient 的 access_token
  const wedocApp =
    config.corpId && config.appSecret
      ? createHttpWedocAppClient({
          corpId: config.corpId,
          appSecret: config.appSecret,
          tokenProvider: (forceRefresh) => client.getAccessToken(forceRefresh),
        })
      : undefined;
  // 自建应用邮件接口（app-plane）：复用 WeComClient 的 access_token
  const emailApp =
    config.corpId && config.appSecret
      ? createHttpExmailAppClient({
          corpId: config.corpId,
          appSecret: config.appSecret,
          tokenProvider: (forceRefresh) => client.getAccessToken(forceRefresh),
        })
      : undefined;
  // 自建应用日程接口（app-plane）：与邮件/文档共用 access_token
  const scheduleApp =
    config.corpId && config.appSecret
      ? createHttpScheduleAppClient({
          corpId: config.corpId,
          appSecret: config.appSecret,
          tokenProvider: (forceRefresh) => client.getAccessToken(forceRefresh),
        })
      : undefined;
  // 自建应用会议接口（app-plane）：预约会议基础管理
  const meetingApp =
    config.corpId && config.appSecret
      ? createHttpMeetingAppClient({
          corpId: config.corpId,
          appSecret: config.appSecret,
          tokenProvider: (forceRefresh) => client.getAccessToken(forceRefresh),
        })
      : undefined;
  // 自建应用会议室接口（app-plane）：会议室管理与预定
  const meetingroomApp =
    config.corpId && config.appSecret
      ? createHttpMeetingRoomAppClient({
          corpId: config.corpId,
          appSecret: config.appSecret,
          tokenProvider: (forceRefresh) => client.getAccessToken(forceRefresh),
        })
      : undefined;
  // 自建应用待办接口（app-plane）：官方仅开放 todo/get 与 todo/update
  const todoApp =
    config.corpId && config.appSecret
      ? createHttpTodoAppClient({
          corpId: config.corpId,
          appSecret: config.appSecret,
          tokenProvider: (forceRefresh) => client.getAccessToken(forceRefresh),
        })
      : undefined;
  // 自建应用审批接口（app-plane）：模板、提单、批量取号、单据详情
  const approvalApp =
    config.corpId && config.appSecret
      ? createHttpApprovalAppClient({
          corpId: config.corpId,
          appSecret: config.appSecret,
          tokenProvider: (forceRefresh) => client.getAccessToken(forceRefresh),
        })
      : undefined;
  // 自建应用打卡接口（app-plane）：规则、记录、报表、排班与写卡
  const checkinApp =
    config.corpId && config.appSecret
      ? createHttpCheckinAppClient({
          corpId: config.corpId,
          appSecret: config.appSecret,
          tokenProvider: (forceRefresh) => client.getAccessToken(forceRefresh),
        })
      : undefined;
  // 自建应用汇报接口（app-plane）：记录单号、记录详情、统计数据（只读）
  const reportApp =
    config.corpId && config.appSecret
      ? createHttpReportAppClient({
          corpId: config.corpId,
          appSecret: config.appSecret,
          tokenProvider: (forceRefresh) => client.getAccessToken(forceRefresh),
        })
      : undefined;
  // 自建应用人事助手接口（app-plane）：员工字段配置与花名册读写
  const hrApp =
    config.corpId && config.appSecret
      ? createHttpHrAppClient({
          corpId: config.corpId,
          appSecret: config.appSecret,
          tokenProvider: (forceRefresh) => client.getAccessToken(forceRefresh),
        })
      : undefined;
  const doc = config.docRobotApiKey
    ? createHttpDocClient({
        apiKey: config.docRobotApiKey,
        baseUrl: config.docRobotBaseUrl,
      })
    : createUnavailableDocClient();
  // robot-plane 智能表格：与文档共用 robot-doc apikey，直接消费文档 URL
  const robotSmartSheet = config.docRobotApiKey
    ? createHttpRobotSmartSheetClient({
        apiKey: config.docRobotApiKey,
        ...(config.docRobotBaseUrl ? { baseUrl: config.docRobotBaseUrl } : {}),
      })
    : undefined;
  // 智能机器人邮件（robot-mail）：与 robot-doc 共用机器人 apikey，可单独覆盖
  const botMailApiKey = config.botMailApiKey ?? config.docRobotApiKey;
  const botMail = botMailApiKey
    ? createHttpBotMailClient({
        apiKey: botMailApiKey,
        ...(config.botMailBaseUrl ? { baseUrl: config.botMailBaseUrl } : {}),
      })
    : undefined;
  // 智能机器人日程（robot-schedule）：与 robot-doc 共用机器人 apikey，可单独覆盖
  const botScheduleApiKey = config.botScheduleApiKey ?? config.docRobotApiKey;
  const botSchedule = botScheduleApiKey
    ? createHttpBotScheduleClient({
        apiKey: botScheduleApiKey,
        ...(config.botScheduleBaseUrl ? { baseUrl: config.botScheduleBaseUrl } : {}),
      })
    : undefined;
  // 智能机器人待办（robot-todo）：与 robot-doc 共用机器人 apikey，可单独覆盖
  const botTodoApiKey = config.botTodoApiKey ?? config.docRobotApiKey;
  const botTodo = botTodoApiKey
    ? createHttpBotTodoClient({
        apiKey: botTodoApiKey,
        ...(config.botTodoBaseUrl ? { baseUrl: config.botTodoBaseUrl } : {}),
      })
    : undefined;
  // 智能机器人会议（robot-meeting）：与 robot-doc 共用机器人 apikey，可单独覆盖
  const botMeetingApiKey = config.botMeetingApiKey ?? config.docRobotApiKey;
  const botMeeting = botMeetingApiKey
    ? createHttpBotMeetingClient({
        apiKey: botMeetingApiKey,
        ...(config.botMeetingBaseUrl ? { baseUrl: config.botMeetingBaseUrl } : {}),
      })
    : undefined;
  // 智能机器人通讯录（robot-contact）：与 robot-doc 共用机器人 apikey，可单独覆盖
  const botContactApiKey = config.botContactApiKey ?? config.docRobotApiKey;
  const botContact = botContactApiKey
    ? createHttpBotContactClient({
        apiKey: botContactApiKey,
        ...(config.botContactBaseUrl ? { baseUrl: config.botContactBaseUrl } : {}),
      })
    : undefined;
  // 微信客服使用独立的 KF secret；未配置时保留显式失败实现
  const kf =
    config.corpId && config.kfSecret
      ? createHttpKfClient({ corpId: config.corpId, secret: config.kfSecret })
      : createUnavailableKfClient();
  // 智能机器人发送走 WS（aibot_send_msg）；未配置 botId/secret 时保留显式失败实现。
  // 传入 store 用于模板卡片缓存（发送时写入，点击事件命中后更新卡片状态）
  // 长连接模式下复用同一个 WS 连接做入站，避免两个连接互踢。
  const botWsSource =
    config.botId && config.botSecret
      ? defaultWsFactory({
          botId: config.botId,
          secret: config.botSecret,
          ...(config.botWsUrl ? { wsUrl: config.botWsUrl } : {}),
        })
      : undefined;
  const bot = botWsSource
    ? createWsBotClient({
        botId: config.botId!,
        secret: config.botSecret!,
        ...(config.botWsUrl ? { wsUrl: config.botWsUrl } : {}),
        store,
        wsFactory: () => botWsSource,
      })
    : createUnavailableBotClient();
  // 未绑定回执：应用消息与机器人共用同一份频控与文案
  const onUnbound = async (input: UnboundNoticeInput): Promise<void> => {
    await sendUnboundNotice({ config, store, client, bot }, input);
  };
  // 机器人入站内核：HTTP 回调与 WS 长连接共用；回调路由仅在 Token/AESKey 成对配置时注册
  const botCallbackEnabled = Boolean(config.botCallbackToken && config.botEncodingAESKey);
  const botIngestor =
    botCallbackEnabled || config.botMode === "ws"
      ? new BotInboundIngestor(config, store, { onUnbound })
      : undefined;
  // 微信客服入站：绑定自建应用模式只需要 kfSecret（事件走应用回调的 kf_msg_or_event）；
  // 独立客服回调路由另需 Token/AESKey 成对配置，否则只注册应用回调委托。
  const kfCallbackEnabled = Boolean(config.kfCallbackToken && config.kfEncodingAESKey);
  const kfIngestor =
    config.corpId && config.kfSecret ? new KfInboundIngestor(config, store, kf) : undefined;

  const ingestor = new InboundIngestor(config, store, {
    onCardAction: (input) =>
      handleCardAction({ config, store, smartSheet, robotSmartSheet, client }, input),
    onUnbound,
    // 绑定自建应用模式：应用回调里的 kf_msg_or_event 事件委托给客服入站器
    ...(kfIngestor
      ? {
          onKfEvent: (parsed: Record<string, unknown>, requestId: string) =>
            kfIngestor.handleAppEvent(parsed, requestId),
        }
      : {}),
  });
  const tools = createTools({
    config,
    store,
    client,
    smartSheet,
    robotSmartSheet,
    doc,
    ...(wedocApp ? { wedocApp } : {}),
    ...(emailApp ? { emailApp } : {}),
    ...(botMail ? { botMail } : {}),
    ...(botSchedule ? { botSchedule } : {}),
    ...(scheduleApp ? { scheduleApp } : {}),
    ...(meetingApp ? { meetingApp } : {}),
    ...(meetingroomApp ? { meetingroomApp } : {}),
    ...(contactsApp ? { contactsApp } : {}),
    ...(todoApp ? { todoApp } : {}),
    ...(approvalApp ? { approvalApp } : {}),
    ...(checkinApp ? { checkinApp } : {}),
    ...(reportApp ? { reportApp } : {}),
    ...(hrApp ? { hrApp } : {}),
    ...(botTodo ? { botTodo } : {}),
    ...(botMeeting ? { botMeeting } : {}),
    ...(botContact ? { botContact } : {}),
    kf,
    bot,
    directory,
    ...(options.setup ? { setup: options.setup } : {}),
  });
  const deps: RestDeps = {
    config,
    store,
    ingestor,
    kfIngestor: kfCallbackEnabled ? kfIngestor : undefined,
    botIngestor: botCallbackEnabled ? botIngestor : undefined,
    tools,
    client,
    smartSheet,
    robotSmartSheet,
    doc,
    kf,
    bot,
    directory,
    ...(options.setup ? { setup: options.setup } : {}),
  };
  const worker = new DispatchWorker(config, store, client, kf);
  // 长连接模式：复用发送用的 WS 连接做入站（无 5 秒 HTTP 应答窗口）
  const botWsInbound =
    config.botMode === "ws" && botWsSource && botIngestor
      ? new WsBotInbound({ source: botWsSource, ingestor: botIngestor })
      : undefined;

  let server: Server | undefined;
  let backgroundStarted = false;

  const startBackground = (): void => {
    if (backgroundStarted) return;
    backgroundStarted = true;
    if (config.enabled) worker.start();
    if (config.botMode === "ws") {
      if (botWsInbound) {
        botWsInbound.start();
      } else {
        log.warn("WECOM_BOT_MODE=ws 但缺少 WECOM_BOT_ID/SECRET，机器人入站未启动");
      }
    }
  };

  return {
    config,
    tools,
    deps,
    worker,
    ...(botWsInbound ? { botWsInbound } : {}),
    async start({ http }) {
      // 启动期自检：探测 gettoken/agent/get，提前发现凭据/可信 IP 问题
      if (startupProbeEnabled(config)) {
        const probe = await runStartupProbe(config);
        if (probe.ok) {
          log.info("startup probe passed", { steps: probe.steps.map((step) => step.name) });
        } else if (config.startupProbe === "strict") {
          log.error("startup probe failed", { steps: probe.steps });
          throw new Error("startup probe failed");
        } else {
          log.warn("startup probe failed", { steps: probe.steps });
        }
      }
      startBackground();
      if (!http) return undefined;
      const created = createRestServer(deps);
      await new Promise<void>((resolve, reject) => {
        created.once("error", reject);
        created.listen(config.port, config.host, () => {
          created.removeListener("error", reject);
          resolve();
        });
      });
      server = created;
      log.info("wecom capability service listening", {
        host: config.host,
        port: config.port,
        callback_path: config.callbackPath,
        enabled: config.enabled,
        bot_mode: config.botMode,
        configured: Boolean(config.corpId && config.appSecret),
      });
      return created;
    },
    async dispose() {
      if (backgroundStarted) {
        backgroundStarted = false;
        worker.stop();
        botWsInbound?.stop();
      }
      const current = server;
      server = undefined;
      if (current) {
        // 先断开空闲 keep-alive，避免热更新等待浏览器连接自然超时
        current.closeIdleConnections?.();
        await new Promise<void>((resolve) => {
          const timer = setTimeout(() => {
            // keep-alive 连接会阻止 close 回调；热更新不能因此卡住端口
            current.closeAllConnections?.();
            resolve();
          }, 3000);
          timer.unref?.();
          current.close(() => {
            clearTimeout(timer);
            resolve();
          });
        });
      }
    },
  };
}
