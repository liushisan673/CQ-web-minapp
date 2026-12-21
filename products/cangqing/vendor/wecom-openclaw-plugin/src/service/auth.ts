import crypto from "node:crypto";
import type { ServiceConfig } from "./config.js";
import { ServiceError } from "./errors.js";
import type { AuditInput } from "./store.js";
import { verifyToken, type TokenClaims } from "./token.js";

export type AuthContext = {
  callerId: string;
  scopes: string[];
  requestId: string;
  /** 委托主体（内部 subject_id）；无委托时为空 */
  actAs?: string;
  /** 本次请求使用的认证方式 */
  authMethod?: "jwt" | "api_key" | "mtls";
};

/** 只依赖绑定查询与审计写入，便于单测与门面层注入 */
export type BindingLookup = {
  getBindingBySubject(subjectId: string): { subject_id: string } | undefined;
  recordAudit?(input: AuditInput): void;
};

export const ACT_AS_SCOPE = "identity.act_as";
const ACT_AS_MAX_LENGTH = 128;

export function authenticate(
  authorization: string | undefined,
  config: ServiceConfig,
  requestId: string,
  bindings?: BindingLookup,
): AuthContext {
  if (!authorization || !authorization.startsWith("Bearer ")) {
    throw new ServiceError("UNAUTHENTICATED", "缺少 Bearer 令牌");
  }
  const token = authorization.slice("Bearer ".length).trim();
  if (!token) {
    throw new ServiceError("UNAUTHENTICATED", "令牌为空");
  }
  const { caller, claims } = verifyToken(token, config.callers);
  const actAs = resolveActAs(caller.id, claims, requestId, bindings);
  return {
    callerId: caller.id,
    scopes: claims.scope,
    requestId,
    authMethod: "jwt",
    ...(actAs ? { actAs } : {}),
  };
}

export type AuthRequest = {
  authorization?: string;
  apiKey?: string;
  /** 可信代理注入的 mTLS 主体；只有配置开启信任时才生效 */
  mtlsSubject?: string;
};

/**
 * 认证优先级：Bearer JWT > X-API-Key > mTLS 主体头。
 * - Bearer 与 API Key 同时出现视为冲突，直接拒绝
 * - mTLS 头是可选的补充，不会与 Bearer/API Key 冲突（反代通常会同时注入）
 */
export function authenticateRequest(
  input: AuthRequest,
  config: ServiceConfig,
  requestId: string,
  bindings?: BindingLookup,
): AuthContext {
  const hasBearer = Boolean(input.authorization);
  const hasApiKey = Boolean(input.apiKey);
  if (hasBearer && hasApiKey) {
    throw new ServiceError("UNAUTHENTICATED", "只能使用一种认证方式（Bearer 或 X-API-Key）");
  }
  if (hasBearer) {
    return authenticate(input.authorization, config, requestId, bindings);
  }
  if (hasApiKey) {
    return authenticateApiKey(input.apiKey!, config, requestId);
  }
  if (input.mtlsSubject) {
    if (!config.trustMtlsHeader) {
      throw new ServiceError("UNAUTHENTICATED", "mTLS 认证未启用");
    }
    return authenticateMtls(input.mtlsSubject, config, requestId);
  }
  throw new ServiceError("UNAUTHENTICATED", "缺少认证凭据");
}

export function authenticateApiKey(
  apiKey: string,
  config: ServiceConfig,
  requestId: string,
): AuthContext {
  const key = apiKey.trim();
  if (!key) {
    throw new ServiceError("UNAUTHENTICATED", "API Key 为空");
  }
  const caller = config.callers.find((item) => item.apiKey && secureEqual(item.apiKey, key));
  if (!caller) {
    throw new ServiceError("UNAUTHENTICATED", "API Key 无效");
  }
  return { callerId: caller.id, scopes: caller.scopes, requestId, authMethod: "api_key" };
}

export function authenticateMtls(
  subject: string,
  config: ServiceConfig,
  requestId: string,
): AuthContext {
  const value = subject.trim();
  if (!value) {
    throw new ServiceError("UNAUTHENTICATED", "mTLS 主体为空");
  }
  const caller = config.callers.find((item) => item.mtlsSubject === value);
  if (!caller) {
    throw new ServiceError("UNAUTHENTICATED", "mTLS 主体未授权");
  }
  return { callerId: caller.id, scopes: caller.scopes, requestId, authMethod: "mtls" };
}

function secureEqual(a: string, b: string): boolean {
  const left = Buffer.from(a);
  const right = Buffer.from(b);
  if (left.length !== right.length) return false;
  return crypto.timingSafeEqual(left, right);
}

/**
 * act_as 委托校验：
 * 1. 调用方令牌必须包含 identity.act_as（且该 scope 已在服务端配置中授予）
 * 2. 委托主体必须存在有效绑定
 * 3. 资源范围仍由调用方 ACL / scope 决定，委托不会放大权限
 */
function resolveActAs(
  callerId: string,
  claims: TokenClaims,
  requestId: string,
  bindings?: BindingLookup,
): string | undefined {
  const subject = claims.act_as?.trim();
  if (!subject) return undefined;

  if (subject.length > ACT_AS_MAX_LENGTH) {
    throw new ServiceError("INVALID_REQUEST", "act_as 过长", { act_as: subject.slice(0, 32) });
  }
  if (!claims.scope.includes(ACT_AS_SCOPE)) {
    throw new ServiceError("FORBIDDEN_SCOPE", `act_as 委托需要权限：${ACT_AS_SCOPE}`, {
      caller_id: callerId,
      act_as: subject,
    });
  }
  if (!bindings) {
    throw new ServiceError("INTERNAL_ERROR", "服务未接入绑定存储，无法处理 act_as");
  }
  if (!bindings.getBindingBySubject(subject)) {
    throw new ServiceError("IDENTITY_UNBOUND", "act_as 主体未绑定企微身份", {
      caller_id: callerId,
      act_as: subject,
    });
  }

  recordActAsAudit(bindings, {
    requestId,
    callerId,
    subject,
    action: "ACT_AS_AUTHENTICATED",
    decision: "ALLOW",
    result: "SUCCESS",
  });
  return subject;
}

function recordActAsAudit(
  bindings: BindingLookup | undefined,
  input: {
    requestId: string;
    callerId: string;
    subject: string;
    action: string;
    decision: "ALLOW" | "DENY";
    result: "SUCCESS" | "REJECTED";
    errorCode?: string;
  },
): void {
  bindings?.recordAudit?.({
    requestId: input.requestId,
    caller: input.callerId,
    action: input.action,
    resource: `subject:${input.subject}`,
    decision: input.decision,
    result: input.result,
    errorCode: input.errorCode ?? null,
    detail: { act_as: input.subject },
  });
}

export function requireScope(auth: AuthContext, scope: string): void {
  if (!auth.scopes.includes(scope)) {
    throw new ServiceError("FORBIDDEN_SCOPE", `调用方缺少权限：${scope}`);
  }
}
