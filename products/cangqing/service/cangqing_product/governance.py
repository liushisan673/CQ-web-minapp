"""G4 治理中心 BFF 门面：转发 ``/api/governance/*`` 到 kernel 组件。

控制台通过网关同源访问 ``/api/*``；本路由保持身份头透传，并为旧控制台
路径保留 ``/api/kernel/governance/*`` 兼容别名。
"""

from __future__ import annotations

import os

import httpx
from fastapi import APIRouter, Request, Response

from cangqing_product.identity import gateway_actor
from cangqing_product.legacy_proxy import forward_request


def create_governance_router(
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

    async def _kernel(request: Request, path: str) -> Response:
        return await forward_request(
            request,
            base_url=base_url,
            path=path,
            transport=kernel_transport,
            headers=_identity_headers(request),
        )

    @router.api_route("/api/governance/{rest:path}", methods=["GET", "POST", "PUT", "DELETE"])
    async def governance_proxy(request: Request, rest: str) -> Response:
        return await _kernel(request, f"/governance/{rest}")

    @router.api_route(
        "/api/kernel/governance/{rest:path}",
        methods=["GET", "POST", "PUT", "DELETE"],
        include_in_schema=False,
    )
    async def governance_legacy_proxy(request: Request, rest: str) -> Response:
        return await _kernel(request, f"/governance/{rest}")

    return router
