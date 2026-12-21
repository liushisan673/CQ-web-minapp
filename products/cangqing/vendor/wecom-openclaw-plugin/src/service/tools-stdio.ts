import crypto from "node:crypto";
import { pathToFileURL } from "node:url";
import type { AuthContext } from "./auth.js";
import { loadConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { log } from "./logger.js";
import { McpServer, runStdioMcp } from "./mcp.js";
import { createRuntime } from "./runtime.js";
import { expandScopes } from "./scopes.js";
import { createSecretCipher } from "./secret-cipher.js";
import { Store } from "./store.js";
import type { ToolDefinition } from "./tools.js";

/**
 * 苍擎挂载用的极简入口：只提供企微操作类 MCP 工具（stdio），不启动
 * HTTP/REST、配置向导、控制台、回调入站、后台投递与机器人长连接。
 *
 * - 企业凭据、SQLite 路径等全部由父进程（苍擎）通过环境变量传入；
 * - 调用方鉴权由父进程子进程边界保证，固定授予全量 scope；
 * - 可通过 WECOM_MCP_TOOLS / WECOM_MCP_DENY_TOOLS 控制暴露的工具集合。
 */

const DEFAULT_ALLOW = ["app-*", "wecom-resource", "wecom-capability"];
const DEFAULT_DENY = ["wecom-setup", "wecom-action", "bot-*", "chat-kf-*"];

function parsePatterns(raw: string | undefined, fallback: string[]): string[] {
  const text = (raw ?? "").trim();
  if (!text) return fallback;
  return text
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

function matchesPattern(name: string, pattern: string): boolean {
  if (pattern === "*") return true;
  if (pattern.endsWith("*")) return name.startsWith(pattern.slice(0, -1));
  return name === pattern;
}

export function selectTools(
  tools: ToolDefinition[],
  allow: string[],
  deny: string[],
): ToolDefinition[] {
  return tools.filter(
    (tool) =>
      allow.some((pattern) => matchesPattern(tool.name, pattern)) &&
      !deny.some((pattern) => matchesPattern(tool.name, pattern)),
  );
}

export function buildStdioAuth(callerId: string, requestId: string): AuthContext {
  // 必须展开通配符：下游 requireScopeWithAudit 按具体 scope 精确判断，
  // 直接传 ["*"] 会被拒绝。插件侧默认开放全部能力，实际能否执行由
  // 企业微信管理后台为该自建应用开通的接口权限决定。
  return { callerId, scopes: expandScopes(["*"]), requestId };
}

async function main(): Promise<void> {
  const config = loadConfig();
  const cipher = createSecretCipher(config.secretEncryptionKey);
  const store = new Store(openDatabase(config.dbPath), cipher);

  // 只在内存中装配工具依赖；不调用 runtime.start()，因此不会监听端口、
  // 启动 worker、建立机器人 WS 或注册回调。
  const runtime = createRuntime(config, store);
  const allow = parsePatterns(process.env.WECOM_MCP_TOOLS, DEFAULT_ALLOW);
  const deny = parsePatterns(process.env.WECOM_MCP_DENY_TOOLS, DEFAULT_DENY);
  const tools = selectTools(runtime.tools, allow, deny);

  const callerId = (process.env.WECOM_MCP_CALLER || "cangqing").trim() || "cangqing";
  const requestId = `mcp_stdio_${crypto.randomUUID().replace(/-/g, "").slice(0, 12)}`;
  log.info("wecom mcp tools stdio ready", {
    caller: callerId,
    tools: tools.map((tool) => tool.name),
  });
  runStdioMcp(
    new McpServer(
      tools,
      buildStdioAuth(callerId, requestId),
      { onAudit: (input) => store.recordAudit(input) },
    ),
  );
}

const isDirectRun =
  typeof process.argv[1] === "string" &&
  import.meta.url === pathToFileURL(process.argv[1]).href;

if (isDirectRun) {
  main().catch((err: unknown) => {
    log.error("wecom mcp tools stdio failed", {
      error: err instanceof Error ? err.message : String(err),
    });
    process.exit(1);
  });
}
