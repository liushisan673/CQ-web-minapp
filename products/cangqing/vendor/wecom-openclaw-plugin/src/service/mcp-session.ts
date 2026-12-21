import crypto from "node:crypto";

/**
 * MCP Streamable HTTP 会话存储（进程内）。
 *
 * - 会话绑定调用方，避免拿别人的 session id 复用权限
 * - 惰性过期：每次 get 检查 TTL
 * - 单进程有效；多副本部署需改为共享存储或粘性会话
 */

export type McpSession = {
  id: string;
  callerId: string;
  createdAt: number;
  lastSeenAt: number;
};

export const DEFAULT_MCP_SESSION_TTL_MS = 30 * 60 * 1000;
const DEFAULT_MAX_SESSIONS = 1000;

export class McpSessionStore {
  private readonly sessions = new Map<string, McpSession>();

  constructor(
    private readonly ttlMs = DEFAULT_MCP_SESSION_TTL_MS,
    private readonly maxSessions = DEFAULT_MAX_SESSIONS,
  ) {}

  create(callerId: string, now = Date.now()): McpSession {
    this.sweep(now);
    while (this.sessions.size >= this.maxSessions) {
      const oldest = this.oldest();
      if (!oldest) break;
      this.sessions.delete(oldest.id);
    }
    const session: McpSession = {
      id: `mcp_${crypto.randomBytes(16).toString("hex")}`,
      callerId,
      createdAt: now,
      lastSeenAt: now,
    };
    this.sessions.set(session.id, session);
    return session;
  }

  /** callerId 不匹配或已过期都返回 undefined，避免泄露会话是否存在 */
  get(id: string, callerId: string, now = Date.now()): McpSession | undefined {
    const session = this.sessions.get(id);
    if (!session) return undefined;
    if (session.callerId !== callerId) return undefined;
    if (now - session.lastSeenAt > this.ttlMs) {
      this.sessions.delete(id);
      return undefined;
    }
    session.lastSeenAt = now;
    return session;
  }

  delete(id: string, callerId: string): boolean {
    const session = this.sessions.get(id);
    if (!session || session.callerId !== callerId) return false;
    return this.sessions.delete(id);
  }

  sweep(now = Date.now()): number {
    let removed = 0;
    for (const [id, session] of this.sessions) {
      if (now - session.lastSeenAt > this.ttlMs) {
        this.sessions.delete(id);
        removed += 1;
      }
    }
    return removed;
  }

  size(): number {
    return this.sessions.size;
  }

  private oldest(): McpSession | undefined {
    let oldest: McpSession | undefined;
    for (const session of this.sessions.values()) {
      if (!oldest || session.lastSeenAt < oldest.lastSeenAt) oldest = session;
    }
    return oldest;
  }
}
