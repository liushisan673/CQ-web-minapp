import { describe, expect, it } from "vitest";
import type { ToolDefinition } from "./tools.js";
import { buildStdioAuth, selectTools } from "./tools-stdio.js";

function tool(name: string): ToolDefinition {
  return {
    name,
    description: name,
    inputSchema: { type: "object", properties: {} },
    handler: async () => ({}),
  };
}

describe("tools-stdio", () => {
  it("expands wildcard scopes so plugin-side permission checks pass", () => {
    const auth = buildStdioAuth("cangqing", "req-1");
    expect(auth.scopes).toContain("schedule.read");
    expect(auth.scopes).toContain("schedule.write");
    expect(auth.scopes).toContain("approval.write");
    expect(auth.scopes).not.toContain("*");
  });

  it("filters allow/deny patterns", () => {
    const tools = [tool("app-oa"), tool("app-schedule"), tool("wecom-setup"), tool("bot-message")];
    const selected = selectTools(
      tools,
      ["app-*", "wecom-capability"],
      ["wecom-setup", "wecom-action", "bot-*", "chat-kf-*"],
    );
    expect(selected.map((item) => item.name)).toEqual(["app-oa", "app-schedule"]);
  });
});
