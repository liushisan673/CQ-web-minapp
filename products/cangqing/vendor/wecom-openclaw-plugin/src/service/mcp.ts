import readline from "node:readline";
import type { AuthContext } from "./auth.js";
import { ServiceError } from "./errors.js";
import { log } from "./logger.js";
import type { RateLimitDecision } from "./rate-limit.js";
import type { AuditInput } from "./store.js";
import type { ToolDefinition } from "./tools.js";

type JsonRpcRequest = {
  jsonrpc?: string;
  id?: string | number | null;
  method?: string;
  params?: unknown;
};

const PROTOCOL_VERSION = "2024-11-05";
const SERVER_INFO = { name: "wecom-capability-service", version: "0.1.0" };

function rpcResult(id: string | number | null, result: unknown): Record<string, unknown> {
  return { jsonrpc: "2.0", id, result };
}

function rpcError(id: string | number | null, code: number, message: string): Record<string, unknown> {
  return { jsonrpc: "2.0", id, error: { code, message } };
}

export type McpServerOptions = {
  /** 越权调用等治理事件需要落审计，由门面层注入 */
  onAudit?: (input: AuditInput) => void;
  /** 工具级限流；未注入时不限流（stdio 本地模式） */
  checkToolRateLimit?: (toolName: string) => RateLimitDecision;
};

export class McpServer {
  constructor(
    private readonly toolsSource: ToolDefinition[] | (() => ToolDefinition[]),
    private readonly auth: AuthContext,
    private readonly options: McpServerOptions = {},
  ) {}

  /** 配置热更新后工具集会被替换，允许注入 getter 而不是一次性快照 */
  private get tools(): ToolDefinition[] {
    return typeof this.toolsSource === "function" ? this.toolsSource() : this.toolsSource;
  }

  /** 返回 null 表示通知消息，无需响应 */
  async handle(raw: unknown): Promise<Record<string, unknown> | null> {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
      return rpcError(null, -32600, "Invalid Request");
    }
    const request = raw as JsonRpcRequest;
    const id = request.id ?? null;
    const method = request.method ?? "";
    const isNotification = request.id === undefined;

    try {
      switch (method) {
        case "initialize": {
          const params = (request.params ?? {}) as { protocolVersion?: unknown };
          return rpcResult(id, {
            protocolVersion:
              typeof params.protocolVersion === "string" ? params.protocolVersion : PROTOCOL_VERSION,
            capabilities: { tools: { listChanged: false } },
            serverInfo: SERVER_INFO,
          });
        }
        case "notifications/initialized":
        case "initialized":
          return null;
        case "ping":
          return rpcResult(id, {});
        case "tools/list":
          return rpcResult(id, { tools: this.visibleTools().map(toMcpTool) });
        case "tools/call": {
          const params = (request.params ?? {}) as { name?: unknown; arguments?: unknown };
          const name = String(params.name ?? "");
          const tool = this.tools.find((item) => item.name === name);
          if (!tool) {
            return rpcError(id, -32602, `Unknown tool: ${name}`);
          }
          if (tool.scope && !this.auth.scopes.includes(tool.scope)) {
            // 工具存在但调用方无权：明确拒绝并留痕，不能静默当作未知工具
            this.options.onAudit?.({
              requestId: this.auth.requestId,
              caller: this.auth.callerId,
              action: "MCP_TOOL_DENIED",
              resource: tool.name,
              decision: "DENY",
              result: "REJECTED",
              errorCode: "FORBIDDEN_SCOPE",
              detail: { scope: tool.scope },
            });
            return rpcResult(id, {
              content: [
                {
                  type: "text",
                  text: JSON.stringify({
                    code: "FORBIDDEN_SCOPE",
                    message: `调用方缺少权限：${tool.scope}`,
                  }),
                },
              ],
              isError: true,
            });
          }
          const args =
            params.arguments && typeof params.arguments === "object" && !Array.isArray(params.arguments)
              ? (params.arguments as Record<string, unknown>)
              : {};

          const rate = this.options.checkToolRateLimit?.(tool.name);
          if (rate && !rate.allowed) {
            this.options.onAudit?.({
              requestId: this.auth.requestId,
              caller: this.auth.callerId,
              action: "MCP_RATE_LIMITED",
              resource: tool.name,
              decision: "DENY",
              result: "REJECTED",
              errorCode: "RATE_LIMITED",
              detail: { limit: rate.limit, retry_after_seconds: rate.retryAfterSeconds },
            });
            return rpcResult(id, {
              content: [
                {
                  type: "text",
                  text: JSON.stringify({
                    code: "RATE_LIMITED",
                    message: "MCP 工具调用过于频繁，请稍后重试",
                    details: {
                      retry_after_seconds: rate.retryAfterSeconds,
                      limit: rate.limit,
                    },
                  }),
                },
              ],
              isError: true,
            });
          }

          try {
            const result = await tool.handler(args, { auth: this.auth });
            return rpcResult(id, {
              content: [{ type: "text", text: JSON.stringify(result, null, 2) }],
            });
          } catch (err) {
            const error =
              err instanceof ServiceError
                ? err
                : new ServiceError("INTERNAL_ERROR", err instanceof Error ? err.message : String(err));
            return rpcResult(id, {
              content: [
                {
                  type: "text",
                  text: JSON.stringify({
                    code: error.code,
                    message: error.message,
                    // 高风险操作需要 actionable 信息（action_id / expires_at）才能完成确认
                    ...(error.details !== undefined ? { details: error.details } : {}),
                  }),
                },
              ],
              isError: true,
            });
          }
        }
        default:
          if (isNotification) return null;
          return rpcError(id, -32601, `Method not found: ${method}`);
      }
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      return rpcError(id, -32603, message);
    }
  }

  private visibleTools(): ToolDefinition[] {
    return this.tools.filter((tool) => !tool.scope || this.auth.scopes.includes(tool.scope));
  }
}

function toMcpTool(tool: ToolDefinition): Record<string, unknown> {
  return {
    name: tool.name,
    description: tool.description,
    inputSchema: tool.inputSchema,
  };
}

/** stdio 传输：按行读取 JSON-RPC 消息 */
export function runStdioMcp(server: McpServer): void {
  const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  let queue: Promise<void> = Promise.resolve();

  rl.on("line", (line) => {
    const trimmed = line.trim();
    if (!trimmed) return;
    queue = queue.then(async () => {
      let parsed: unknown;
      try {
        parsed = JSON.parse(trimmed);
      } catch {
        process.stdout.write(`${JSON.stringify(rpcError(null, -32700, "Parse error"))}\n`);
        return;
      }
      const response = await server.handle(parsed);
      if (response) {
        process.stdout.write(`${JSON.stringify(response)}\n`);
      }
    });
  });

  rl.on("close", () => {
    void queue.then(() => process.exit(0));
  });

  log.info("mcp stdio server ready");
}
