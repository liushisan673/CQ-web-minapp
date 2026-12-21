import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, test } from "vitest";

const dir = dirname(fileURLToPath(import.meta.url));
const spec = readFileSync(join(dir, "../../openapi.yaml"), "utf8");

/** rest.ts 实际对外暴露的路径；新增路由时这里与 openapi.yaml 必须同步更新 */
const EXPECTED_PATHS = [
  "/healthz",
  "/console",
  "/setup",
  "/v1/setup/exchange",
  "/v1/setup/status",
  "/v1/setup/save",
  "/v1/setup/test",
  "/v1/setup/reset",
  "/v1/setup/revoke-owner",
  "/wecom/callback",
  "/wecom/kf/callback",
  "/v1/messages",
  "/v1/messages/push",
  "/v1/messages/card",
  "/v1/reply",
  "/v1/adapters/{adapter}/reply",
  "/v1/directory/users",
  "/v1/directory/users/{userid}",
  "/v1/directory/departments",
  "/v1/directory/tags",
  "/v1/conversations",
  "/v1/conversation-aliases",
  "/v1/conversation-aliases/{id}",
  "/v1/capabilities",
  "/v1/media/upload",
  "/v1/media/{id}",
  "/v1/smartsheet/query",
  "/v1/smartsheet/describe",
  "/v1/smartsheet/upsert",
  "/v1/smartsheet/batch-upsert",
  "/v1/smartsheet/op",
  "/v1/actions",
  "/v1/actions/mine",
  "/v1/actions/mine/{id}",
  "/v1/actions/{id}",
  "/v1/actions/{id}/confirm",
  "/v1/actions/{id}/cancel",
  "/v1/docs/{id}",
  "/v1/docs/read",
  "/v1/docs/create",
  "/v1/docs/edit",
  "/v1/docs/share",
  "/v1/docs/search",
  "/v1/resources",
  "/v1/resources/resolve",
  "/v1/flows/doc-create-share",
  "/v1/kf/state",
  "/v1/kf/accounts",
  "/v1/kf/messages",
  "/v1/kf/handoff",
  "/v1/bot/messages",
  "/v1/bindings",
  "/v1/bindings/bulk",
  "/v1/bindings/{id}",
  "/v1/resource-acls",
  "/v1/resource-acls/{id}",
  "/v1/subscriptions",
  "/v1/subscriptions/{id}",
  "/v1/deliveries",
  "/v1/deliveries/{id}/replay",
  "/v1/outbound-jobs",
  "/v1/outbound-jobs/{id}/replay",
  "/v1/reachability",
  "/v1/audit",
  "/v1/events/recent",
  "/v1/status",
  "/metrics",
  "/mcp",
].sort();

function documentedPaths(): string[] {
  return [...spec.matchAll(/^ {2}(\/[^:\n]+):\s*$/gm)].map((match) => match[1]!).sort();
}

function blockFor(path: string): string {
  const marker = `\n  ${path}:\n`;
  const start = spec.indexOf(marker);
  if (start < 0) return "";
  const rest = spec.slice(start + marker.length);
  const nextPath = rest.search(/\n {2}\/[^\n]+:\n/);
  return nextPath >= 0 ? rest.slice(0, nextPath) : rest;
}

describe("openapi contract", () => {
  test("契约覆盖全部对外路由且没有多余路径", () => {
    expect(documentedPaths()).toEqual(EXPECTED_PATHS);
  });

  test("每个路径至少声明一个 HTTP 方法", () => {
    for (const path of EXPECTED_PATHS) {
      const block = blockFor(path);
      expect(block, `${path} 缺少定义`).not.toBe("");
      expect(/(^|\n) {4}(get|post|put|patch|delete):/.test(block), `${path} 没有声明方法`).toBe(true);
    }
  });

  test("声明 JWT Bearer 认证与统一错误结构", () => {
    expect(spec).toContain("openapi: 3.0.3");
    expect(spec).toContain("bearerAuth:");
    expect(spec).toContain("bearerFormat: JWT");
    expect(spec).toContain("Error:");
    expect(spec).toContain("CONFIRMATION_REQUIRED");
  });
});
