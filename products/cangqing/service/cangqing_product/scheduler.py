"""W5：调度任务门面（docs/73 §4 W5）。

调度任务存储、cron 解析与执行租约仍由 legacy kernel 持有；产品服务只搬
控制台入口，响应结构、状态码与错误体保持与旧入口一致：

- ``GET|POST /schedules``
- ``PATCH|DELETE /schedules/{id}``
- ``POST /schedules/{id}/run``（立即触发）
- ``GET /schedules/{id}/runs``

同时注册旧控制台路径（``/api/kernel/schedules*``）作为兼容别名。管理写操作
的角色闸门由产品服务 ``identity_guard`` 复刻网关行为，审计留痕仍由 legacy
kernel 完成。
"""

from __future__ import annotations

import os

import httpx
from fastapi import APIRouter, Request, Response

from cangqing_product.identity import identity_guard
from cangqing_product.legacy_proxy import forward_request


def create_scheduler_router(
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

    @router.get("/api/schedules")
    @router.get("/api/kernel/schedules", include_in_schema=False)
    async def list_schedules(request: Request) -> Response:
        return await _kernel(request, "/schedules")

    @router.post("/api/schedules")
    @router.post("/api/kernel/schedules", include_in_schema=False)
    async def create_schedule(request: Request) -> Response:
        return await _kernel(request, "/schedules")

    @router.patch("/api/schedules/{schedule_id}")
    @router.patch(
        "/api/kernel/schedules/{schedule_id}", include_in_schema=False
    )
    async def update_schedule(request: Request, schedule_id: str) -> Response:
        return await _kernel(request, f"/schedules/{schedule_id}")

    @router.delete("/api/schedules/{schedule_id}")
    @router.delete(
        "/api/kernel/schedules/{schedule_id}", include_in_schema=False
    )
    async def delete_schedule(request: Request, schedule_id: str) -> Response:
        return await _kernel(request, f"/schedules/{schedule_id}")

    @router.post("/api/schedules/{schedule_id}/run")
    @router.post(
        "/api/kernel/schedules/{schedule_id}/run", include_in_schema=False
    )
    async def run_schedule(request: Request, schedule_id: str) -> Response:
        return await _kernel(request, f"/schedules/{schedule_id}/run")

    @router.get("/api/schedules/{schedule_id}/runs")
    @router.get(
        "/api/kernel/schedules/{schedule_id}/runs", include_in_schema=False
    )
    async def list_schedule_runs(request: Request, schedule_id: str) -> Response:
        return await _kernel(request, f"/schedules/{schedule_id}/runs")

    return router
