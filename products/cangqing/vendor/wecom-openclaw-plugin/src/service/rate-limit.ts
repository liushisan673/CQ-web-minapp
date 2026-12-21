/**
 * REST 调用方限流。
 *
 * 方案要求「按调用方 + 能力维度」限流，这里用固定分钟窗口实现：
 * - 桶键 = callerId + capability，互不影响
 * - 窗口内超过阈值返回 RATE_LIMITED（429），并带 Retry-After
 * - 阈值可由 WECOM_REST_RATE_LIMITS / ServiceConfig.restRateLimits 覆盖，0 表示不限制
 */

export const DEFAULT_REST_RATE_LIMITS: Record<string, number> = {
  "message.send": 60,
  "message.push": 20,
  "smartsheet.write": 60,
  "smartsheet.read": 120,
  "doc.read": 120,
  "doc.write": 60,
  "media.read": 120,
  "media.write": 20,
  "audit.read": 120,
  "action.read": 120,
  "admin.manage": 120,
  default: 120,
};

/** MCP 工具级默认阈值，桶键为工具名；可通过 WECOM_MCP_RATE_LIMITS 覆盖 */
export const DEFAULT_MCP_RATE_LIMITS: Record<string, number> = {
  "app-message": 20,
  "chat-kf-session": 60,
  "app-doc": 60,
  "app-sheet": 60,
  "app-smartpage": 60,
  "app-smartsheet": 60,
  "app-permission": 30,
  "app-meeting": 60,
  "bot-meeting": 60,
  "bot-doc": 60,
  "bot-sheet": 60,
  "bot-smartpage": 60,
  "bot-smartsheet": 60,
  "bot-permission": 30,
  default: 120,
};

export type RateLimitDecision = {
  allowed: boolean;
  retryAfterSeconds: number;
  limit: number;
};

type Bucket = { windowStart: number; count: number };

export class RestRateLimiter {
  private readonly buckets = new Map<string, Bucket>();

  constructor(private readonly overrides: Record<string, number> = {}) {}

  private limitFor(capability: string): number {
    const override = this.overrides[capability];
    if (typeof override === "number") return override;
    const configured = DEFAULT_REST_RATE_LIMITS[capability];
    if (typeof configured === "number") return configured;
    return DEFAULT_REST_RATE_LIMITS.default!;
  }

  check(callerId: string, capability: string, nowMs = Date.now()): RateLimitDecision {
    const limit = this.limitFor(capability);
    if (limit <= 0) {
      return { allowed: true, retryAfterSeconds: 0, limit };
    }
    const windowStart = Math.floor(nowMs / 60_000) * 60_000;
    const key = `${callerId}:${capability}`;
    const bucket = this.buckets.get(key);
    if (!bucket || bucket.windowStart !== windowStart) {
      this.buckets.set(key, { windowStart, count: 1 });
      return { allowed: true, retryAfterSeconds: 0, limit };
    }
    if (bucket.count >= limit) {
      const retryAfterSeconds = Math.max(1, Math.ceil((windowStart + 60_000 - nowMs) / 1000));
      return { allowed: false, retryAfterSeconds, limit };
    }
    bucket.count += 1;
    return { allowed: true, retryAfterSeconds: 0, limit };
  }
}
