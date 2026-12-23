"""控制台网关（M1 任务5）：静态托管 + 组件反向代理。

拓扑（§1.1）：gateway 是控制台 Web 入口。M1 降级环境四个组件以独立进程
运行，控制台由 gateway 同源托管；W7 起产品控制台只请求 ``/api/*``，
由本模块转发到产品服务（``CQ_PRODUCT_URL``，默认 product:8101）；
旧控制台路径 ``/api/kernel/*``、``/api/channel/*`` 保留为兼容入口。

静态资源：
- ``CQ_CONSOLE_DIST`` 指向构建产物目录（默认 ``products/cangqing/console/dist``）；
- ``/assets/*`` 走 StaticFiles；其余路径回退 index.html（SPA 刷新/深链）；
- 未构建时 ``/`` 返回 503 + 构建提示，不影响其他组件。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from cangqing_product.runtime.services.auth import (
    ROLE_ADMIN,
    SESSION_COOKIE,
    ConsoleUser,
    account_lock_enabled,
    account_lock_remaining,
    authenticate,
    auth_enabled,
    clear_session_cookie,
    create_session,
    current_session_id,
    current_user,
    list_sessions,
    login_rate_limit_enabled,
    login_retry_after,
    login_source_key,
    login_tenant_id,
    login_attempt_transaction,
    clear_login_failures,
    record_login_failure,
    record_auth_event,
    revoke_other_sessions,
    revoke_session,
    session_store_required,
    set_session_cookie,
    validate_auth_config,
    verify_token,
)

#: 代理允许的方法（控制台仅为 REST：GET/POST/PUT/DELETE）
_PROXY_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
#: 渠道回调匿名放行路径：``/api/channels/<channel>/callback``（docs/85 §17）
_CALLBACK_PATH_RE = re.compile(r"^channels/[a-z0-9_-]+/callback$")


class _AssetGZipMiddleware:
    """仅压缩前端静态资源；SSE/流式对话保持原样，避免缓冲。"""

    def __init__(self, app) -> None:  # noqa: ANN001
        self.app = app
        self._gzip = GZipMiddleware(app, minimum_size=1024)

    async def __call__(self, scope, receive, send):  # noqa: ANN001
        if scope.get("type") == "http" and scope.get("path", "").startswith("/assets/"):
            await self._gzip(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _upstream(component: str) -> str:
    env_name = f"CQ_{component.upper()}_URL"
    default = {
        "kernel": "http://127.0.0.1:8001",
        "channel": "http://127.0.0.1:8002",
        "product": "http://127.0.0.1:8101",
    }[component]
    return os.environ.get(env_name, default).rstrip("/")


def _console_dist() -> Path:
    configured = os.environ.get("CQ_CONSOLE_DIST")
    if configured:
        return Path(configured).expanduser().resolve()
    # console_gateway.py 位于 cangqing_product/runtime/services/ → parents[4] = products/cangqing。
    # W7 起 gateway 托管产品控制台构建产物；旧 cangqing/console/dist 不再默认使用。
    return (
        Path(__file__).resolve().parents[4]
        / "console" / "dist"
    ).resolve()


async def _stream_proxy(url: str, params, headers: dict[str, str]) -> StreamingResponse:
    # 内部组件转发不读系统代理，避免 Windows 系统代理把 127.0.0.1 请求劫持成 502。
    client = httpx.AsyncClient(timeout=httpx.Timeout(None, connect=5.0), trust_env=False)
    try:
        upstream = await client.send(
            client.build_request("GET", url, params=params, headers=headers), stream=True,
        )
    except BaseException:
        # 上游连接失败时 body() 尚未创建，必须在这里关闭客户端，避免连接泄漏。
        await client.aclose()
        raise

    async def body():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    response_headers = {
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    }
    content_type = upstream.headers.get("content-type", "text/event-stream")
    return StreamingResponse(body(), status_code=upstream.status_code,
                             media_type=content_type, headers=response_headers)


async def _proxy(
    request: Request,
    component: str,
    path: str,
    *,
    actor: str | None = None,
    role: str | None = None,
    tenant_id: str | None = None,
) -> Response:
    base = _upstream(component)
    url = f"{base}/{path}" if path else base
    headers = {
        k: v for k, v in request.headers.items() if k.lower() not in ("host", "content-length")
    }
    if actor is not None:
        headers["x-cq-user"] = actor
    if role is not None:
        headers["x-cq-role"] = role
    if tenant_id is not None:
        # 租户来自签名会话，必须覆盖浏览器原始头，防止跨租户伪造。
        headers["x-cq-tenant-id"] = tenant_id
    body = await request.body()
    if request.method == "GET" and path.endswith(("/stream", "/events")):
        return await _stream_proxy(url, request.query_params, headers)
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(900.0, connect=5.0), trust_env=False
        ) as client:
            upstream = await client.request(
                request.method,
                url,
                params=request.query_params,
                content=body,
                headers=headers,
            )
    except httpx.HTTPError as e:
        return JSONResponse(
            {"detail": f"上游组件不可用（{component}: {base}）: {type(e).__name__}: {e}"},
            status_code=502,
        )
    # 响应头白名单透传：Content-Disposition 若被丢弃，浏览器会用 URL 末段
    # "file" 作为下载名（docs/42 §5）。
    _FORWARD_HEADERS = (
        "content-type", "content-disposition", "content-length",
        "cache-control", "etag", "last-modified",
        "accept-ranges", "content-range",
    )
    response_headers = {
        name: upstream.headers[name]
        for name in _FORWARD_HEADERS
        if name in upstream.headers
    }
    response_headers.setdefault("content-type", "application/json")
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers=response_headers,
    )


def _admin_required(method: str, path: str) -> bool:
    """写操作且属于管理面 → 仅 admin；对话/检索/配置读取仍允许 member。"""
    if method.upper() == "GET":
        return False
    normalized = path.strip("/")
    if normalized in ("employees/import", "employees/import-demo"):
        return True
    if normalized.startswith("employees/") and normalized.endswith("/status"):
        return True
    # docs/30：技能查看允许成员，所有技能写操作仅管理员（含版本回滚/覆盖）。
    if normalized.startswith("employees/") and "/skills" in normalized:
        return True
    if normalized.startswith("skills/"):
        return True
    # G4 治理中心：审核决定/评测/外部技能源均为管理动作
    if normalized.startswith("governance/"):
        return True
    if normalized.startswith("channels/") and normalized.endswith("/config"):
        return True
    if normalized.startswith("channels/") and "/connect/" in normalized:
        return True
    if normalized.startswith("channel-accounts"):
        return True
    if normalized.startswith("channel-identities/"):
        return True
    if normalized == "channel-departments/bind" or normalized.startswith(
        "channel-departments/"
    ):
        return True
    if normalized.startswith("channel-org/"):
        return True
    if normalized.startswith("models/") and method.upper() != "GET":
        return True
    if normalized in ("knowledge/upload", "knowledge/rebuild"):
        return True
    if normalized == "knowledge/folders" or normalized.startswith("knowledge/folders/"):
        return True
    if normalized.startswith("knowledge/documents/"):
        return True
    if normalized.startswith("auth/users") and method.upper() != "GET":
        return True
    if normalized == "tenants" or normalized.startswith("tenants/"):
        return True
    if normalized == "departments" or normalized.startswith("departments/"):
        return True
    if normalized.startswith("auth/users/") and normalized.endswith("/department"):
        return True
    if normalized.startswith("authz/") or normalized == "authz":
        return True
    if normalized == "license/import":
        return True
    if normalized == "connectors" and method.upper() != "GET":
        return True
    if normalized.startswith("connectors/"):
        return True
    return False


def _guard(request: Request, component: str, path: str) -> tuple[Response | None, ConsoleUser | None]:
    """认证/角色闸门：返回 (错误响应, 当前用户)。"""
    user = current_user(request)
    if user is None:
        return (
            JSONResponse(
                {"detail": "未登录或会话已过期，请重新登录", "code": "unauthorized"},
                status_code=401,
            ),
            None,
        )
    if _admin_required(request.method, path) and user.role != ROLE_ADMIN:
        admin_access = "admin.access" in getattr(user, "permissions", ())
        if not admin_access and path.strip("/").startswith(
            ("channel-org/", "channel-departments/")
        ):
            admin_access = "channel.company.manage" in getattr(
                user, "permissions", (),
            )
        if not admin_access and path.strip("/").startswith("channel-identities/"):
            perms = getattr(user, "permissions", ())
            admin_access = any(
                code in perms for code in ("user.manage", "org.manage", "channel.company.manage")
            )
        if not admin_access:
            return (
                JSONResponse(
                    {"detail": "该操作需要管理员角色", "code": "forbidden"},
                    status_code=403,
                ),
                user,
            )
    from cangqing_product.runtime.storage.tenancy import block_reason

    blocked = block_reason(user.tenant_id)
    if blocked is not None:
        # 已登录用户的租户被停用/注销：立即拦截，无需等待会话过期。
        return (
            JSONResponse(
                {
                    "detail": "该租户已停用，请联系管理员" if blocked == "suspended"
                    else "该租户已注销",
                    "code": f"tenant_{blocked}",
                },
                status_code=403,
            ),
            user,
        )
    return None, user


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    tenant_id: str | None = Field(default=None, max_length=80)


def _mount_static(app: FastAPI) -> None:
    dist = _console_dist()
    index = dist / "index.html"
    if not index.is_file():
        @app.get("/")
        async def console_not_built() -> JSONResponse:
            return JSONResponse(
                {
                    "detail": "控制台前端尚未构建：cd products/cangqing/console && pnpm install && pnpm build"
                    "（或设置 CQ_CONSOLE_DIST 指向 dist）",
                    "expected_dist": str(dist),
                },
                status_code=503,
            )

        return

    assets = dist / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets)), name="console-assets")

    @app.get("/{full_path:path}")
    async def console_spa(full_path: str) -> FileResponse:
        """优先返回静态文件；其余回退 index.html（前端路由刷新）。

        index.html 不缓存：重新构建后用户刷新即可拿到新的 assets 哈希；
        assets 文件名带内容哈希，可长期缓存。
        """
        candidate = (dist / full_path).resolve()
        if candidate != dist and not candidate.is_relative_to(dist):
            raise HTTPException(404, "path outside console dist")
        if candidate.is_file():
            headers = {"Cache-Control": "no-cache"} if candidate == index else {}
            return FileResponse(candidate, headers=headers)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})


def build_console_gateway(app: FastAPI) -> None:
    """挂载 gateway 的控制台认证、代理与静态资源。"""

    validate_auth_config()
    app.add_middleware(_AssetGZipMiddleware)
    from cangqing_product.runtime.services.idp import build_idp_router

    # 外部 IdP（OIDC 跳转 / LDAP 绑定）只挂在网关：它是唯一对外入口。
    app.include_router(build_idp_router())

    @app.get("/api/auth/me")
    async def auth_me(request: Request) -> JSONResponse:
        user = current_user(request)
        if user is not None:
            from cangqing_product.runtime.storage.tenancy import block_reason

            if block_reason(user.tenant_id) is not None:
                # 租户停用/注销后前端应回到登录页，而不是继续展示半可用控制台。
                user = None
        return JSONResponse(
            {
                "auth_enabled": auth_enabled(),
                "authenticated": user is not None,
                "user": user.public() if user else None,
            }
        )

    @app.post("/api/auth/login")
    async def auth_login(body: LoginIn, request: Request) -> JSONResponse:
        if not auth_enabled():
            user = current_user(request)
            return JSONResponse(
                {
                    "detail": "认证未启用（CQ_AUTH_ENABLED=0）",
                    "auth_enabled": False,
                    "user": user.public() if user else None,
                }
            )
        source_key = login_source_key(request)
        try:
            login_tenant = login_tenant_id(body.username, body.tenant_id)
        except ValueError:
            # 非法租户不可能认证成功，但不能让变化的非法标识绕过失败计数。
            # 仍把原始 body.tenant_id 传给 authenticate，由其统一拒绝。
            login_tenant = "default"
        from cangqing_product.runtime.storage.tenancy import block_reason

        blocked = block_reason(login_tenant)
        if blocked is not None:
            # 租户已停用/注销：统一 403，不泄露账号是否存在。
            record_auth_event(
                body.username, "auth_tenant_blocked", tenant_id=login_tenant,
                detail={"tenant_status": blocked},
            )
            message = (
                "该租户已停用，请联系管理员" if blocked == "suspended"
                else "该租户已注销"
            )
            return JSONResponse(
                {"detail": message, "code": f"tenant_{blocked}"}, status_code=403,
            )
        attempts = None
        if login_rate_limit_enabled():
            from cangqing_product.runtime.storage.db import Database

            attempts = Database(tenant_id=login_tenant)
            lock_remaining = 0
            try:
                with login_attempt_transaction(
                    attempts, tenant_id=login_tenant, source_key=source_key,
                ):
                    if account_lock_enabled():
                        lock_remaining = account_lock_remaining(
                            attempts, tenant_id=login_tenant,
                            username=body.username, source_key=source_key,
                        )
                    retry_after = max(lock_remaining, login_retry_after(
                        attempts, tenant_id=login_tenant,
                        username=body.username, source_key=source_key,
                    ))
            except Exception:  # noqa: BLE001 - 存储故障时不得绕过防爆破闸门
                return JSONResponse(
                    {"detail": "登录安全检查暂不可用，请联系管理员"},
                    status_code=503,
                )
            if retry_after > 0:
                locked = lock_remaining > 0
                record_auth_event(
                    body.username, "auth_rate_limited", tenant_id=login_tenant,
                    detail={"retry_after": retry_after, "account_locked": locked},
                )
                return JSONResponse(
                    {
                        "detail": f"失败次数过多，请 {retry_after} 秒后再试",
                        "code": "account_locked" if locked else "rate_limited",
                    },
                    status_code=429,
                    headers={"Retry-After": str(retry_after)},
                )
        user = authenticate(body.username, body.password, body.tenant_id)
        if user is None:
            if attempts is not None:
                try:
                    with login_attempt_transaction(
                        attempts, tenant_id=login_tenant, source_key=source_key,
                    ):
                        # 重新检查：密码校验期间可能已有并发失败达到阈值。
                        retry_after = login_retry_after(
                            attempts, tenant_id=login_tenant,
                            username=body.username, source_key=source_key,
                        )
                        if retry_after > 0:
                            return JSONResponse(
                                {"detail": f"失败次数过多，请 {retry_after} 秒后再试",
                                 "code": "rate_limited"},
                                status_code=429,
                                headers={"Retry-After": str(retry_after)},
                            )
                        record_login_failure(
                            attempts, tenant_id=login_tenant,
                            username=body.username, source_key=source_key,
                        )
                except Exception:  # noqa: BLE001 - 不把存储细节暴露给未认证调用方
                    return JSONResponse(
                        {"detail": "登录安全检查暂不可用，请联系管理员"},
                        status_code=503,
                    )
            record_auth_event(
                body.username, "auth_failed", tenant_id=login_tenant,
                detail={"source": "console", "reason": "invalid_credentials_or_disabled"},
            )
            return JSONResponse({"detail": "用户名或密码错误"}, status_code=401)
        if attempts is not None:
            try:
                with login_attempt_transaction(
                    attempts, tenant_id=user.tenant_id, source_key=source_key,
                ):
                    clear_login_failures(
                        attempts, tenant_id=user.tenant_id,
                        username=user.username, source_key=source_key,
                    )
            except Exception:  # noqa: BLE001 - 不因此阻止已通过密码验证的登录
                pass
        session_id = create_session(
            user, source_key=source_key,
            user_agent=request.headers.get("user-agent", ""),
        )
        if session_id is None and session_store_required():
            return JSONResponse(
                {"detail": "会话存储不可用，请联系管理员（需执行 migration 042）"},
                status_code=503,
            )
        response = JSONResponse({"detail": "ok", "user": user.public()})
        set_session_cookie(response, user, session_id)
        record_auth_event(
            user.username, "login", tenant_id=user.tenant_id,
            detail={"session": (session_id or "")[:8], "session_store": bool(session_id)},
        )
        return response

    @app.get("/api/auth/sessions")
    async def auth_sessions(request: Request) -> JSONResponse:
        user = current_user(request)
        if user is None:
            return JSONResponse(
                {"detail": "未登录或会话已过期，请重新登录", "code": "unauthorized"},
                status_code=401,
            )
        try:
            items = list_sessions(
                user.tenant_id, user.username, current_session_id(request),
            )
        except Exception:  # noqa: BLE001 - 未迁移/库不可用时明确报错
            return JSONResponse(
                {"detail": "会话存储不可用，请确认已执行 migration 042"}, status_code=503,
            )
        return JSONResponse({"items": items})

    @app.delete("/api/auth/sessions/{session_id}")
    async def auth_revoke_session(
        session_id: str, request: Request, response: Response,
    ) -> JSONResponse:
        user = current_user(request)
        if user is None:
            return JSONResponse(
                {"detail": "未登录或会话已过期，请重新登录", "code": "unauthorized"},
                status_code=401,
            )
        current = current_session_id(request)
        revoked = revoke_session(
            session_id, tenant_id=user.tenant_id, username=user.username,
            revoked_by=user.username, reason="user_revoke",
        )
        if not revoked:
            return JSONResponse({"detail": "会话不存在或已失效"}, status_code=404)
        if session_id == current:
            clear_session_cookie(response)
        record_auth_event(
            user.username, "auth_session_revoke", tenant_id=user.tenant_id,
            detail={"session": session_id[:8], "self": session_id == current},
        )
        return JSONResponse({"detail": "ok"})

    @app.post("/api/auth/sessions/revoke-others")
    async def auth_revoke_others(request: Request) -> JSONResponse:
        user = current_user(request)
        if user is None:
            return JSONResponse(
                {"detail": "未登录或会话已过期，请重新登录", "code": "unauthorized"},
                status_code=401,
            )
        revoked = revoke_other_sessions(
            tenant_id=user.tenant_id, username=user.username,
            keep_jti=current_session_id(request), revoked_by=user.username,
        )
        record_auth_event(
            user.username, "auth_sessions_revoke_others", tenant_id=user.tenant_id,
            detail={"revoked": revoked},
        )
        return JSONResponse({"detail": "ok", "revoked": revoked})

    @app.post("/api/auth/logout")
    async def auth_logout(request: Request) -> JSONResponse:
        user = current_user(request)
        token_user = verify_token(request.cookies.get(SESSION_COOKIE))
        if token_user and token_user.session_id:
            revoke_session(
                token_user.session_id, username=token_user.username,
                revoked_by=token_user.username, reason="logout",
            )
        response = JSONResponse({"detail": "ok"})
        clear_session_cookie(response)
        if user is not None:
            record_auth_event(user.username, "logout", tenant_id=user.tenant_id)
        return response

    @app.api_route("/api/kernel/{path:path}", methods=_PROXY_METHODS)
    async def proxy_kernel(request: Request, path: str) -> Response:
        """旧控制台路径兼容：W9 起统一转发产品服务（`/api/kernel/x` → `/api/x`）。"""
        error, user = _guard(request, "product", path)
        if error is not None:
            return error
        return await _proxy(
            request, "product", f"api/{path}", actor=user.username, role=user.role,
            tenant_id=user.tenant_id,
        )

    @app.api_route("/api/channel/{path:path}", methods=_PROXY_METHODS)
    async def proxy_channel(request: Request, path: str) -> Response:
        """旧控制台路径兼容：W9 起统一转发产品服务。

        - ``channels/web/*``（旧聊天主链路）→ ``/api/chat/*``；
        - ``channels|channel-identities|channel-accounts`` → ``/api/*``。
        """
        error, user = _guard(request, "product", path)
        if error is not None:
            return error
        if path.startswith("channels/web/"):
            target = f"api/chat/{path[len('channels/web/'):]}"
        else:
            target = f"api/{path}"
        return await _proxy(
            request, "product", target, actor=user.username, role=user.role,
            tenant_id=user.tenant_id,
        )

    @app.api_route("/api/{path:path}", methods=_PROXY_METHODS)
    async def proxy_product(request: Request, path: str) -> Response:
        """W7：产品服务统一入口。

        ``/api/auth/me|login|logout`` 由本网关原生处理（注册顺序优先），
        ``/api/kernel/*``、``/api/channel/*`` 为旧控制台兼容入口；其余
        ``/api/*`` 全部转发到产品服务 ``products/cangqing/service``。
        """
        # 企微/飞书等平台回调没有控制台会话，必须允许匿名进入；
        # 安全由渠道自身的签名校验（验签 + 加解密）兜底。
        if _CALLBACK_PATH_RE.match(path):
            return await _proxy(request, "product", f"api/{path}")
        error, user = _guard(request, "product", path)
        if error is not None:
            return error
        return await _proxy(
            request, "product", f"api/{path}", actor=user.username, role=user.role,
            tenant_id=user.tenant_id,
        )

    _mount_static(app)
