import { describe, expect, test } from "vitest";
import { ServiceError } from "./errors.js";
import { TOKEN_AUDIENCE, signToken, verifyToken } from "./token.js";

const caller = { id: "ai-platform", secret: "0123456789abcdef0123456789abcdef", scopes: ["message.send"] };

describe("caller token", () => {
  test("签发后可验证并保留 scope", () => {
    const token = signToken(caller, { ttlSeconds: 60 });
    const { claims } = verifyToken(token, [caller]);
    expect(claims.iss).toBe("ai-platform");
    expect(claims.aud).toBe(TOKEN_AUDIENCE);
    expect(claims.scope).toEqual(["message.send"]);
  });

  test("篡改 payload 会被拒绝", () => {
    const token = signToken(caller, { ttlSeconds: 60 });
    const [header, , signature] = token.split(".");
    const tampered = Buffer.from(
      JSON.stringify({
        iss: "ai-platform",
        sub: "ai-platform",
        aud: TOKEN_AUDIENCE,
        iat: Math.floor(Date.now() / 1000),
        exp: Math.floor(Date.now() / 1000) + 60,
        scope: ["admin.manage"],
      }),
    ).toString("base64url");
    expect(() => verifyToken(`${header}.${tampered}.${signature}`, [caller])).toThrow(ServiceError);
  });

  test("过期令牌被拒绝", () => {
    const token = signToken(caller, { ttlSeconds: 1 });
    expect(() => verifyToken(token, [caller], { nowSeconds: Math.floor(Date.now() / 1000) + 10 })).toThrow(
      /过期/,
    );
  });

  test("未知调用方被拒绝", () => {
    const token = signToken(caller, { ttlSeconds: 60 });
    expect(() => verifyToken(token, [])).toThrow(/未知调用方/);
  });

  test("令牌不能放大服务端配置的权限", () => {
    const limited = { ...caller, scopes: ["message.send"] };
    const token = signToken(limited, { ttlSeconds: 60, scopes: ["message.send", "admin.manage"] });
    const { claims } = verifyToken(token, [limited]);
    expect(claims.scope).toEqual(["message.send"]);
  });
});
