"""W1：项目/团队读取门面（docs/73 §4 W1）。

只迁 ChatPage 依赖的读取面：项目列表、详情、成员、团队配置。写操作、会话、
文件、团队运行留在 legacy，按 W2/W3 再迁。转发时注入网关身份头，项目 ACL
与租户隔离仍由 legacy kernel 统一裁决。
"""

from __future__ import annotations

import os

import httpx
from fastapi import APIRouter, Request, Response

from cangqing_product.identity import gateway_actor
from cangqing_product.legacy_proxy import forward_request


def create_projects_router(
    *,
    kernel_base_url: str | None = None,
    kernel_transport: httpx.AsyncBaseTransport | None = None,
) -> APIRouter:
    base_url = kernel_base_url or os.environ.get(
        "CQ_KERNEL_URL", "http://127.0.0.1:8001"
    )
    router = APIRouter()

    def _identity_headers(request: Request) -> dict[str, str]:
        actor, role, tenant = gateway_actor(request)
        return {
            "x-cq-user": actor,
            "x-cq-role": role,
            "x-cq-tenant-id": tenant,
        }

    async def _forward(request: Request, path: str) -> Response:
        return await forward_request(
            request,
            base_url=base_url,
            path=path,
            transport=kernel_transport,
            headers=_identity_headers(request),
        )

    @router.get("/api/projects")
    async def list_projects(request: Request) -> Response:
        return await _forward(request, "/projects")

    @router.get("/api/projects/{project_id}")
    async def get_project(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}")

    @router.get("/api/projects/{project_id}/members")
    async def list_project_members(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/members")

    @router.get("/api/projects/{project_id}/team")
    async def get_project_team(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/team")

    return router
