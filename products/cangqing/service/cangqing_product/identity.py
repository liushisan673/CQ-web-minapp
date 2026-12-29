"""Product tenant mapping and short-lived service-to-Core tokens.

The legacy product uses the string key ``default``.  It maps to the fixed
development tenant UUID so existing installations keep a stable identity;
other product keys use UUIDv5 until the platform provisioning table is
available.  The mapping must be persisted by the control plane before
dedicated data-plane migration; deterministic mapping is not a replacement
for that registry.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import uuid
from collections.abc import Iterable

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from cangqing_product.legacy_proxy import forward_request

DEFAULT_PRODUCT_TENANT = "default"
DEFAULT_GLOBAL_TENANT = "00000000-0000-4000-8000-000000000001"
TENANT_NAMESPACE = uuid.UUID("6ba7b811-9dad-11d1-80b4-00c04fd430c8")


def tenant_uuid(product_tenant_key: str | None) -> str:
    """Return the stable global tenant UUID for a Cangqing tenant key."""

    key = (product_tenant_key or DEFAULT_PRODUCT_TENANT).strip()
    if not key:
        key = DEFAULT_PRODUCT_TENANT
    if key == DEFAULT_PRODUCT_TENANT:
        return DEFAULT_GLOBAL_TENANT
    try:
        return str(uuid.UUID(key))
    except ValueError:
        return str(uuid.uuid5(TENANT_NAMESPACE, f"cangqing:{key}"))


def gateway_actor(request: Request) -> tuple[str, str, str]:
    """从网关注入头解析身份，返回 (user, role, tenant_key)。

    产品服务只能经控制台网关访问；``CQ_TRUST_GATEWAY_HEADERS=1`` 是显式开关。
    租户仍是 legacy 的字符串租户键（如 ``default``），到 Core ``tenant_uuid``
    的转换只走本模块 ``tenant_uuid()``。
    """

    if os.environ.get("CQ_TRUST_GATEWAY_HEADERS") != "1":
        raise HTTPException(status_code=503, detail="产品 BFF 尚未启用网关注入身份")
    actor = request.headers.get("x-cq-user", "")
    role = request.headers.get("x-cq-role", "")
    if not actor or role not in {"admin", "member"}:
        raise HTTPException(status_code=401, detail="缺少控制台登录身份")
    tenant = request.headers.get("x-cq-tenant-id") or os.environ.get("CQ_TENANT_KEY", "default")
    if not tenant or len(tenant) > 80 or not all(c.isalnum() or c in "-_." for c in tenant):
        raise HTTPException(status_code=401, detail="缺少有效控制台租户")
    return actor, role, tenant


def identity_guard(
    request: Request,
) -> tuple[dict[str, str] | None, Response | None]:
    """解析网关身份并执行管理写闸门，返回 (身份头, 错误响应)。

    产品服务取代控制台网关后，必须自己保留 legacy 网关
    ``_admin_required`` 的语义：非 GET 的管理写操作仅管理员；错误体与旧网关
    一致（``detail`` + ``code=forbidden``），避免成员经新入口绕过管理面。
    未启用网关注入身份（``CQ_TRUST_GATEWAY_HEADERS``）时仍由
    ``gateway_actor`` 抛 401/503。
    """

    actor, role, tenant = gateway_actor(request)
    from cangqing_product.runtime.storage.tenancy import block_reason

    blocked = block_reason(tenant)
    if blocked is not None:
        return None, JSONResponse(
            {
                "detail": "该租户已停用，请联系管理员" if blocked == "suspended"
                else "该租户已注销",
                "code": f"tenant_{blocked}",
            },
            status_code=403,
        )
    if request.method.upper() not in {"GET", "HEAD", "OPTIONS"} and role != "admin":
        # 渠道账号允许普通成员管理自己的机器人；具体归属/角色由 channel 组件
        # 的账号权限矩阵二次校验，避免成员越权管理企业应用或他人账号。
        path = request.url.path
        member_account_write = path.startswith(
            ("/api/channel-accounts", "/api/kernel/channel-accounts")
        )
        if not member_account_write:
            allowed = False
            channel_org = path.startswith(
                (
                    "/api/channel-org/", "/api/kernel/channel-org/",
                    "/api/channel-departments/", "/api/kernel/channel-departments/",
                )
            )
            identity_write = path.startswith(
                (
                    "/api/channel-identities/", "/api/kernel/channel-identities/",
                )
            )
            try:
                from cangqing_product.runtime.auth import rbac

                authz = rbac.get_authz(tenant, actor, legacy_role=role)
                allowed = authz.can("admin.access")
                if not allowed and channel_org:
                    allowed = authz.can(
                        "channel.company.manage", require_company=True,
                    )
                if not allowed and identity_write:
                    allowed = (
                        authz.can("user.manage", require_company=True)
                        or authz.can("org.manage", require_company=True)
                        or authz.can("channel.company.manage", require_company=True)
                    )
            except Exception:  # noqa: BLE001 - 权限解析失败时按拒绝处理
                allowed = False
            if not allowed:
                return None, JSONResponse(
                    {"detail": "该操作需要管理员角色", "code": "forbidden"},
                    status_code=403,
                )
    return (
        {
            "x-cq-user": actor,
            "x-cq-role": role,
            "x-cq-tenant-id": tenant,
        },
        None,
    )


def create_auth_router(
    *,
    gateway_base_url: str | None = None,
    gateway_transport: httpx.AsyncBaseTransport | None = None,
) -> APIRouter:
    """W1 身份门面：登录/登出/当前用户。

    登录态、密码校验、限速与审计仍在 legacy gateway（W5 再迁）；本路由只做
    入口搬家，响应结构、状态码和 Set-Cookie 与旧入口一致。
    """

    base_url = gateway_base_url or os.environ.get(
        "CQ_GATEWAY_URL", "http://127.0.0.1:8000"
    )
    router = APIRouter()

    @router.get("/api/auth/me")
    async def auth_me(request: Request) -> Response:
        return await forward_request(
            request,
            base_url=base_url,
            path="/api/auth/me",
            transport=gateway_transport,
            forward_cookies=True,
        )

    @router.post("/api/auth/login")
    async def auth_login(request: Request) -> Response:
        return await forward_request(
            request,
            base_url=base_url,
            path="/api/auth/login",
            transport=gateway_transport,
            forward_cookies=True,
        )

    @router.post("/api/auth/register")
    async def auth_register(request: Request) -> Response:
        return await forward_request(
            request,
            base_url=base_url,
            path="/api/auth/register",
            transport=gateway_transport,
            forward_cookies=True,
        )

    @router.post("/api/auth/logout")
    async def auth_logout(request: Request) -> Response:
        return await forward_request(
            request,
            base_url=base_url,
            path="/api/auth/logout",
            transport=gateway_transport,
            forward_cookies=True,
        )

    @router.get("/api/auth/sessions")
    async def auth_sessions(request: Request) -> Response:
        return await forward_request(
            request,
            base_url=base_url,
            path="/api/auth/sessions",
            transport=gateway_transport,
            forward_cookies=True,
        )

    @router.post("/api/auth/sessions/revoke-others")
    async def auth_revoke_others(request: Request) -> Response:
        return await forward_request(
            request,
            base_url=base_url,
            path="/api/auth/sessions/revoke-others",
            transport=gateway_transport,
            forward_cookies=True,
        )

    @router.delete("/api/auth/sessions/{session_id}")
    async def auth_revoke_session(session_id: str, request: Request) -> Response:
        return await forward_request(
            request,
            base_url=base_url,
            path=f"/api/auth/sessions/{session_id}",
            transport=gateway_transport,
            forward_cookies=True,
        )

    return router


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class CoreTokenIssuer:
    """Issue HS256 JWTs accepted by Core.

    Production should use the platform identity service and an asymmetric
    algorithm when multiple issuers are deployed.  HS256 is the documented
    local/shared-secret compatibility mode.
    """

    def __init__(
        self,
        secret: str | bytes,
        *,
        issuer: str = "cangqing-product",
        audience: str = "cangqing-core",
        ttl_seconds: int = 300,
    ) -> None:
        if not secret:
            raise ValueError("Core JWT secret is required")
        self.secret = secret.encode("utf-8") if isinstance(secret, str) else secret
        self.issuer = issuer
        self.audience = audience
        self.ttl_seconds = ttl_seconds

    def issue(
        self,
        *,
        tenant_id: str | None = None,
        actor_id: str,
        actor_type: str = "user",
        scopes: Iterable[str] = (
            "core.run",
            "core.read",
            "core.resume",
            "core.cancel",
        ),
        product_tenant_key: str | None = None,
        ttl_seconds: int | None = None,
    ) -> str:
        if actor_type not in {"user", "employee", "system", "service"}:
            raise ValueError(f"unsupported actor_type: {actor_type}")
        now = int(time.time())
        global_tenant = tenant_id or tenant_uuid(product_tenant_key)
        header = {"alg": "HS256", "typ": "JWT"}
        payload = {
            "iss": self.issuer,
            "aud": self.audience,
            "sub": actor_id,
            "tenant_id": global_tenant,
            "actor_type": actor_type,
            "scopes": sorted(set(scopes)),
            "iat": now,
            "exp": now + (ttl_seconds or self.ttl_seconds),
            "jti": uuid.uuid4().hex,
        }
        head = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        body = _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        signing_input = f"{head}.{body}".encode("ascii")
        signature = hmac.new(self.secret, signing_input, hashlib.sha256).digest()
        return f"{head}.{body}.{_b64url(signature)}"
