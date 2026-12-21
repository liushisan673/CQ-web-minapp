"""W5：用户管理与审计门面（docs/73 §4 W5）。

苍擎用户/租户体系与 ERP 平台 IAM 不合并：用户目录、角色、登录失败计数
仍由 legacy kernel 持有（``auth_user``/``auth_login_attempt``），产品服务只搬
入口，响应结构、状态码与错误体保持与旧入口一致。

- 用户：``/auth/users`` 列表/新建、``PATCH|DELETE /auth/users/{username}``、
  ``POST /auth/users/{username}/unlock-login``（登录限速解锁）；
- 审计：``/audit/events``、``/audit/event-types`` 只读检索。

同时注册旧控制台路径（``/api/kernel/*``）作为兼容别名，W6 迁移控制台时可
直接切换上游。登录/登出与密码校验仍在 legacy gateway（W1 门面），
限速与审计行为保持一致。
"""

from __future__ import annotations

import os

import httpx
from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse

from cangqing_product.identity import identity_guard
from cangqing_product.legacy_proxy import forward_request


def create_admin_router(
    *,
    kernel_base_url: str | None = None,
    kernel_transport: httpx.AsyncBaseTransport | None = None,
) -> APIRouter:
    base_url = kernel_base_url or os.environ.get(
        "CQ_KERNEL_URL", "http://127.0.0.1:8001"
    )
    router = APIRouter()

    async def _kernel(request: Request, path: str) -> Response:
        headers, error = identity_guard(request)
        if error is not None:
            return error
        return await forward_request(
            request,
            base_url=base_url,
            path=path,
            transport=kernel_transport,
            headers=headers,
        )

    # ------------------------------------------------------------- 用户管理
    @router.get("/api/auth/users")
    @router.get("/api/kernel/auth/users", include_in_schema=False)
    async def list_auth_users(request: Request) -> Response:
        return await _kernel(request, "/auth/users")

    @router.post("/api/auth/users")
    @router.post("/api/kernel/auth/users", include_in_schema=False)
    async def create_auth_user(request: Request) -> Response:
        return await _kernel(request, "/auth/users")

    @router.patch("/api/auth/users/{username}")
    @router.patch(
        "/api/kernel/auth/users/{username}", include_in_schema=False
    )
    async def update_auth_user(request: Request, username: str) -> Response:
        return await _kernel(request, f"/auth/users/{username}")

    @router.delete("/api/auth/users/{username}")
    @router.delete(
        "/api/kernel/auth/users/{username}", include_in_schema=False
    )
    async def delete_auth_user(request: Request, username: str) -> Response:
        return await _kernel(request, f"/auth/users/{username}")

    @router.post("/api/auth/users/{username}/unlock-login")
    @router.post(
        "/api/kernel/auth/users/{username}/unlock-login",
        include_in_schema=False,
    )
    async def unlock_auth_user_login(request: Request, username: str) -> Response:
        return await _kernel(request, f"/auth/users/{username}/unlock-login")

    @router.delete("/api/auth/users/{username}/sessions")
    @router.delete(
        "/api/kernel/auth/users/{username}/sessions", include_in_schema=False
    )
    async def force_logout_auth_user(request: Request, username: str) -> Response:
        return await _kernel(request, f"/auth/users/{username}/sessions")

    # ------------------------------------------------------------- 租户治理
    @router.get("/api/tenants")
    @router.get("/api/kernel/tenants", include_in_schema=False)
    async def list_tenants(request: Request) -> Response:
        return await _kernel(request, "/tenants")

    @router.post("/api/tenants")
    @router.post("/api/kernel/tenants", include_in_schema=False)
    async def create_tenant(request: Request) -> Response:
        return await _kernel(request, "/tenants")

    @router.post("/api/tenants/{tenant_id}/suspend")
    @router.post(
        "/api/kernel/tenants/{tenant_id}/suspend", include_in_schema=False
    )
    async def suspend_tenant(request: Request, tenant_id: str) -> Response:
        return await _kernel(request, f"/tenants/{tenant_id}/suspend")

    @router.post("/api/tenants/{tenant_id}/resume")
    @router.post(
        "/api/kernel/tenants/{tenant_id}/resume", include_in_schema=False
    )
    async def resume_tenant(request: Request, tenant_id: str) -> Response:
        return await _kernel(request, f"/tenants/{tenant_id}/resume")

    @router.delete("/api/tenants/{tenant_id}")
    @router.delete("/api/kernel/tenants/{tenant_id}", include_in_schema=False)
    async def delete_tenant(request: Request, tenant_id: str) -> Response:
        return await _kernel(request, f"/tenants/{tenant_id}")

    @router.post("/api/tenants/{tenant_id}/admin")
    @router.post("/api/kernel/tenants/{tenant_id}/admin", include_in_schema=False)
    async def handover_tenant_admin(request: Request, tenant_id: str) -> Response:
        return await _kernel(request, f"/tenants/{tenant_id}/admin")

    # ------------------------------------------------------------- 组织/部门
    @router.get("/api/departments")
    @router.get("/api/kernel/departments", include_in_schema=False)
    async def list_departments(request: Request) -> Response:
        return await _kernel(request, "/departments")

    @router.post("/api/departments")
    @router.post("/api/kernel/departments", include_in_schema=False)
    async def create_department(request: Request) -> Response:
        return await _kernel(request, "/departments")

    @router.post("/api/departments/import")
    @router.post("/api/kernel/departments/import", include_in_schema=False)
    async def import_departments(request: Request) -> Response:
        return await _kernel(request, "/departments/import")

    @router.patch("/api/departments/{dept_id}")
    @router.patch("/api/kernel/departments/{dept_id}", include_in_schema=False)
    async def update_department(request: Request, dept_id: str) -> Response:
        return await _kernel(request, f"/departments/{dept_id}")

    @router.delete("/api/departments/{dept_id}")
    @router.delete("/api/kernel/departments/{dept_id}", include_in_schema=False)
    async def delete_department(request: Request, dept_id: str) -> Response:
        return await _kernel(request, f"/departments/{dept_id}")

    @router.get("/api/departments/{dept_id}/members")
    @router.get(
        "/api/kernel/departments/{dept_id}/members", include_in_schema=False
    )
    async def list_department_members(request: Request, dept_id: str) -> Response:
        return await _kernel(request, f"/departments/{dept_id}/members")

    @router.post("/api/departments/{dept_id}/members")
    @router.post(
        "/api/kernel/departments/{dept_id}/members", include_in_schema=False
    )
    async def add_department_member(request: Request, dept_id: str) -> Response:
        return await _kernel(request, f"/departments/{dept_id}/members")

    @router.delete("/api/departments/{dept_id}/members/{identifier}")
    @router.delete(
        "/api/kernel/departments/{dept_id}/members/{identifier}",
        include_in_schema=False,
    )
    async def remove_department_member(
        request: Request, dept_id: str, identifier: str,
    ) -> Response:
        return await _kernel(
            request, f"/departments/{dept_id}/members/{identifier}"
        )

    @router.post("/api/auth/users/{username}/department")
    @router.post(
        "/api/kernel/auth/users/{username}/department", include_in_schema=False
    )
    async def assign_department(request: Request, username: str) -> Response:
        return await _kernel(request, f"/auth/users/{username}/department")

    @router.put("/api/auth/users/{username}/departments")
    @router.put(
        "/api/kernel/auth/users/{username}/departments", include_in_schema=False
    )
    async def set_user_departments(request: Request, username: str) -> Response:
        return await _kernel(request, f"/auth/users/{username}/departments")

    @router.post("/api/auth/users/import")
    @router.post("/api/kernel/auth/users/import", include_in_schema=False)
    async def import_auth_users(request: Request) -> Response:
        return await _kernel(request, "/auth/users/import")

    # --------------------------------------------------------- 角色与权限（P2）
    @router.get("/api/authz/permissions")
    @router.get("/api/kernel/authz/permissions", include_in_schema=False)
    async def list_authz_permissions(request: Request) -> Response:
        return await _kernel(request, "/authz/permissions")

    @router.get("/api/authz/roles")
    @router.get("/api/kernel/authz/roles", include_in_schema=False)
    async def list_authz_roles(request: Request) -> Response:
        return await _kernel(request, "/authz/roles")

    @router.post("/api/authz/roles")
    @router.post("/api/kernel/authz/roles", include_in_schema=False)
    async def create_authz_role(request: Request) -> Response:
        return await _kernel(request, "/authz/roles")

    @router.patch("/api/authz/roles/{role_id}")
    @router.patch("/api/kernel/authz/roles/{role_id}", include_in_schema=False)
    async def update_authz_role(request: Request, role_id: str) -> Response:
        return await _kernel(request, f"/authz/roles/{role_id}")

    @router.delete("/api/authz/roles/{role_id}")
    @router.delete("/api/kernel/authz/roles/{role_id}", include_in_schema=False)
    async def delete_authz_role(request: Request, role_id: str) -> Response:
        return await _kernel(request, f"/authz/roles/{role_id}")

    @router.get("/api/authz/users/{username}/roles")
    @router.get(
        "/api/kernel/authz/users/{username}/roles", include_in_schema=False
    )
    async def get_user_roles(request: Request, username: str) -> Response:
        return await _kernel(request, f"/authz/users/{username}/roles")

    @router.put("/api/authz/users/{username}/roles")
    @router.put(
        "/api/kernel/authz/users/{username}/roles", include_in_schema=False
    )
    async def set_user_roles(request: Request, username: str) -> Response:
        return await _kernel(request, f"/authz/users/{username}/roles")

    @router.get("/api/authz/users/{username}/overview")
    @router.get(
        "/api/kernel/authz/users/{username}/overview", include_in_schema=False
    )
    async def get_user_overview(request: Request, username: str) -> Response:
        return await _kernel(request, f"/authz/users/{username}/overview")

    @router.get("/api/authz/resources/{resource_type}/{resource_id}/grants")
    @router.get(
        "/api/kernel/authz/resources/{resource_type}/{resource_id}/grants",
        include_in_schema=False,
    )
    async def get_resource_grants(
        request: Request, resource_type: str, resource_id: str,
    ) -> Response:
        return await _kernel(
            request, f"/authz/resources/{resource_type}/{resource_id}/grants"
        )

    # --------------------------------------------------------------- 审计日志
    @router.get("/api/audit/events")
    @router.get("/api/kernel/audit/events", include_in_schema=False)
    async def audit_events(request: Request) -> Response:
        return await _kernel(request, "/audit/events")

    @router.get("/api/audit/event-types")
    @router.get("/api/kernel/audit/event-types", include_in_schema=False)
    async def audit_event_types(request: Request) -> Response:
        return await _kernel(request, "/audit/event-types")

    @router.get("/api/audit/stream")
    @router.get("/api/kernel/audit/stream", include_in_schema=False)
    async def audit_stream(
        request: Request,
        session_id: str | None = None,
        employee_id: str | None = None,
        event_type: str | None = None,
        channel: str | None = None,
        actor: str | None = None,
        ts_from: str | None = None,
        text: str | None = None,
        replay: int = 50,
        interval: float = 1.0,
        once: bool = False,
    ) -> Response:
        """审计实时订阅（产品层直接流式输出，避免 BFF 转发缓冲 SSE）。"""
        headers, error = identity_guard(request)
        if error is not None:
            return error
        assert headers is not None
        from cangqing_product.runtime.audit import AuditQuery
        from cangqing_product.runtime.audit.stream import iter_audit_events
        from cangqing_product.runtime.storage.db import Database

        tenant = headers["x-cq-tenant-id"]
        role = headers["x-cq-role"]
        actor_name = headers["x-cq-user"]
        visible_user = None
        visible_actors = None
        db = Database(tenant_id=tenant)
        if role != "admin":
            from cangqing_product.runtime.auth import rbac

            visible_user, visible_actors = rbac.audit_visible_scope(
                tenant, actor_name, role, db=db,
            )
        query = AuditQuery(db, tenant_id=db.tenant_id)
        filters = dict(
            session_id=session_id,
            employee_id=employee_id,
            event_type=event_type,
            channel=channel,
            actor=actor,
            ts_from=ts_from,
            text=text,
            visible_user=visible_user,
            visible_actors=visible_actors,
        )
        last_event_id = (
            request.headers.get("last-event-id")
            or request.query_params.get("last_event_id")
            or ""
        )

        async def events():
            try:
                async for chunk in iter_audit_events(
                    query,
                    filters=filters,
                    replay=replay,
                    interval=interval,
                    last_event_id=last_event_id,
                    once=once,
                    is_disconnected=request.is_disconnected,
                ):
                    yield chunk
            finally:
                db.close()

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return router
