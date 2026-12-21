import crypto from "node:crypto";
import type { CallerConfig } from "./config.js";
import { ServiceError } from "./errors.js";
import { expandScopes } from "./scopes.js";

export const TOKEN_AUDIENCE = "wecom-capability-service";

export type TokenClaims = {
  iss: string;
  sub: string;
  aud: string;
  iat: number;
  exp: number;
  scope: string[];
  act_as?: string;
  jti?: string;
};

function base64url(input: Buffer | string): string {
  return Buffer.from(input).toString("base64url");
}

function signHmac(secret: string, data: string): string {
  return crypto.createHmac("sha256", secret).update(data).digest("base64url");
}

export function signToken(
  caller: CallerConfig,
  options: { ttlSeconds?: number; actAs?: string; scopes?: string[] } = {},
): string {
  const now = Math.floor(Date.now() / 1000);
  const claims: TokenClaims = {
    iss: caller.id,
    sub: caller.id,
    aud: TOKEN_AUDIENCE,
    iat: now,
    exp: now + (options.ttlSeconds ?? 900),
    scope: options.scopes ?? caller.scopes,
    ...(options.actAs ? { act_as: options.actAs } : {}),
    jti: crypto.randomUUID(),
  };
  const header = base64url(JSON.stringify({ alg: "HS256", typ: "JWT" }));
  const payload = base64url(JSON.stringify(claims));
  const signature = signHmac(caller.secret, `${header}.${payload}`);
  return `${header}.${payload}.${signature}`;
}

function decodeJson(segment: string): Record<string, unknown> {
  try {
    return JSON.parse(Buffer.from(segment, "base64url").toString("utf8")) as Record<string, unknown>;
  } catch {
    throw new ServiceError("UNAUTHENTICATED", "令牌格式非法");
  }
}

export function verifyToken(
  token: string,
  callers: CallerConfig[],
  options: { nowSeconds?: number } = {},
): { caller: CallerConfig; claims: TokenClaims } {
  const parts = token.split(".");
  if (parts.length !== 3) {
    throw new ServiceError("UNAUTHENTICATED", "令牌格式非法");
  }
  const [headerSegment, payloadSegment, signature] = parts as [string, string, string];
  const header = decodeJson(headerSegment);
  if (header.alg !== "HS256") {
    throw new ServiceError("UNAUTHENTICATED", "仅支持 HS256 令牌");
  }
  const payload = decodeJson(payloadSegment);
  const issuer = String(payload.iss ?? "");
  const caller = callers.find((item) => item.id === issuer);
  if (!caller) {
    throw new ServiceError("UNAUTHENTICATED", "未知调用方");
  }
  const expected = signHmac(caller.secret, `${headerSegment}.${payloadSegment}`);
  const actualBuffer = Buffer.from(signature);
  const expectedBuffer = Buffer.from(expected);
  if (
    actualBuffer.length !== expectedBuffer.length ||
    !crypto.timingSafeEqual(actualBuffer, expectedBuffer)
  ) {
    throw new ServiceError("UNAUTHENTICATED", "令牌签名无效");
  }

  const now = options.nowSeconds ?? Math.floor(Date.now() / 1000);
  const exp = Number(payload.exp ?? 0);
  const iat = Number(payload.iat ?? 0);
  if (!Number.isFinite(exp) || exp <= now) {
    throw new ServiceError("UNAUTHENTICATED", "令牌已过期");
  }
  if (Number.isFinite(iat) && iat > now + 60) {
    throw new ServiceError("UNAUTHENTICATED", "令牌签发时间非法");
  }
  if (String(payload.aud ?? "") !== TOKEN_AUDIENCE) {
    throw new ServiceError("UNAUTHENTICATED", "令牌受众不匹配");
  }
  const requestedScopes = expandScopes(
    Array.isArray(payload.scope)
      ? payload.scope.map((item) => String(item))
      : String(payload.scope ?? "")
          .split(/\s+/)
          .filter(Boolean),
  );
  // 权限以服务端配置为准：令牌只能缩小范围，不能放大
  const scopes = requestedScopes.filter((scope) => caller.scopes.includes(scope));
  if (requestedScopes.length > 0 && scopes.length === 0) {
    throw new ServiceError("FORBIDDEN_SCOPE", "令牌请求的权限不在调用方授权范围内");
  }
  const claims: TokenClaims = {
    iss: issuer,
    sub: String(payload.sub ?? issuer),
    aud: TOKEN_AUDIENCE,
    iat,
    exp,
    scope: scopes,
    ...(payload.act_as ? { act_as: String(payload.act_as) } : {}),
    ...(payload.jti ? { jti: String(payload.jti) } : {}),
  };
  return { caller, claims };
}
