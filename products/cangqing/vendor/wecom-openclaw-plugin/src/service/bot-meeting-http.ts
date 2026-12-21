import { ServiceError } from "./errors.js";

/**
 * 智能机器人「会议」MCP 客户端（robot-meeting）。
 *
 * 与 robot-doc / robot-mail / robot-schedule 相同的无状态 Streamable HTTP MCP 协议：
 * - POST <baseUrl>?apikey=<KEY>，JSON-RPC 2.0
 * - 响应可能是纯 JSON，也可能是 SSE（`data: {...}`）
 * - 业务数据在 result.content[0].text，通常是 JSON 字符串
 *
 * 官方工具：meeting_create/get/list/search/update/cancel/original_get、
 * meeting_rooms_search、meeting_rooms_buildings_list、calendar_schedules_free_list。
 * 本文件只做协议层，参数由上层工具按官方字段透传。
 *
 * 注意：机器人必须先授权「会议」能力；未授权时网关可能直接返回 404，
 * 因此 404 统一映射为 BOT_MEETING_UNAVAILABLE 并提示检查配置与授权。
 */

const DEFAULT_BASE_URL = "https://qyapi.weixin.qq.com/mcp/v2/bot/meeting";
const DEFAULT_TIMEOUT_MS = 30_000;
const MAX_ERROR_TEXT = 256;

export type BotMeetingClient = {
  invoke(tool: string, args: Record<string, unknown>): Promise<Record<string, unknown>>;
};

export type HttpBotMeetingOptions = {
  apiKey: string;
  baseUrl?: string;
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
};

type JsonRpcEnvelope = {
  jsonrpc?: string;
  id?: number;
  result?: {
    content?: { type?: string; text?: string }[];
    isError?: boolean;
  };
  error?: { code?: number | string; message?: string };
};

export function createHttpBotMeetingClient(options: HttpBotMeetingOptions): BotMeetingClient {
  const apiKey = options.apiKey?.trim();
  if (!apiKey) {
    throw new Error("机器人会议客户端需要 apikey，请配置 WECOM_BOT_MEETING_APIKEY");
  }
  return new HttpBotMeetingClient({ ...options, apiKey });
}

class HttpBotMeetingClient implements BotMeetingClient {
  private readonly apiKey: string;
  private readonly baseUrl: string;
  private readonly fetchImpl: typeof fetch;
  private readonly timeoutMs: number;
  private rpcId = 0;

  constructor(options: HttpBotMeetingOptions & { apiKey: string }) {
    this.apiKey = options.apiKey;
    this.baseUrl = (options.baseUrl ?? DEFAULT_BASE_URL).replace(/\/+$/, "");
    this.fetchImpl = options.fetchImpl ?? fetch;
    this.timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  }

  async invoke(tool: string, args: Record<string, unknown>): Promise<Record<string, unknown>> {
    this.rpcId += 1;
    const url = `${this.baseUrl}?apikey=${encodeURIComponent(this.apiKey)}`;
    let response: Response;
    try {
      response = await this.fetchImpl(url, {
        method: "POST",
        headers: {
          "content-type": "application/json",
          accept: "application/json, text/event-stream",
        },
        body: JSON.stringify({
          jsonrpc: "2.0",
          id: this.rpcId,
          method: "tools/call",
          params: { name: tool, arguments: args },
        }),
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      throw new ServiceError("WECOM_API_ERROR", `请求 robot-meeting 失败：${message}`);
    }

    if (response.status === 401 || response.status === 403) {
      throw new ServiceError(
        "FORBIDDEN_RESOURCE",
        "robot-meeting apikey 无效或机器人未授权「会议」能力",
        { next_action: "在机器人管理后台进入机器人编辑页 →「可使用权限」→ 授权「会议」" },
      );
    }
    if (response.status === 404) {
      throw new ServiceError(
        "BOT_MEETING_UNAVAILABLE",
        "robot-meeting 端点返回 404：apikey 未开通会议能力，或服务地址不正确",
        {
          next_action:
            "在机器人管理后台授权「会议」能力；如官方端点不同，用 WECOM_BOT_MEETING_BASE_URL 指定",
        },
      );
    }
    if (!response.ok) {
      throw new ServiceError("WECOM_API_ERROR", `robot-meeting 返回 HTTP ${response.status}`);
    }

    const envelope = parseEnvelope(await response.text());
    if (envelope.error) {
      throw mapMeetingUpstreamError(envelope.error.code, envelope.error.message);
    }
    if (!envelope.result) {
      throw new ServiceError("WECOM_API_ERROR", "robot-meeting 响应缺少 result");
    }
    return parseToolPayload(envelope.result, tool);
  }
}

/** 兼容纯 JSON 与 SSE（data: 行拼接）两种响应帧 */
function parseEnvelope(raw: string): JsonRpcEnvelope {
  const text = raw.trim();
  if (text.startsWith("event:") || text.startsWith("data:") || text.includes("\ndata:")) {
    const chunks = text
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter((line) => line.startsWith("data:"))
      .map((line) => line.slice("data:".length).trim());
    if (chunks.length > 0) return JSON.parse(chunks.join("")) as JsonRpcEnvelope;
  }
  return JSON.parse(text) as JsonRpcEnvelope;
}

function parseToolPayload(
  result: NonNullable<JsonRpcEnvelope["result"]>,
  tool: string,
): Record<string, unknown> {
  const text = result.content?.[0]?.text ?? "";
  if (result.isError === true) {
    throw mapUpstreamText(text, tool);
  }
  const trimmed = text.trim();
  if (!trimmed) return {};
  if (trimmed.startsWith("{")) {
    try {
      const parsed = JSON.parse(trimmed) as Record<string, unknown>;
      if (parsed && typeof parsed === "object") {
        const errcode = typeof parsed.errcode === "number" ? parsed.errcode : 0;
        if (errcode !== 0) {
          throw mapMeetingUpstreamError(
            errcode,
            typeof parsed.errmsg === "string" ? parsed.errmsg : undefined,
          );
        }
        return parsed;
      }
    } catch (err) {
      if (err instanceof ServiceError) throw err;
    }
  }
  return { content: text };
}

function mapUpstreamText(text: string, tool: string): never {
  try {
    const parsed = JSON.parse(text) as { errcode?: unknown; errmsg?: unknown; message?: unknown };
    if (parsed && typeof parsed === "object") {
      if (parsed.errcode !== undefined) {
        throw mapMeetingUpstreamError(parsed.errcode, String(parsed.errmsg ?? ""));
      }
      if (typeof parsed.message === "string") {
        throw new ServiceError("WECOM_API_ERROR", parsed.message.slice(0, MAX_ERROR_TEXT));
      }
    }
  } catch (err) {
    if (err instanceof ServiceError) throw err;
  }
  throw new ServiceError(
    "WECOM_API_ERROR",
    text.trim().slice(0, MAX_ERROR_TEXT) || `${tool} 调用失败`,
  );
}

export function mapMeetingUpstreamError(code: unknown, message?: string): ServiceError {
  const errcode = typeof code === "number" ? code : Number(code);
  const detail = message?.trim() || `robot-meeting 错误 ${String(code)}`;
  const safe = detail.slice(0, MAX_ERROR_TEXT);
  if (errcode === 640008 || errcode === 851003 || errcode === 851008 || errcode === 48002) {
    return new ServiceError("FORBIDDEN_RESOURCE", `无会议权限：${safe}`, {
      next_action: "在机器人管理后台为机器人授权「会议」能力",
    });
  }
  if (errcode === 850002) {
    return new ServiceError("FORBIDDEN_RESOURCE", `机器人未授权会议能力：${safe}`, {
      next_action:
        "该能力需要独立 apikey：请从官方 MCP 配置复制「会议」能力的 key 填入 WECOM_BOT_MEETING_APIKEY，不要复用文档 key；key 正确仍报错时，再由机器人创建者完成「数据访问授权」（可使用权限）",
    });
  }
  if (errcode === 301085 || errcode === 2022001) {
    return new ServiceError("INVALID_REQUEST", `会议参数或类型不正确：${safe}`);
  }
  return new ServiceError("WECOM_API_ERROR", safe);
}
