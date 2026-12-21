import type { AuthContext } from "./auth.js";
import { ServiceError } from "./errors.js";
import type { Store } from "./store.js";

/** 越权拒绝同样要留痕，MCP 与 REST 都能按 request_id 查到 */
export function requireScopeWithAudit(
  store: Store,
  auth: AuthContext,
  scope: string,
  action: string,
  resource: string,
): void {
  if (auth.scopes.includes(scope)) return;
  store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action,
    resource,
    decision: "DENY",
    result: "REJECTED",
    errorCode: "FORBIDDEN_SCOPE",
  });
  throw new ServiceError("FORBIDDEN_SCOPE", `调用方缺少权限：${scope}`);
}

/**
 * 资源级授权（白名单）。
 * 仅当该调用方为该能力配置过 ACL 时生效：配置后未列出的资源一律拒绝；
 * 未配置时沿用 scope 授权，保持既有行为不变。
 */
export function requireResourceAcl(
  store: Store,
  auth: AuthContext,
  capability: string,
  resourceKey: string,
  auditAction: string,
  auditResource: string,
): void {
  if (!store.hasResourceAcls(auth.callerId, capability)) return;
  if (store.isResourceAllowed(auth.callerId, capability, resourceKey)) return;
  store.recordAudit({
    requestId: auth.requestId,
    caller: auth.callerId,
    action: auditAction,
    resource: auditResource,
    decision: "DENY",
    result: "REJECTED",
    errorCode: "FORBIDDEN_RESOURCE",
  });
  throw new ServiceError("FORBIDDEN_RESOURCE", "资源不在调用方授权范围内");
}
