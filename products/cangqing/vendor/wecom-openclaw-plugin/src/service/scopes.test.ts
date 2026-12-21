import { describe, expect, test } from "vitest";
import { ALL_SCOPES, expandScopes } from "./scopes.js";
import { signToken, verifyToken } from "./token.js";
import type { CallerConfig } from "./config.js";

describe("scope 通配符", () => {
  test('"*" 展开为全部 scope', () => {
    expect(expandScopes(["*"])).toEqual([...ALL_SCOPES]);
  });

  test("通配符与具体 scope 混用会去重且保留顺序", () => {
    const scopes = expandScopes(["meeting.read", "meeting.read", "*", "audit.read"]);
    expect(scopes[0]).toBe("meeting.read");
    expect(new Set(scopes).size).toBe(scopes.length);
    expect(scopes).toEqual(expect.arrayContaining([...ALL_SCOPES]));
  });

  test("空字符串与空白会被忽略", () => {
    expect(expandScopes(["", "  ", "meeting.read"])).toEqual(["meeting.read"]);
  });

  test("令牌里的 * 同样展开，并仍受服务端配置约束", () => {
    const caller: CallerConfig = {
      id: "caller_1",
      secret: "0123456789abcdef",
      scopes: expandScopes(["*"]),
    };
    const token = signToken(caller, { scopes: ["*"] });
    const { claims } = verifyToken(token, [caller]);
    expect(claims.scope).toEqual([...ALL_SCOPES]);
  });
});
