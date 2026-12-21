import { describe, expect, test } from "vitest";
import { McpSessionStore } from "./mcp-session.js";

describe("MCP 会话存储", () => {
  test("创建、绑定调用方并惰性过期", () => {
    const store = new McpSessionStore(1000, 10);
    const session = store.create("caller-a", 1000);

    expect(store.get(session.id, "caller-a", 1000)).toBeDefined();
    expect(store.get(session.id, "caller-b", 1000)).toBeUndefined();
    expect(store.get(session.id, "caller-a", 2001)).toBeUndefined();
    expect(store.size()).toBe(0);
  });

  test("访问会刷新 lastSeenAt", () => {
    const store = new McpSessionStore(1000, 10);
    const session = store.create("caller-a", 1000);

    expect(store.get(session.id, "caller-a", 1500)).toBeDefined();
    expect(store.get(session.id, "caller-a", 2400)).toBeDefined();
    expect(store.get(session.id, "caller-a", 3401)).toBeUndefined();
  });

  test("删除需要匹配调用方", () => {
    const store = new McpSessionStore(1000, 10);
    const session = store.create("caller-a", 1000);

    expect(store.delete(session.id, "caller-b")).toBe(false);
    expect(store.get(session.id, "caller-a", 1000)).toBeDefined();
    expect(store.delete(session.id, "caller-a")).toBe(true);
    expect(store.get(session.id, "caller-a", 1000)).toBeUndefined();
  });

  test("超过上限时淘汰最旧会话", () => {
    const store = new McpSessionStore(60_000, 2);
    const first = store.create("caller-a", 1000);
    const second = store.create("caller-a", 2000);
    const third = store.create("caller-a", 3000);

    expect(store.size()).toBe(2);
    expect(store.get(first.id, "caller-a", 3000)).toBeUndefined();
    expect(store.get(second.id, "caller-a", 3000)).toBeDefined();
    expect(store.get(third.id, "caller-a", 3000)).toBeDefined();
  });
});
