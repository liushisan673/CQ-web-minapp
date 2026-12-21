import crypto from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import { isIP } from "node:net";
import { authenticateRequest, type AuthContext } from "./auth.js";
import type { BotClient } from "./bot.js";
import type { BotInboundIngestor } from "./bot-inbound.js";
import { getCapabilities } from "./capabilities.js";
import type { ServiceConfig } from "./config.js";
import type { DirectoryClient } from "./directory.js";
import type { DocClient } from "./doc.js";
import { ServiceError, toServiceError } from "./errors.js";
import type { InboundIngestor } from "./inbound.js";
import type { KfClient } from "./kf.js";
import type { KfInboundIngestor } from "./kf-inbound.js";
import { log } from "./logger.js";
import { McpServer } from "./mcp.js";
import { McpSessionStore } from "./mcp-session.js";
import { computeAlerts, metrics } from "./metrics.js";
import { DEFAULT_MCP_RATE_LIMITS, RestRateLimiter } from "./rate-limit.js";
import type { Store } from "./store.js";
import type { SmartSheetClient } from "./smartsheet.js";
import { maskIdentifier } from "./smartsheet.js";
import type { SetupService } from "./setup.js";
import { renderAdminPage } from "./admin-page.js";
import { renderConsolePage } from "./console-page.js";
 import { probeSubscriptionUrl } from "./startup-probe.js";
import {
  cancelPendingAction,
  confirmPendingAction,
  createBatchUpsertAction,
  createDoc,
  createDocAndShare,
  createMessagePushAction,
  deleteConversationAlias,
  describeSmartSheet,
  editDoc,
  getKfState,
  getMyPendingActionView,
  getPendingActionView,
  getDirectoryUser,
  handoffKf,
  invokeSmartSheetOperation,
  listDirectoryDepartments,
  listDirectoryTags,
  checkReachability,
  listAppResourcesView,
  listConversations,
  listConversationAliasesView,
  listKfAccounts,
  listMyPendingActionsView,
  listPendingActionsView,
  querySmartSheet,
  readDoc,
  replyToConversation,
  resolveResourceTool,
  searchDirectoryUsers,
  searchDocs,
  sendCardMessage,
  sendConversationMessage,
  sendKfText,
  sendKfMedia,
  sendBotMessage,
  sendBotMedia,
  sendToTarget,
  setConversationAlias,
  shareDoc,
  uploadMedia,
  upsertSmartSheet,
  type ToolDefinition,
} from "./tools.js";
import type { WeComClient } from "./wecom-client.js";

const MAX_BODY_BYTES = 1024 * 1024;
/** media/upload 使用 base64，按 20MB 文件预估留出余量 */
const MAX_MEDIA_BODY_BYTES = 32 * 1024 * 1024;
const ALLOWED_EVENTS = [
  "wecom.message.received",
  "wecom.kf.message.received",
  "wecom.bot.message.received",
  "wecom.bot.template_card.event",
  "wecom.message.sent",
];
/** 可配置资源白名单的能力，避免拼写错误产生无效 ACL */
const ACL_CAPABILITIES = ["smartsheet.read", "smartsheet.write", "doc.read", "doc.write"];

export type RestDeps = {
  config: ServiceConfig;
  store: Store;
  ingestor: InboundIngestor;
  tools: ToolDefinition[];
  client: WeComClient;
  /** 智能表格客户端；未注入时 REST 返回 SMARTSHEET_UNAVAILABLE */
  smartSheet?: SmartSheetClient;
  /** robot-plane 智能表格客户端：消费文档 URL */
  robotSmartSheet?: SmartSheetClient;
  /** 文档客户端；未注入时 REST 返回 DOC_UNAVAILABLE */
  doc?: DocClient;
  /** 微信客服客户端；未注入时 REST 返回 KF_UNAVAILABLE */
  kf?: KfClient;
  /** 微信客服入站回调；配置了 KF 回调 Token/AESKey 时注入 */
  kfIngestor?: KfInboundIngestor;
  /** 智能机器人入站回调；配置了 Bot 回调 Token/AESKey 时注入 */
  botIngestor?: BotInboundIngestor;
  /** 智能机器人发送客户端；配置了 WECOM_BOT_ID/SECRET 时注入 */
  bot?: BotClient;
  /** 通讯录只读客户端；未注入时 REST 返回 DIRECTORY_UNAVAILABLE */
  directory?: DirectoryClient;
  /** 首次接入配置服务；未注入时不开放 /setup 与 /v1/setup/* */
  setup?: SetupService;
};

export function createRestServer(deps: RestDeps): Server {
  const { config, store, ingestor, tools } = deps;
  const limiter = new RestRateLimiter(config.restRateLimits ?? {});
  const mcpLimiter = new RestRateLimiter({
    ...DEFAULT_MCP_RATE_LIMITS,
    ...(config.mcpRateLimits ?? {}),
  });
  const mcpSessions = new McpSessionStore((config.mcpSessionTtlSeconds ?? 1800) * 1000);

  const server = createServer((req, res) => {
    void handleRequest(req, res, deps).catch((err) => {
      log.error("unhandled request error", { error: err instanceof Error ? err.message : String(err) });
      if (!res.headersSent) {
        sendJson(res, 500, { code: "INTERNAL_ERROR", message: "服务内部错误" });
      } else {
        res.end();
      }
    });
  });

  async function handleRequest(req: IncomingMessage, res: ServerResponse, context: RestDeps): Promise<void> {
    const url = new URL(req.url ?? "/", `http://${req.headers.host ?? "localhost"}`);
    const requestId = headerValue(req.headers["x-request-id"]) ?? `req_${crypto.randomUUID().replace(/-/g, "")}`;
    let action = `${req.method ?? "GET"} ${url.pathname}`;

    // 本地 HTML 控制台等浏览器直连场景的跨域支持；WECOM_CORS_ORIGIN=off 可关闭
    const corsOrigin = context.config.corsOrigin === undefined ? "*" : context.config.corsOrigin;
    if (corsOrigin) {
      res.setHeader("Access-Control-Allow-Origin", corsOrigin);
      res.setHeader("Vary", "Origin");
      if (req.method === "OPTIONS") {
        res.statusCode = 204;
        res.setHeader("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS");
        res.setHeader(
          "Access-Control-Allow-Headers",
          String(req.headers["access-control-request-headers"] ?? "Authorization, X-API-Key, Content-Type, Idempotency-Key, X-Request-Id, Mcp-Session-Id"),
        );
        res.end();
        return;
      }
    }

    try {
      if (url.pathname === "/healthz") {
        sendJson(res, 200, {
          status: "ok",
          enabled: context.config.enabled,
          configured: Boolean(context.config.corpId && context.config.appSecret),
          version: "0.1.0",
        });
        return;
      }

      // 管理控制台：免登录入口，setup 码或 admin.manage 令牌进入，页面内含配置与治理板块
      if (url.pathname === "/setup") {
        if (req.method !== "GET") {
          sendJson(res, 405, { code: "INVALID_REQUEST", message: "管理控制台仅支持 GET", request_id: requestId });
          return;
        }
        if (!context.setup) {
          sendJson(res, 404, { code: "INVALID_REQUEST", message: "向导未启用", request_id: requestId });
          return;
        }
        res.statusCode = 200;
        res.setHeader("Content-Type", "text/html; charset=utf-8");
        res.setHeader("Cache-Control", "no-store");
        res.end(renderAdminPage());
        return;
      }

      // 集成控制台：页面本身不含密钥，连接时由用户输入 Bearer 令牌或 API Key
      if (url.pathname === "/console") {
        if (req.method !== "GET") {
          sendJson(res, 405, { code: "INVALID_REQUEST", message: "控制台页仅支持 GET", request_id: requestId });
          return;
        }
        res.statusCode = 200;
        res.setHeader("Content-Type", "text/html; charset=utf-8");
        res.setHeader("Cache-Control", "no-store");
        res.end(renderConsolePage());
        return;
      }

      if (url.pathname === context.config.callbackPath) {
        handleCallback(req, res, url, context);
        return;
      }

      const kfCallbackPath = context.config.kfCallbackPath ?? "/wecom/kf/callback";
      if (url.pathname === kfCallbackPath) {
        handleKfCallback(req, res, url, context);
        return;
      }

      const botCallbackPath = context.config.botCallbackPath ?? "/wecom/bot/callback";
      if (url.pathname === botCallbackPath) {
        handleBotCallback(req, res, url, context);
        return;
      }

      if (!url.pathname.startsWith("/v1/") && url.pathname !== "/mcp" && url.pathname !== "/metrics") {
        sendJson(res, 404, { code: "INVALID_REQUEST", message: "路径不存在", request_id: requestId });
        return;
      }

      // 一次性 setup 码兑换管理令牌：这是唯一不需要 Bearer 的配置接口
      if (url.pathname === "/v1/setup/exchange") {
        action = "SETUP_EXCHANGE";
        if (req.method !== "POST") {
          sendJson(res, 405, { code: "INVALID_REQUEST", message: "兑换接口仅支持 POST", request_id: requestId });
          return;
        }
        if (!context.setup) {
          sendJson(res, 404, { code: "INVALID_REQUEST", message: "向导未启用", request_id: requestId });
          return;
        }
        const body = (await readJson(req)) as Record<string, unknown>;
        const code = typeof body.code === "string" ? body.code : "";
        const result = context.setup.exchange(code);
        if (!result) {
          store.recordAudit({
            requestId,
            caller: "anonymous",
            action,
            decision: "DENY",
            result: "REJECTED",
            errorCode: "UNAUTHENTICATED",
          });
          sendJson(res, 401, {
            code: "UNAUTHENTICATED",
            message: "setup 码无效、已使用或已过期",
            request_id: requestId,
          });
          return;
        }
        store.recordAudit({
          requestId,
          caller: result.caller_id,
          action,
          decision: "ALLOW",
          result: "SUCCESS",
        });
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      const mtlsHeader = context.config.mtlsHeader ?? "x-wecom-mtls-subject";
      const auth = authenticateRequest(
        {
          authorization: headerValue(req.headers.authorization),
          apiKey: headerValue(req.headers["x-api-key"]),
          mtlsSubject: headerValue(req.headers[mtlsHeader]),
        },
        context.config,
        requestId,
        store,
      );

      // 调用方级 + 能力维度限流；MCP 走工具级语义，不在这里限制
      if (url.pathname !== "/mcp") {
        const bucket = rateBucketFor(url.pathname);
        const decision = limiter.check(auth.callerId, bucket);
        if (!decision.allowed) {
          store.recordAudit({
            requestId,
            caller: auth.callerId,
            action,
            decision: "DENY",
            result: "REJECTED",
            errorCode: "RATE_LIMITED",
            detail: { capability: bucket, limit: decision.limit },
          });
          sendJson(
            res,
            429,
            { code: "RATE_LIMITED", message: "调用过于频繁，请稍后重试", request_id: requestId },
            { "Retry-After": String(decision.retryAfterSeconds) },
          );
          return;
        }
      }

      if (url.pathname === "/metrics") {
        action = "METRICS";
        if (req.method !== "GET") {
          sendJson(res, 405, { code: "INVALID_REQUEST", message: "指标仅支持 GET", request_id: requestId });
          return;
        }
        if (!auth.scopes.includes("admin.manage")) {
          throw new ServiceError("FORBIDDEN_SCOPE", "调用方缺少权限：admin.manage");
        }
        sendText(res, 200, metrics.toPrometheus());
        return;
      }

      if (url.pathname === "/mcp") {
        const sessionHeader = headerValue(req.headers["mcp-session-id"]);

        if (req.method === "GET") {
          action = "MCP_SSE";
          if (sessionHeader) {
            const session = mcpSessions.get(sessionHeader, auth.callerId);
            if (!session) {
              sendJson(res, 404, {
                code: "INVALID_REQUEST",
                message: "MCP session 不存在或已过期",
                request_id: requestId,
              });
              return;
            }
            res.setHeader("Mcp-Session-Id", session.id);
          }
          res.statusCode = 200;
          res.setHeader("Content-Type", "text/event-stream; charset=utf-8");
          res.setHeader("Cache-Control", "no-cache");
          res.setHeader("Connection", "keep-alive");
          res.write(": connected\n\n");
          res.write(
            `event: message\ndata: ${JSON.stringify({
              jsonrpc: "2.0",
              method: "notifications/message",
              params: { level: "info", message: "mcp session ready" },
            })}\n\n`,
          );
          res.end();
          return;
        }

        if (req.method === "DELETE") {
          action = "MCP_SESSION_DELETE";
          if (!sessionHeader) {
            sendJson(res, 400, {
              code: "INVALID_REQUEST",
              message: "缺少 Mcp-Session-Id",
              request_id: requestId,
            });
            return;
          }
          if (!mcpSessions.delete(sessionHeader, auth.callerId)) {
            sendJson(res, 404, {
              code: "INVALID_REQUEST",
              message: "MCP session 不存在或已过期",
              request_id: requestId,
            });
            return;
          }
          res.statusCode = 204;
          res.end();
          return;
        }

        if (req.method !== "POST") {
          sendJson(res, 405, { code: "INVALID_REQUEST", message: "MCP 仅支持 POST/GET/DELETE", request_id: requestId });
          return;
        }

        action = "MCP";
        const body = await readJson(req);
        const method =
          body && typeof body === "object" && !Array.isArray(body)
            ? String((body as { method?: unknown }).method ?? "")
            : "";

        let sessionId = sessionHeader;
        if (sessionId) {
          const session = mcpSessions.get(sessionId, auth.callerId);
          if (!session) {
            sendJson(res, 404, {
              code: "INVALID_REQUEST",
              message: "MCP session 不存在或已过期",
              request_id: requestId,
            });
            return;
          }
          sessionId = session.id;
        }

        const mcp = new McpServer(context.tools, auth, {
          onAudit: (input) => store.recordAudit(input),
          checkToolRateLimit: (toolName) => mcpLimiter.check(auth.callerId, toolName),
        });
        const response = await mcp.handle(body);

        // 只有成功的 initialize 才创建新会话；其余请求沿用传入的会话
        if (method === "initialize" && response && !("error" in response)) {
          sessionId = mcpSessions.create(auth.callerId).id;
        }
        if (sessionId) {
          res.setHeader("Mcp-Session-Id", sessionId);
        }
        if (!response) {
          res.statusCode = 202;
          res.end();
          return;
        }
        sendJson(res, 200, response);
        return;
      }

      const segments = url.pathname.replace(/^\/v1\//, "").split("/");

      // 首次接入配置：读写 service_setting，保存后由 main 触发热重建
      if (segments[0] === "setup" && context.setup) {
        if (!auth.scopes.includes("admin.manage")) {
          throw new ServiceError("FORBIDDEN_SCOPE", "调用方缺少权限：admin.manage");
        }
        const sub = segments[1] ?? "";
        action = `SETUP_${sub.toUpperCase().replace(/-/g, "_")}`;
        if (segments.length === 2 && sub === "status" && req.method === "GET") {
          sendJson(res, 200, { ...context.setup.status(), request_id: requestId });
          return;
        }
        if (segments.length === 2 && sub === "save" && req.method === "POST") {
          const body = (await readJson(req)) as { fields?: unknown };
          const fields =
            body.fields && typeof body.fields === "object" && !Array.isArray(body.fields)
              ? (body.fields as Record<string, unknown>)
              : {};
          sendJson(res, 200, {
            ...context.setup.save(fields, auth.callerId),
            request_id: requestId,
          });
          return;
        }
        if (segments.length === 2 && sub === "test" && req.method === "POST") {
          const body = (await readJson(req)) as { fields?: unknown };
          const fields =
            body.fields && typeof body.fields === "object" && !Array.isArray(body.fields)
              ? (body.fields as Record<string, unknown>)
              : {};
          sendJson(res, 200, { ...(await context.setup.test(fields)), request_id: requestId });
          return;
        }
        if (segments.length === 2 && sub === "reset" && req.method === "POST") {
          sendJson(res, 200, { ...context.setup.reset(auth.callerId), request_id: requestId });
          return;
        }
        if (segments.length === 2 && sub === "revoke-owner" && req.method === "POST") {
          sendJson(res, 200, {
            ...context.setup.revokeOwner(auth.callerId),
            request_id: requestId,
          });
          return;
        }
        sendJson(res, 404, { code: "INVALID_REQUEST", message: "配置接口不存在", request_id: requestId });
        return;
      }

      if (segments[0] === "capabilities" && segments.length === 1 && req.method === "GET") {
        action = "CAPABILITIES_QUERY";
        const result = getCapabilities({ config: context.config, store }, auth);
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "reachability" && segments.length === 1 && req.method === "POST") {
        action = "REACHABILITY_CHECK";
        const body = (await readJson(req)) as Record<string, unknown>;
        const result = checkReachability({ config: context.config, store }, auth, {
          channel: body.channel,
          userIds: body.user_ids,
          groupNames: body.group_names,
        });
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "messages" && segments.length === 1 && req.method === "POST") {
        action = "MESSAGE_SEND";
        if (!context.config.enabled) {
          throw new ServiceError("WECOM_DISABLED", "企微能力未启用");
        }
        const body = (await readJson(req)) as Record<string, unknown>;
        const conversationKey =
          typeof body.conversation_key === "string" ? body.conversation_key.trim() : "";
        const toUserId = typeof body.to_user_id === "string" ? body.to_user_id.trim() : "";
        const toChatId = typeof body.to_chat_id === "string" ? body.to_chat_id.trim() : "";
        const toGroupName =
          typeof body.to_group_name === "string" ? body.to_group_name.trim() : "";
        if (conversationKey && (toUserId || toChatId || toGroupName)) {
          throw new ServiceError(
            "INVALID_REQUEST",
            "conversation_key 与 to_user_id/to_chat_id/to_group_name 只能二选一",
          );
        }
        const idempotencyKey =
          headerValue(req.headers["idempotency-key"]) ??
          (body.idempotency_key ? String(body.idempotency_key) : undefined);
        const depsAll = {
          config: context.config,
          store,
          client: context.client,
          ...(context.bot ? { bot: context.bot } : {}),
          ...(context.kf ? { kf: context.kf } : {}),
        };
        const result =
          !conversationKey && (toUserId || toChatId || toGroupName)
            ? await sendToTarget(depsAll, auth, {
                ...(toUserId ? { userId: toUserId } : {}),
                ...(toChatId ? { chatId: toChatId } : {}),
                ...(!toChatId && toGroupName ? { groupName: toGroupName } : {}),
                text: body.text,
                markdown: body.markdown === true,
                channel: body.channel,
                idempotencyKey,
                clientMessageId: body.client_message_id,
                origin: body.origin,
                causationId: body.causation_id,
                preflight: body.preflight === true,
                hop: body.hop,
              })
            : await sendConversationMessage(
                {
                  config: context.config,
                  store,
                  client: context.client,
                  ...(context.bot ? { bot: context.bot } : {}),
                },
                auth,
                {
                  conversationKey,
                  text: body.text === undefined ? undefined : String(body.text),
                  markdown: body.markdown === true,
                  mediaId: body.media_id ? String(body.media_id) : undefined,
                  mediaType: body.media_type ? String(body.media_type) as "image" | "voice" | "video" | "file" : undefined,
                  idempotencyKey,
                },
              );
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "reply" && segments.length === 1 && req.method === "POST") {
        action = "MESSAGE_REPLY";
        const body = (await readJson(req)) as Record<string, unknown>;
        const result = await replyToConversation(
          {
            config: context.config,
            store,
            client: context.client,
            ...(context.bot ? { bot: context.bot } : {}),
            ...(context.kf ? { kf: context.kf } : {}),
          },
          auth,
          {
            conversationKey: body.conversation_key,
            text: body.text,
            channel: body.channel,
            idempotencyKey:
              headerValue(req.headers["idempotency-key"]) ?? body.idempotency_key,
          },
        );
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      // 通用 Webhook 回写适配：第三方平台的 reply_url 报文固定为
      // { accountId, peerId, text, contextToken }，这里映射为统一回复所需的
      // { conversation_key, text, idempotency_key }；路径中的 adapter 名只用于区分来源。
      // 同时支持 /v1/adapters/reply 与 /v1/adapters/{adapter}/reply。
      if (
        segments[0] === "adapters" &&
        (segments.length === 2 || segments.length === 3) &&
        segments[segments.length - 1] === "reply" &&
        req.method === "POST"
      ) {
        action = "MESSAGE_REPLY_ADAPTER";
        const body = (await readJson(req)) as Record<string, unknown>;
        const peerId = typeof body.peerId === "string" ? body.peerId.trim() : "";
        const accountId = typeof body.accountId === "string" ? body.accountId.trim() : "";
        const contextToken = typeof body.contextToken === "string" ? body.contextToken.trim() : "";
        const result = await replyToConversation(
          {
            config: context.config,
            store,
            client: context.client,
            ...(context.bot ? { bot: context.bot } : {}),
            ...(context.kf ? { kf: context.kf } : {}),
          },
          auth,
          {
            conversationKey: peerId || accountId,
            text: body.text,
            idempotencyKey: headerValue(req.headers["idempotency-key"]) || contextToken || undefined,
          },
        );
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "directory" && req.method === "GET") {
        const depsDirectory = {
          config: context.config,
          store,
          client: context.client,
          directory: context.directory,
        };
        if (segments.length === 2 && segments[1] === "users") {
          action = "DIRECTORY_SEARCH";
          const result = await searchDirectoryUsers(depsDirectory, auth, {
            query: url.searchParams.get("query") ?? undefined,
            limit: url.searchParams.get("limit") ?? undefined,
            departmentId: url.searchParams.get("department_id") ?? undefined,
          });
          sendJson(res, 200, { ...result, request_id: requestId });
          return;
        }
        if (segments.length === 3 && segments[1] === "users") {
          action = "DIRECTORY_GET_USER";
          let userid = segments[2]!;
          try {
            userid = decodeURIComponent(userid);
          } catch {
            throw new ServiceError("INVALID_REQUEST", "userid 编码非法");
          }
          const result = await getDirectoryUser(depsDirectory, auth, { userid });
          sendJson(res, 200, { ...result, request_id: requestId });
          return;
        }
        if (segments.length === 2 && segments[1] === "departments") {
          action = "DIRECTORY_DEPARTMENTS";
          const result = await listDirectoryDepartments(depsDirectory, auth);
          sendJson(res, 200, { ...result, request_id: requestId });
          return;
        }
        if (segments.length === 2 && segments[1] === "tags") {
          action = "DIRECTORY_TAGS";
          const result = await listDirectoryTags(depsDirectory, auth);
          sendJson(res, 200, { ...result, request_id: requestId });
          return;
        }
      }

      if (segments[0] === "conversations" && segments.length === 1 && req.method === "GET") {
        action = "CONVERSATION_LIST";
        const result = await listConversations({ store }, auth, {
          kind: url.searchParams.get("kind") ?? undefined,
          channel: url.searchParams.get("channel") ?? undefined,
          keyword: url.searchParams.get("keyword") ?? undefined,
          limit: url.searchParams.get("limit") ?? undefined,
          offset: url.searchParams.get("offset") ?? undefined,
        });
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "conversation-aliases" && segments.length === 1) {
        if (req.method === "GET") {
          action = "CONVERSATION_ALIAS_LIST";
          const result = listConversationAliasesView({ store }, auth, {
            aliasType: url.searchParams.get("alias_type") ?? undefined,
            limit: url.searchParams.get("limit") ?? undefined,
          });
          sendJson(res, 200, { ...result, request_id: requestId });
          return;
        }
        if (req.method === "POST") {
          action = "CONVERSATION_ALIAS_SET";
          const body = (await readJson(req)) as Record<string, unknown>;
          const result = setConversationAlias({ config: context.config, store }, auth, {
            aliasType: body.alias_type,
            externalId: body.external_id,
            displayName: body.display_name,
          });
          sendJson(res, 200, { ...result, request_id: requestId });
          return;
        }
      }

      if (segments[0] === "conversation-aliases" && segments.length === 2 && req.method === "DELETE") {
        action = "CONVERSATION_ALIAS_DELETE";
        const result = deleteConversationAlias({ store }, auth, segments[1]!);
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "messages" && segments.length === 2 && segments[1] === "card" && req.method === "POST") {
        action = "MESSAGE_CARD_SEND";
        const body = (await readJson(req)) as Record<string, unknown>;
        const result = await sendCardMessage(
          { config: context.config, store, client: context.client },
          auth,
          {
            conversationKey: String(body.conversation_key ?? ""),
            templateCard: body.template_card as Record<string, unknown>,
            idempotencyKey: body.idempotency_key ? String(body.idempotency_key) : undefined,
          },
        );
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "messages" && segments.length === 2 && segments[1] === "push" && req.method === "POST") {
        action = "MESSAGE_PUSH";
        const body = (await readJson(req)) as Record<string, unknown>;
        const idempotencyKey = headerValue(req.headers["idempotency-key"]) ?? body.idempotency_key;
        const result = await createMessagePushAction({ config: context.config, store, client: context.client }, auth, {
          users: body.users,
          departments: body.departments,
          tags: body.tags,
          chatIds: body.chat_ids,
          text: body.text,
          markdown: body.markdown,
          idempotencyKey,
        });
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "media" && segments.length === 2 && segments[1] === "upload" && req.method === "POST") {
        action = "MEDIA_UPLOAD";
        const body = (await readJson(req, MAX_MEDIA_BODY_BYTES)) as Record<string, unknown>;
        const result = await uploadMedia(
          { config: context.config, store, client: context.client },
          auth,
          {
            mediaType: String(body.media_type ?? ""),
            fileName: String(body.file_name ?? ""),
            contentBase64: String(body.content_base64 ?? ""),
          },
        );
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "media" && segments.length === 2 && req.method === "GET") {
        action = "MEDIA_DOWNLOAD";
        if (!auth.scopes.includes("media.read")) {
          throw new ServiceError("FORBIDDEN_SCOPE", "调用方缺少权限：media.read");
        }
        const media = store.getMedia(segments[1]!);
        if (!media || !existsSync(media.file_path)) {
          store.recordAudit({
            requestId,
            caller: auth.callerId,
            action,
            resource: `media:${segments[1]!}`,
            decision: "DENY",
            result: "REJECTED",
            errorCode: "INVALID_REQUEST",
          });
          throw new ServiceError("INVALID_REQUEST", "媒体不存在或已过期");
        }
        const buffer = readFileSync(media.file_path);
        store.recordAudit({
          requestId,
          caller: auth.callerId,
          action,
          resource: `media:${media.id}`,
          decision: "ALLOW",
          result: "SUCCESS",
          detail: { size: buffer.length, media_type: media.media_type },
        });
        sendBinary(res, 200, media.content_type ?? "application/octet-stream", buffer, media.file_name ?? undefined);
        return;
      }

      if (segments[0] === "smartsheet" && segments.length === 2 && req.method === "POST") {
        const body = (await readJson(req)) as Record<string, unknown>;
        const smartSheetDeps = {
          config: context.config,
          store,
          smartSheet: context.smartSheet,
          robotSmartSheet: context.robotSmartSheet,
          client: context.client,
        };
        if (segments[1] === "describe") {
          action = "SMARTSHEET_DESCRIBE";
          const result = await describeSmartSheet(smartSheetDeps, auth, {
            docId: body.doc_id ?? body.docid,
            docUrl: body.doc_url,
            sheetTitle: body.sheet_title,
          });
          sendJson(res, 200, { ...result, request_id: requestId });
          return;
        }
        if (segments[1] === "query") {
          action = "SMARTSHEET_QUERY";
          const result = await querySmartSheet(smartSheetDeps, auth, {
            docId: body.doc_id ?? body.docid,
            docUrl: body.doc_url,
            sheetTitle: body.sheet_title,
            fieldTitles: body.field_titles,
            filter: body.filter,
            sort: body.sort,
            limit: body.limit,
            cursor: body.cursor,
          });
          sendJson(res, 200, { ...result, request_id: requestId });
          return;
        }
        if (segments[1] === "upsert") {
          action = "SMARTSHEET_UPSERT";
          const idempotencyKey =
            headerValue(req.headers["idempotency-key"]) ?? body.idempotency_key;
          const result = await upsertSmartSheet(smartSheetDeps, auth, {
            docId: body.doc_id ?? body.docid,
            docUrl: body.doc_url,
            sheetTitle: body.sheet_title,
            recordId: body.record_id,
            values: body.values,
            idempotencyKey,
          });
          sendJson(res, 200, { ...result, request_id: requestId });
          return;
        }
        if (segments[1] === "batch-upsert") {
          action = "SMARTSHEET_BATCH_UPSERT";
          const idempotencyKey =
            headerValue(req.headers["idempotency-key"]) ?? body.idempotency_key;
          const result = await createBatchUpsertAction(smartSheetDeps, auth, {
            docId: body.doc_id ?? body.docid,
            docUrl: body.doc_url,
            sheetTitle: body.sheet_title,
            items: body.items,
            idempotencyKey,
          });
          sendJson(res, 200, { ...result, request_id: requestId });
          return;
        }
        if (segments[1] === "op") {
          action = "SMARTSHEET_OP";
          // 兼容两种写法：扁平参数（官方工具参数直接平铺）或嵌在 args 里
          const { operation, doc_id, docid, doc_url, args, ...rest } = body;
          const nested =
            args && typeof args === "object" && !Array.isArray(args)
              ? (args as Record<string, unknown>)
              : {};
          const result = await invokeSmartSheetOperation(smartSheetDeps, auth, {
            operation,
            docId: doc_id ?? docid,
            docUrl: doc_url,
            args: { ...rest, ...nested },
          });
          sendJson(res, 200, { ...result, request_id: requestId });
          return;
        }
      }

      if (segments[0] === "actions" && segments.length === 2 && segments[1] === "mine" && req.method === "GET") {
        action = "ACTION_LIST_MINE";
        const result = listMyPendingActionsView({ config: context.config, store }, auth, {
          status: url.searchParams.get("status") ?? undefined,
          limit: url.searchParams.get("limit") ?? undefined,
        });
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "actions" && segments.length === 3 && segments[1] === "mine" && req.method === "GET") {
        action = "ACTION_STATUS_MINE";
        const view = getMyPendingActionView({ config: context.config, store }, auth, segments[2]!);
        sendJson(res, 200, { ...view, request_id: requestId });
        return;
      }

      if (segments[0] === "actions" && segments.length === 1 && req.method === "GET") {
        action = "ACTION_LIST";
        const result = listPendingActionsView({ config: context.config, store }, auth, {
          status: url.searchParams.get("status") ?? undefined,
          limit: url.searchParams.get("limit") ?? undefined,
        });
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "actions" && segments.length === 2 && req.method === "GET") {
        action = "ACTION_STATUS";
        const view = getPendingActionView({ config: context.config, store }, auth, segments[1]!);
        sendJson(res, 200, { ...view, request_id: requestId });
        return;
      }

      if (segments[0] === "actions" && segments.length === 3 && segments[2] === "confirm") {
        action = "ACTION_CONFIRM";
        if (req.method !== "POST") {
          sendJson(res, 405, { code: "INVALID_REQUEST", message: "确认操作仅支持 POST", request_id: requestId });
          return;
        }
        const result = await confirmPendingAction(
          {
            config: context.config,
            store,
            smartSheet: context.smartSheet,
            robotSmartSheet: context.robotSmartSheet,
            client: context.client,
          },
          auth,
          segments[1]!,
        );
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "actions" && segments.length === 3 && segments[2] === "cancel") {
        action = "ACTION_CANCEL";
        if (req.method !== "POST") {
          sendJson(res, 405, { code: "INVALID_REQUEST", message: "取消操作仅支持 POST", request_id: requestId });
          return;
        }
        const result = cancelPendingAction({ config: context.config, store }, auth, segments[1]!);
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "flows" && segments.length === 2 && segments[1] === "doc-create-share" && req.method === "POST") {
        action = "FLOW_DOC_CREATE_SHARE";
        const body = (await readJson(req)) as Record<string, unknown>;
        const result = await createDocAndShare(
          { config: context.config, store, client: context.client, smartSheet: context.smartSheet, robotSmartSheet: context.robotSmartSheet, doc: context.doc, kf: context.kf, bot: context.bot, directory: context.directory },
          auth,
          {
            docType: body.doc_type,
            name: body.name,
            content: body.content,
            contentType: body.content_type,
            sheetTitle: body.sheet_title,
            fields: body.fields,
            members: body.members,
            notifyUsers: body.notify_users,
            notifyChatIds: body.notify_chat_ids,
            notifyText: body.notify_text,
            channel: body.channel,
          },
        );
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "resources" && segments.length === 1 && req.method === "GET") {
        action = "RESOURCE_LIST";
        const result = listAppResourcesView({ store }, auth, {
          plane: url.searchParams.get("plane") ?? undefined,
          type: url.searchParams.get("type") ?? undefined,
          parentId: url.searchParams.get("parent_id") ?? undefined,
          keyword: url.searchParams.get("keyword") ?? undefined,
          caller: url.searchParams.get("caller") ?? undefined,
          limit: url.searchParams.get("limit") ?? undefined,
          offset: url.searchParams.get("offset") ?? undefined,
        }, { shared: context.config.resourceLedgerShared !== false });
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "resources" && segments.length === 2 && segments[1] === "resolve" && req.method === "POST") {
        action = "RESOURCE_RESOLVE";
        const body = (await readJson(req)) as Record<string, unknown>;
        const result = await resolveResourceTool(
          { config: context.config, store, doc: context.doc },
          auth,
          {
            docId: body.doc_id ?? body.docid,
            docUrl: body.doc_url,
            keyword: body.keyword,
            title: body.title,
            aliasType: body.alias_type,
            aliasName: body.alias_name,
            type: body.type,
            plane: body.plane,
            limit: body.limit,
          },
        );
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "docs" && segments.length === 2 && segments[1] === "create" && req.method === "POST") {
        action = "DOC_CREATE";
        const body = (await readJson(req)) as Record<string, unknown>;
        const result = await createDoc({ config: context.config, store, doc: context.doc }, auth, {
          docType: body.doc_type,
          name: body.name,
          content: body.content,
          contentType: body.content_type,
          sheetTitle: body.sheet_title,
          fields: body.fields,
        });
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "docs" && segments.length === 2 && segments[1] === "edit" && req.method === "POST") {
        action = "DOC_EDIT";
        const body = (await readJson(req)) as Record<string, unknown>;
        const result = await editDoc({ config: context.config, store, doc: context.doc }, auth, {
          docId: body.doc_id ?? body.docid,
          docUrl: body.doc_url,
          target: body.target,
          operation: body.operation,
          content: body.content,
          contentType: body.content_type,
          pageId: body.page_id,
          sheetId: body.sheet_id,
          gridData: body.grid_data,
          row: body.row,
          version: body.version,
        });
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "docs" && segments.length === 2 && segments[1] === "share" && req.method === "POST") {
        action = "DOC_SHARE";
        const body = (await readJson(req)) as Record<string, unknown>;
        const result = await shareDoc({ config: context.config, store, doc: context.doc }, auth, {
          docId: body.doc_id ?? body.docid,
          docUrl: body.doc_url,
          members: body.members,
        });
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "docs" && segments.length === 2 && segments[1] === "search" && req.method === "POST") {
        action = "DOC_SEARCH";
        const body = (await readJson(req)) as Record<string, unknown>;
        const result = await searchDocs({ config: context.config, store, doc: context.doc }, auth, {
          keywords: body.keywords,
          limit: body.limit,
          cursor: body.cursor,
          docTypes: body.doc_types,
          searchScope: body.search_scope,
          creators: body.creators,
          visitors: body.visitors,
          createdAfter: body.created_after,
          createdBefore: body.created_before,
          openedAfter: body.opened_after,
          openedBefore: body.opened_before,
          sortBy: body.sort_by,
        });
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "docs" && segments.length === 2 && segments[1] === "read" && req.method === "POST") {
        action = "DOC_READ";
        const body = (await readJson(req)) as Record<string, unknown>;
        const result = await readDoc({ config: context.config, store, doc: context.doc }, auth, {
          docId: body.doc_id ?? body.docid,
          docUrl: body.doc_url,
        });
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "docs" && segments.length === 2 && req.method === "GET") {
        action = "DOC_READ";
        let docId = segments[1]!;
        try {
          docId = decodeURIComponent(docId);
        } catch {
          throw new ServiceError("INVALID_REQUEST", "doc_id 编码非法");
        }
        const result = await readDoc({ config: context.config, store, doc: context.doc }, auth, {
          docId,
        });
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "kf") {
        if (segments.length === 2 && segments[1] === "accounts" && req.method === "GET") {
          action = "KF_ACCOUNTS";
          const result = await listKfAccounts({ config: context.config, store, kf: context.kf }, auth, {
            limit: url.searchParams.get("limit") ?? undefined,
            offset: url.searchParams.get("offset") ?? undefined,
          });
          sendJson(res, 200, { ...result, request_id: requestId });
          return;
        }
        if (segments.length === 2 && segments[1] === "state" && req.method === "GET") {
          action = "KF_STATE";
          const result = await getKfState({ config: context.config, store, kf: context.kf }, auth, {
            openKfId: url.searchParams.get("open_kf_id"),
            externalUserId: url.searchParams.get("external_user_id"),
          });
          sendJson(res, 200, { ...result, request_id: requestId });
          return;
        }
        if (segments.length === 2 && segments[1] === "messages") {
          action = "KF_SEND";
          if (req.method !== "POST") {
            sendJson(res, 405, { code: "INVALID_REQUEST", message: "客服消息仅支持 POST", request_id: requestId });
            return;
          }
          const body = (await readJson(req)) as Record<string, unknown>;
          const idempotencyKey =
            headerValue(req.headers["idempotency-key"]) ?? body.idempotency_key;
          const depsKf = { config: context.config, store, kf: context.kf };
          const hasMedia = typeof body.media_id === "string" && body.media_id.trim() !== "";
          const hasText = typeof body.text === "string" && body.text.trim() !== "";
          if (hasMedia && hasText) {
            throw new ServiceError(
              "INVALID_REQUEST",
              "text 与 media_id 只能二选一；需要配文请分两次发送",
            );
          }
          const result = hasMedia
            ? await sendKfMedia(depsKf, auth, {
                openKfId: body.open_kf_id,
                externalUserId: body.external_user_id,
                mediaId: body.media_id,
                mediaType: body.media_type,
                title: body.title,
                description: body.description,
                idempotencyKey,
              })
            : await sendKfText(depsKf, auth, {
                openKfId: body.open_kf_id,
                externalUserId: body.external_user_id,
                text: body.text,
                idempotencyKey,
              });
          sendJson(res, 200, { ...result, request_id: requestId });
          return;
        }
        if (segments.length === 2 && segments[1] === "handoff") {
          action = "KF_HANDOFF";
          if (req.method !== "POST") {
            sendJson(res, 405, { code: "INVALID_REQUEST", message: "转人工仅支持 POST", request_id: requestId });
            return;
          }
          const body = (await readJson(req)) as Record<string, unknown>;
          const result = await handoffKf({ config: context.config, store, kf: context.kf }, auth, {
            openKfId: body.open_kf_id,
            externalUserId: body.external_user_id,
            servicerUserId: body.servicer_user_id,
          });
          sendJson(res, 200, { ...result, request_id: requestId });
          return;
        }
        sendJson(res, 405, { code: "INVALID_REQUEST", message: "不支持的客服接口", request_id: requestId });
        return;
      }

      if (segments[0] === "bot" && segments.length === 2 && segments[1] === "messages" && req.method === "POST") {
        // 媒体以 base64 传输，复用 media/upload 的更大上限
        const body = (await readJson(req, MAX_MEDIA_BODY_BYTES)) as Record<string, unknown>;
        const idempotencyKey = headerValue(req.headers["idempotency-key"]) ?? body.idempotency_key;
        const hasMedia = typeof body.content_base64 === "string" && body.content_base64.trim() !== "";
        const hasText = (typeof body.text === "string" && body.text.trim() !== "") || body.card;
        if (hasMedia && hasText) {
          throw new ServiceError(
            "INVALID_REQUEST",
            "text/card 与 content_base64 只能二选一；需要配文请分两次发送",
          );
        }
        action = hasMedia ? "BOT_SEND_MEDIA" : "BOT_SEND";
        const deps = { config: context.config, store, bot: context.bot };
        const result = hasMedia
          ? await sendBotMedia(deps, auth, {
              chatType: body.chat_type,
              chatId: body.chat_id,
              mediaType: body.media_type,
              fileName: body.file_name,
              contentBase64: body.content_base64,
              title: body.title,
              description: body.description,
              idempotencyKey,
            })
          : await sendBotMessage(deps, auth, {
              chatType: body.chat_type,
              chatId: body.chat_id,
              text: body.text,
              card: body.card,
              markdown: body.markdown,
              idempotencyKey,
            });
        sendJson(res, 200, { ...result, request_id: requestId });
        return;
      }

      if (segments[0] === "resource-acls") {
        action = `RESOURCE_ACL_${req.method ?? "GET"}`;
        handleResourceAcls(req, res, url, segments, auth, requestId);
        return;
      }

      if (segments[0] === "deliveries") {
        action = `DELIVERY_${req.method ?? "GET"}`;
        handleDeliveries(req, res, url, segments, auth, requestId);
        return;
      }

      if (segments[0] === "outbound-jobs") {
        action = `OUTBOUND_${req.method ?? "GET"}`;
        handleOutboundJobs(req, res, url, segments, auth, requestId);
        return;
      }

      if (segments[0] === "bindings") {
        action = `BINDING_${req.method ?? "GET"}`;
        handleBindings(req, res, url, segments, auth, requestId);
        return;
      }

      if (segments[0] === "subscriptions") {
        action = `SUBSCRIPTION_${req.method ?? "GET"}`;
        handleSubscriptions(req, res, segments, auth, requestId);
        return;
      }

      if (segments[0] === "audit" && req.method === "GET" && segments.length === 1) {
        action = "AUDIT_QUERY";
        if (!auth.scopes.includes("audit.read")) {
          throw new ServiceError("FORBIDDEN_SCOPE", "调用方缺少权限：audit.read");
        }
        const limit = Math.min(
          Math.max(Number(url.searchParams.get("limit") ?? 50) || 50, 1),
          200,
        );
        const items = store.listAudit({
          requestId: url.searchParams.get("request_id") ?? undefined,
          caller: url.searchParams.get("caller") ?? undefined,
          action: url.searchParams.get("action") ?? undefined,
          decision: url.searchParams.get("decision") ?? undefined,
          from: url.searchParams.get("from") ?? undefined,
          to: url.searchParams.get("to") ?? undefined,
          limit,
        });
        sendJson(res, 200, { items, request_id: requestId });
        return;
      }

      if (segments[0] === "events" && segments.length === 2 && segments[1] === "recent" && req.method === "GET") {
        action = "EVENT_QUERY";
        if (!auth.scopes.includes("admin.manage")) {
          throw new ServiceError("FORBIDDEN_SCOPE", "调用方缺少权限：admin.manage");
        }
        const limit = Math.min(
          Math.max(Number(url.searchParams.get("limit") ?? 50) || 50, 1),
          200,
        );
        const since = url.searchParams.get("since") ?? undefined;
        if (since && Number.isNaN(Date.parse(since))) {
          throw new ServiceError("INVALID_REQUEST", "since 必须是 ISO 时间");
        }
        const directionParam = (url.searchParams.get("direction") ?? "").toLowerCase();
        if (directionParam && directionParam !== "inbound" && directionParam !== "outbound") {
          throw new ServiceError("INVALID_REQUEST", "direction 只能是 inbound 或 outbound");
        }
        const items = store
          .listRecentInboundJobs(limit, since, {
            ...(directionParam ? { direction: directionParam as "inbound" | "outbound" } : {}),
            subjectId: url.searchParams.get("subject_id") ?? undefined,
            conversationKey: url.searchParams.get("conversation_key") ?? undefined,
          })
          .map((row) => {
            let event: unknown = null;
            try {
              event = JSON.parse(row.payload) as unknown;
            } catch {
              event = null;
            }
            const record = event as Record<string, unknown> | null;
            return {
              id: row.id,
              conversation_key: row.conversation_key,
              external_user_id: row.external_user_id,
              external_chat_id: row.external_chat_id,
              msg_type: row.msg_type,
              direction: record?.direction === "outbound" ? "outbound" : "inbound",
              status: row.status,
              last_error: row.last_error,
              created_at: row.created_at,
              event,
            };
          });
        sendJson(res, 200, { items, request_id: requestId });
        return;
      }

      if (segments[0] === "status" && req.method === "GET" && segments.length === 1) {
        action = "STATUS_QUERY";
        if (!auth.scopes.includes("admin.manage")) {
          throw new ServiceError("FORBIDDEN_SCOPE", "调用方缺少权限：admin.manage");
        }
        const stats = store.stats();
        const snapshot = metrics.snapshot();
        sendJson(res, 200, {
          enabled: context.config.enabled,
          callback_path: context.config.callbackPath,
          stats,
          metrics: snapshot,
          alerts: computeAlerts(stats, snapshot),
          request_id: requestId,
        });
        return;
      }

      sendJson(res, 404, { code: "INVALID_REQUEST", message: "接口不存在", request_id: requestId });
    } catch (err) {
      const error = toServiceError(err);
      if (
        error.code === "UNAUTHENTICATED" ||
        error.code === "FORBIDDEN_SCOPE" ||
        error.code === "IDENTITY_UNBOUND"
      ) {
        const details = error.details as { caller_id?: unknown; act_as?: unknown } | undefined;
        store.recordAudit({
          requestId,
          caller: typeof details?.caller_id === "string" ? details.caller_id : "unknown",
          action,
          decision: "DENY",
          result: "REJECTED",
          errorCode: error.code,
          detail: typeof details?.act_as === "string" ? { act_as: details.act_as } : null,
        });
      }
      sendJson(res, error.status, {
        code: error.code,
        message: error.message,
        request_id: requestId,
        ...(error.details ? { details: error.details } : {}),
      });
    }
  }

  function handleCallback(req: IncomingMessage, res: ServerResponse, url: URL, context: RestDeps): void {
    if (!context.config.enabled) {
      sendText(res, 503, "wecom disabled");
      return;
    }
    // 未完成首次配置时回调无法验签，明确返回 503 而不是 500
    if (!context.config.corpId || !context.config.encodingAESKey) {
      sendText(res, 503, "wecom callback not configured");
      return;
    }
    void (async () => {
      try {
        if (req.method === "GET") {
          const result = ingestor.verifyUrl(url.searchParams);
          sendText(res, result.status, result.body);
          return;
        }
        if (req.method !== "POST") {
          sendText(res, 405, "method not allowed");
          return;
        }
        const raw = await readRaw(req);
        const startedAt = Date.now();
        try {
          const result = ingestor.handleCallback(raw, url.searchParams);
          metrics.inc("wecom_callback_total", { result: "success" });
          metrics.observe("wecom_callback_duration_ms", Date.now() - startedAt);
          sendText(res, result.status, result.body);
        } catch (err) {
          metrics.inc("wecom_callback_total", { result: "rejected" });
          throw err;
        }
      } catch (err) {
        const error = toServiceError(err);
        log.warn("callback rejected", { code: error.code, message: error.message });
        sendText(res, error.status, error.code);
      }
    })();
  }

  function handleKfCallback(req: IncomingMessage, res: ServerResponse, url: URL, context: RestDeps): void {
    if (!context.kfIngestor) {
      sendText(res, 503, "kf callback not configured");
      return;
    }
    if (!context.config.enabled) {
      sendText(res, 503, "wecom disabled");
      return;
    }
    void (async () => {
      try {
        if (req.method === "GET") {
          const result = context.kfIngestor!.verifyUrl(url.searchParams);
          sendText(res, result.status, result.body);
          return;
        }
        if (req.method !== "POST") {
          sendText(res, 405, "method not allowed");
          return;
        }
        const raw = await readRaw(req);
        const startedAt = Date.now();
        try {
          const result = await context.kfIngestor!.handleCallback(raw, url.searchParams);
          metrics.inc("wecom_kf_callback_total", { result: "success" });
          metrics.observe("wecom_kf_callback_duration_ms", Date.now() - startedAt);
          sendText(res, result.status, result.body);
        } catch (err) {
          metrics.inc("wecom_kf_callback_total", { result: "rejected" });
          throw err;
        }
      } catch (err) {
        const error = toServiceError(err);
        log.warn("kf callback rejected", { code: error.code, message: error.message });
        sendText(res, error.status, error.code);
      }
    })();
  }

  function handleBotCallback(req: IncomingMessage, res: ServerResponse, url: URL, context: RestDeps): void {
    if (!context.botIngestor) {
      sendText(res, 503, "bot callback not configured");
      return;
    }
    if (!context.config.enabled) {
      sendText(res, 503, "wecom disabled");
      return;
    }
    void (async () => {
      try {
        if (req.method === "GET") {
          const result = context.botIngestor!.verifyUrl(url.searchParams);
          sendText(res, result.status, result.body);
          return;
        }
        if (req.method !== "POST") {
          sendText(res, 405, "method not allowed");
          return;
        }
        const raw = await readRaw(req);
        const startedAt = Date.now();
        try {
          const result = context.botIngestor!.handleCallback(raw, url.searchParams);
          metrics.inc("wecom_bot_callback_total", { result: "success" });
          metrics.observe("wecom_bot_callback_duration_ms", Date.now() - startedAt);
          sendText(res, result.status, result.body);
        } catch (err) {
          metrics.inc("wecom_bot_callback_total", { result: "rejected" });
          throw err;
        }
      } catch (err) {
        const error = toServiceError(err);
        log.warn("bot callback rejected", { code: error.code, message: error.message });
        sendText(res, error.status, error.code);
      }
    })();
  }

  function handleBindings(
    req: IncomingMessage,
    res: ServerResponse,
    url: URL,
    segments: string[],
    auth: AuthContext,
    requestId: string,
  ): void {
    if (!auth.scopes.includes("admin.manage")) {
      throw new ServiceError("FORBIDDEN_SCOPE", "调用方缺少权限：admin.manage");
    }
    void (async () => {
      try {
        if (segments.length === 1 && req.method === "GET") {
          const subjectId = url.searchParams.get("subject_id")?.trim();
          const externalUserId = url.searchParams.get("external_user_id")?.trim();
          if (subjectId) {
            const binding = store.getBindingBySubject(subjectId);
            if (!binding) {
              throw new ServiceError("INVALID_REQUEST", `主体 ${subjectId} 没有有效绑定`);
            }
            sendJson(res, 200, { items: [binding], request_id: requestId });
            return;
          }
          if (externalUserId) {
            const binding = store.getBinding(externalUserId);
            if (!binding) {
              throw new ServiceError("INVALID_REQUEST", `企微用户 ${externalUserId} 没有有效绑定`);
            }
            sendJson(res, 200, { items: [binding], request_id: requestId });
            return;
          }
          sendJson(res, 200, { items: store.listBindings(), request_id: requestId });
          return;
        }
        if (segments.length === 1 && req.method === "POST") {
          const body = (await readJson(req)) as Record<string, unknown>;
          const externalUserId = String(body.external_user_id ?? "").trim();
          const subjectId = String(body.subject_id ?? "").trim();
          if (!externalUserId || !subjectId) {
            throw new ServiceError("INVALID_REQUEST", "external_user_id 与 subject_id 必填");
          }
          if (store.getBinding(externalUserId)) {
            throw new ServiceError("INVALID_REQUEST", "该企微用户已绑定");
          }
          const binding = store.createBinding(externalUserId, subjectId);
          store.recordAudit({
            requestId,
            caller: auth.callerId,
            action: "CHANNEL_BINDING_CREATED",
            resource: externalUserId,
            decision: "ALLOW",
            result: "SUCCESS",
            detail: { subject_id: subjectId },
          });
          sendJson(res, 201, { binding, request_id: requestId });
          return;
        }
        if (segments.length === 2 && segments[1] === "bulk" && req.method === "POST") {
          const body = (await readJson(req)) as Record<string, unknown>;
          if (!Array.isArray(body.items) || body.items.length === 0) {
            throw new ServiceError("INVALID_REQUEST", "items 必须是非空数组");
          }
          if (body.items.length > 500) {
            throw new ServiceError("INVALID_REQUEST", "单次最多导入 500 条绑定");
          }
          let created = 0;
          let unchanged = 0;
          for (const [index, raw] of body.items.entries()) {
            const item = (raw ?? {}) as Record<string, unknown>;
            const externalUserId = String(item.external_user_id ?? "").trim();
            const subjectId = String(item.subject_id ?? "").trim();
            if (!externalUserId || !subjectId) {
              throw new ServiceError(
                "INVALID_REQUEST",
                `items[${index}] 缺少 external_user_id 或 subject_id`,
              );
            }
            if (externalUserId.length > 256 || subjectId.length > 256) {
              throw new ServiceError("INVALID_REQUEST", `items[${index}] 字段过长`);
            }
            const result = store.ensureBinding(externalUserId, subjectId);
            if (result.created) created += 1;
            else unchanged += 1;
          }
          store.recordAudit({
            requestId,
            caller: auth.callerId,
            action: "CHANNEL_BINDING_BULK_IMPORT",
            resource: "bindings:bulk",
            decision: "ALLOW",
            result: "SUCCESS",
            detail: { total: body.items.length, created, unchanged },
          });
          sendJson(res, 200, {
            total: body.items.length,
            created,
            unchanged,
            request_id: requestId,
          });
          return;
        }
        if (segments.length === 2 && req.method === "DELETE") {
          const removed = store.deleteBinding(segments[1]!);
          if (!removed) {
            throw new ServiceError("INVALID_REQUEST", "绑定不存在");
          }
          store.recordAudit({
            requestId,
            caller: auth.callerId,
            action: "CHANNEL_BINDING_DELETED",
            resource: segments[1]!,
            decision: "ALLOW",
            result: "SUCCESS",
          });
          sendJson(res, 200, { deleted: true, request_id: requestId });
          return;
        }
        sendJson(res, 405, { code: "INVALID_REQUEST", message: "方法不允许", request_id: requestId });
      } catch (err) {
        const error = toServiceError(err);
        sendJson(res, error.status, { code: error.code, message: error.message, request_id: requestId });
      }
    })();
  }

  function handleSubscriptions(
    req: IncomingMessage,
    res: ServerResponse,
    segments: string[],
    auth: AuthContext,
    requestId: string,
  ): void {
    if (!auth.scopes.includes("admin.manage")) {
      throw new ServiceError("FORBIDDEN_SCOPE", "调用方缺少权限：admin.manage");
    }
    void (async () => {
      try {
        if (segments.length === 1 && req.method === "GET") {
          const items = store.listSubscriptions().map((row) => ({
            id: row.id,
            url: row.url,
            event_types: JSON.parse(row.event_types) as unknown,
            active: row.active === 1,
            created_at: row.created_at,
          }));
          sendJson(res, 200, { items, request_id: requestId });
          return;
        }
        if (segments.length === 1 && req.method === "POST") {
          const body = (await readJson(req)) as Record<string, unknown>;
          const rawUrl = String(body.url ?? "").trim();
          const secret = String(body.secret ?? "").trim() || crypto.randomBytes(24).toString("base64url");
          if (secret.length < 16) {
            throw new ServiceError("INVALID_REQUEST", "secret 至少 16 个字符");
          }
          const parsed = assertSubscriptionUrl(rawUrl, config.allowInsecureSubscriptions);
          // 可达性预检：HEAD/GET 探测，失败仅告警不阻断（默认关闭，WECOM_SUBSCRIPTION_PROBE 开启）
          const probe = config.subscriptionProbe
            ? await probeSubscriptionUrl(parsed.toString())
            : undefined;
          if (probe && !probe.reachable) {
            log.warn("subscription url probe failed", { url: parsed.toString(), error: probe.error });
          }
          const eventTypes = Array.isArray(body.event_types)
            ? body.event_types.map((item) => String(item))
            : ALLOWED_EVENTS;
          const unknown = eventTypes.filter((item) => !ALLOWED_EVENTS.includes(item));
          if (unknown.length > 0) {
            throw new ServiceError("INVALID_REQUEST", `不支持的事件类型：${unknown.join(", ")}`);
          }
          const subscription = store.createSubscription(parsed.toString(), secret, eventTypes);
          // 订阅晚于消息到达：把等待订阅的入站任务放回队列，由 worker 补发
          const requeued = store.requeueUnroutedInboundJobs();
          store.recordAudit({
            requestId,
            caller: auth.callerId,
            action: "SUBSCRIPTION_CREATED",
            resource: subscription.id,
            decision: "ALLOW",
            result: "SUCCESS",
            detail: {
              url: subscription.url,
              event_types: eventTypes,
              requeued,
              ...(probe ? { probe_reachable: probe.reachable, probe_error: probe.error } : {}),
            },
          });
          sendJson(res, 201, {
            subscription: {
              id: subscription.id,
              url: subscription.url,
              event_types: eventTypes,
              active: true,
            },
            secret,
            requeued,
            ...(probe ? { probe: { reachable: probe.reachable, ...(probe.error ? { error: probe.error } : {}) } } : {}),
            request_id: requestId,
          });
          return;
        }
        if (segments.length === 2 && req.method === "DELETE") {
          const removed = store.deleteSubscription(segments[1]!);
          if (!removed) {
            throw new ServiceError("INVALID_REQUEST", "订阅不存在");
          }
          store.recordAudit({
            requestId,
            caller: auth.callerId,
            action: "SUBSCRIPTION_DELETED",
            resource: segments[1]!,
            decision: "ALLOW",
            result: "SUCCESS",
          });
          sendJson(res, 200, { deleted: true, request_id: requestId });
          return;
        }
        sendJson(res, 405, { code: "INVALID_REQUEST", message: "方法不允许", request_id: requestId });
      } catch (err) {
        const error = toServiceError(err);
        sendJson(res, error.status, { code: error.code, message: error.message, request_id: requestId });
      }
    })();
  }

  function handleResourceAcls(
    req: IncomingMessage,
    res: ServerResponse,
    url: URL,
    segments: string[],
    auth: AuthContext,
    requestId: string,
  ): void {
    if (!auth.scopes.includes("admin.manage")) {
      throw new ServiceError("FORBIDDEN_SCOPE", "调用方缺少权限：admin.manage");
    }
    void (async () => {
      try {
        if (segments.length === 1 && req.method === "GET") {
          const caller = url.searchParams.get("caller") ?? undefined;
          sendJson(res, 200, { items: store.listResourceAcls(caller), request_id: requestId });
          return;
        }
        if (segments.length === 1 && req.method === "POST") {
          const body = (await readJson(req)) as Record<string, unknown>;
          const caller = String(body.caller ?? "").trim() || auth.callerId;
          const capability = String(body.capability ?? "").trim();
          const resource = String(body.resource ?? "").trim();
          if (!config.callers.some((item) => item.id === caller)) {
            throw new ServiceError("INVALID_REQUEST", `调用方不存在：${caller}`);
          }
          if (!ACL_CAPABILITIES.includes(capability)) {
            throw new ServiceError(
              "INVALID_REQUEST",
              `capability 必须是：${ACL_CAPABILITIES.join(", ")}`,
            );
          }
          if (!resource) {
            throw new ServiceError("INVALID_REQUEST", "resource 不能为空");
          }
          if (resource.length > 256) {
            throw new ServiceError("INVALID_REQUEST", "resource 过长");
          }
          const acl = store.createResourceAcl(caller, capability, resource);
          store.recordAudit({
            requestId,
            caller: auth.callerId,
            action: "RESOURCE_ACL_CREATED",
            resource: `acl:${acl.id}`,
            decision: "ALLOW",
            result: "SUCCESS",
            detail: { caller, capability, resource_masked: maskIdentifier(resource) },
          });
          sendJson(res, 201, { acl, request_id: requestId });
          return;
        }
        if (segments.length === 2 && req.method === "DELETE") {
          const removed = store.deleteResourceAcl(segments[1]!);
          if (!removed) {
            throw new ServiceError("INVALID_REQUEST", "ACL 不存在");
          }
          store.recordAudit({
            requestId,
            caller: auth.callerId,
            action: "RESOURCE_ACL_DELETED",
            resource: `acl:${segments[1]!}`,
            decision: "ALLOW",
            result: "SUCCESS",
          });
          sendJson(res, 200, { deleted: true, request_id: requestId });
          return;
        }
        sendJson(res, 405, { code: "INVALID_REQUEST", message: "方法不允许", request_id: requestId });
      } catch (err) {
        const error = toServiceError(err);
        sendJson(res, error.status, { code: error.code, message: error.message, request_id: requestId });
      }
    })();
  }

  function handleDeliveries(
    req: IncomingMessage,
    res: ServerResponse,
    url: URL,
    segments: string[],
    auth: AuthContext,
    requestId: string,
  ): void {
    if (!auth.scopes.includes("admin.manage")) {
      throw new ServiceError("FORBIDDEN_SCOPE", "调用方缺少权限：admin.manage");
    }
    void (async () => {
      try {
        if (segments.length === 1 && req.method === "GET") {
          const statusParam = (url.searchParams.get("status") ?? "DEAD").toUpperCase();
          const status = statusParam === "ALL" ? undefined : statusParam;
          const limit = Math.min(Number(url.searchParams.get("limit") ?? 50) || 50, 200);
          const items = store.listDeliveries({ status, limit }).map((row) => ({
            id: row.id,
            subscription_id: row.subscription_id,
            event_id: row.event_id,
            event_type: row.event_type,
            url: row.url,
            status: row.status,
            attempts: row.attempts,
            max_attempts: row.max_attempts,
            next_retry_at: row.next_retry_at,
            last_error: row.last_error,
            created_at: row.created_at,
            updated_at: row.updated_at,
          }));
          sendJson(res, 200, { items, request_id: requestId });
          return;
        }
        if (segments.length === 3 && segments[2] === "replay" && req.method === "POST") {
          const replayed = store.replayDelivery(segments[1]!);
          if (!replayed) {
            throw new ServiceError("INVALID_REQUEST", "只能重放 DEAD 状态的投递");
          }
          store.recordAudit({
            requestId,
            caller: auth.callerId,
            action: "DELIVERY_REPLAY",
            resource: segments[1]!,
            decision: "ALLOW",
            result: "SUCCESS",
          });
          sendJson(res, 200, { replayed: true, id: segments[1]!, status: "PENDING", request_id: requestId });
          return;
        }
        sendJson(res, 405, { code: "INVALID_REQUEST", message: "方法不允许", request_id: requestId });
      } catch (err) {
        const error = toServiceError(err);
        sendJson(res, error.status, { code: error.code, message: error.message, request_id: requestId });
      }
    })();
  }

  function handleOutboundJobs(
    req: IncomingMessage,
    res: ServerResponse,
    url: URL,
    segments: string[],
    auth: AuthContext,
    requestId: string,
  ): void {
    if (!auth.scopes.includes("admin.manage")) {
      throw new ServiceError("FORBIDDEN_SCOPE", "调用方缺少权限：admin.manage");
    }
    void (async () => {
      try {
        if (segments.length === 1 && req.method === "GET") {
          const statusParam = (url.searchParams.get("status") ?? "DEAD").toUpperCase();
          const status = statusParam === "ALL" ? undefined : statusParam;
          const limit = Math.min(Number(url.searchParams.get("limit") ?? 50) || 50, 200);
          const from = url.searchParams.get("from") ?? undefined;
          const to = url.searchParams.get("to") ?? undefined;
          for (const [name, value] of [
            ["from", from],
            ["to", to],
          ] as const) {
            if (value && Number.isNaN(Date.parse(value))) {
              throw new ServiceError("INVALID_REQUEST", `${name} 必须是 ISO 时间`);
            }
          }
          const items = store
            .listOutboundJobs({
              status,
              limit,
              toUser: url.searchParams.get("to_user") ?? undefined,
              conversationKey: url.searchParams.get("conversation_key") ?? undefined,
              requestId: url.searchParams.get("request_id") ?? undefined,
              from,
              to,
            })
            .map((row) => ({
              id: row.id,
              request_id: row.request_id,
              caller: row.caller,
              conversation_key: row.conversation_key,
              to_user: row.to_user,
              chat_id: row.chat_id,
              status: row.status,
              attempts: row.attempts,
              max_attempts: row.max_attempts,
              next_retry_at: row.next_retry_at,
              last_error: row.last_error,
              created_at: row.created_at,
              updated_at: row.updated_at,
            }));
          sendJson(res, 200, { items, request_id: requestId });
          return;
        }
        if (segments.length === 3 && segments[2] === "replay" && req.method === "POST") {
          const replayed = store.replayOutboundJob(segments[1]!);
          if (!replayed) {
            throw new ServiceError("INVALID_REQUEST", "只能重放 DEAD 状态的出站任务");
          }
          store.recordAudit({
            requestId,
            caller: auth.callerId,
            action: "OUTBOUND_REPLAY",
            resource: segments[1]!,
            decision: "ALLOW",
            result: "SUCCESS",
          });
          sendJson(res, 200, { replayed: true, id: segments[1]!, status: "PENDING", request_id: requestId });
          return;
        }
        sendJson(res, 405, { code: "INVALID_REQUEST", message: "方法不允许", request_id: requestId });
      } catch (err) {
        const error = toServiceError(err);
        sendJson(res, error.status, { code: error.code, message: error.message, request_id: requestId });
      }
    })();
  }

  return server;
}

/** REST 限流桶：按路径归类到能力维度，未知路径归入 default */
function rateBucketFor(pathname: string): string {
  if (pathname === "/metrics") return "admin.manage";
  const segments = pathname.replace(/^\/v1\//, "").split("/");
  switch (segments[0]) {
    case "messages":
      return segments[1] === "push" ? "message.push" : "message.send";
    case "adapters":
      return "message.send";
    case "smartsheet":
      if (segments[1] === "query" || segments[1] === "describe") return "smartsheet.read";
      if (segments[1] === "upsert" || segments[1] === "batch-upsert") return "smartsheet.write";
      // op 的读写由 body 决定，路径层拿不到；按更严格的写桶限流
      if (segments[1] === "op") return "smartsheet.write";
      return "default";
    case "docs":
      return "doc.read";
    case "conversations":
      return "directory.read";
    case "capabilities":
      return "default";
    case "media":
      return segments[1] === "upload" ? "media.write" : "media.read";
    case "kf":
    case "bot":
      return segments[0] === "bot" ? "message.send" : "kf.manage";
    case "audit":
      return "audit.read";
    case "actions":
    case "bindings":
    case "subscriptions":
    case "status":
    case "resource-acls":
    case "deliveries":
    case "outbound-jobs":
      return "admin.manage";
    default:
      return "default";
  }
}

function isPrivateHost(hostname: string): boolean {
  const host = hostname.toLowerCase().replace(/^\[|\]$/g, "");
  if (!host) return true;
  if (host === "localhost" || host.endsWith(".local")) return true;
  const mapped = /^::ffff:(\d+\.\d+\.\d+\.\d+)$/.exec(host);
  if (mapped) return isPrivateHost(mapped[1]!);
  const version = isIP(host);
  if (version === 4) {
    const parts = host.split(".").map((item) => Number(item));
    const a = parts[0] ?? -1;
    const b = parts[1] ?? -1;
    if (a === 0 || a === 10 || a === 127 || a >= 224) return true;
    if (a === 169 && b === 254) return true;
    if (a === 172 && b >= 16 && b <= 31) return true;
    if (a === 192 && b === 168) return true;
    if (a === 100 && b >= 64 && b <= 127) return true;
    if (a === 192 && b === 0 && parts[2] === 0) return true;
    if (a === 198 && (b === 18 || b === 19)) return true;
    return false;
  }
  if (version === 6) {
    return (
      host === "::" ||
      host === "::1" ||
      host.startsWith("fc") ||
      host.startsWith("fd") ||
      host.startsWith("fe80")
    );
  }
  return false;
}

function assertSubscriptionUrl(raw: string, allowInsecure: boolean): URL {
  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    throw new ServiceError("INVALID_REQUEST", "订阅地址不是合法 URL");
  }
  if (parsed.protocol !== "https:" && !allowInsecure) {
    throw new ServiceError("INVALID_REQUEST", "订阅地址必须是 HTTPS（本地调试可开启 WECOM_ALLOW_INSECURE_SUBSCRIPTIONS）");
  }
  if (isPrivateHost(parsed.hostname) && !allowInsecure) {
    throw new ServiceError("INVALID_REQUEST", "订阅地址不能指向本机、内网或云元数据地址");
  }
  return parsed;
}

function headerValue(value: string | string[] | undefined): string | undefined {
  if (Array.isArray(value)) return value[0];
  return value;
}

function sendJson(
  res: ServerResponse,
  status: number,
  payload: unknown,
  extraHeaders: Record<string, string> = {},
): void {
  const body = JSON.stringify(payload);
  res.statusCode = status;
  res.setHeader("Content-Type", "application/json; charset=utf-8");
  res.setHeader("Content-Length", Buffer.byteLength(body));
  for (const [key, value] of Object.entries(extraHeaders)) {
    res.setHeader(key, value);
  }
  res.end(body);
}

function sendText(res: ServerResponse, status: number, body: string): void {
  res.statusCode = status;
  res.setHeader("Content-Type", "text/plain; charset=utf-8");
  res.setHeader("Content-Length", Buffer.byteLength(body));
  res.end(body);
}

function sendBinary(
  res: ServerResponse,
  status: number,
  contentType: string,
  body: Buffer,
  filename?: string,
): void {
  res.statusCode = status;
  res.setHeader("Content-Type", contentType);
  res.setHeader("Content-Length", body.length);
  if (filename) {
    res.setHeader("Content-Disposition", `inline; filename*=UTF-8''${encodeURIComponent(filename)}`);
  }
  res.end(body);
}

async function readRaw(req: IncomingMessage, maxBytes = MAX_BODY_BYTES): Promise<string> {
  const chunks: Buffer[] = [];
  let total = 0;
  return await new Promise<string>((resolve, reject) => {
    req.on("data", (chunk: Buffer) => {
      total += chunk.length;
      if (total > maxBytes) {
        reject(new ServiceError("INVALID_REQUEST", "请求体过大"));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    req.on("error", (err) => reject(err));
  });
}

async function readJson(req: IncomingMessage, maxBytes = MAX_BODY_BYTES): Promise<unknown> {
  const raw = await readRaw(req, maxBytes);
  if (!raw.trim()) return {};
  try {
    return JSON.parse(raw) as unknown;
  } catch {
    throw new ServiceError("INVALID_REQUEST", "请求体不是合法 JSON");
  }
}
