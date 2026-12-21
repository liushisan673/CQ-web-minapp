/**
 * 结构化日志：单行 JSON，自动脱敏。
 * 审计走数据库，不依赖日志；日志只用于排障。
 */

const SENSITIVE_KEY_PATTERN = /(secret|token|aeskey|password|authorization)/i;

function redact(value: unknown, depth = 0): unknown {
  if (depth > 4) return "[depth-limit]";
  if (Array.isArray(value)) return value.slice(0, 50).map((item) => redact(item, depth + 1));
  if (value && typeof value === "object") {
    const result: Record<string, unknown> = {};
    for (const [key, item] of Object.entries(value as Record<string, unknown>)) {
      result[key] = SENSITIVE_KEY_PATTERN.test(key) ? "[redacted]" : redact(item, depth + 1);
    }
    return result;
  }
  return value;
}

function write(level: "info" | "warn" | "error", message: string, fields?: Record<string, unknown>): void {
  const line = JSON.stringify({
    ts: new Date().toISOString(),
    level,
    msg: message,
    ...(fields ? (redact(fields) as Record<string, unknown>) : {}),
  });
  // 统一写 stderr：stdio MCP 模式下 stdout 只能输出 JSON-RPC 报文
  console.error(line);
}

export const log = {
  info: (message: string, fields?: Record<string, unknown>) => write("info", message, fields),
  warn: (message: string, fields?: Record<string, unknown>) => write("warn", message, fields),
  error: (message: string, fields?: Record<string, unknown>) => write("error", message, fields),
};
