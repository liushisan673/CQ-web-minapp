"""W4：模型、能力与员工包门面（docs/73 §4 W4）。

模型网关仍在 Core，苍擎只管理“可见模型/租户选择”，不复制模型调用逻辑；
员工包解析、license 席位、official 记忆与技能同步仍由 legacy kernel 持有。
本模块只搬入口：

- 模型 → legacy kernel ``/model/status``、``/models/*``；
- 能力目录 → legacy kernel ``/settings/web*`` 与员工能力卡
  ``PATCH /employees/{id}``；
- 员工包/场景包 → legacy kernel ``/employees*``（安装 = import、启停 =
  status、绑定能力 = capability）。

响应结构、状态码与错误体保持与旧入口一致。同时注册旧控制台路径
（``/api/kernel/*``）作为兼容别名，W6 迁移控制台时可直接切换上游。
"""

from __future__ import annotations

import os

import httpx
from fastapi import APIRouter, Request, Response

from cangqing_product.identity import gateway_actor
from cangqing_product.legacy_proxy import forward_request


def create_packs_router(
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

    # ------------------------------------------------------------ 员工包（kernel）
    @router.get("/api/employees")
    @router.get("/api/kernel/employees", include_in_schema=False)
    async def list_employees(request: Request) -> Response:
        return await _kernel(request, "/employees")

    @router.post("/api/employees")
    @router.post("/api/kernel/employees", include_in_schema=False)
    async def create_employee(request: Request) -> Response:
        return await _kernel(request, "/employees")

    @router.post("/api/employees/import")
    @router.post("/api/kernel/employees/import", include_in_schema=False)
    async def import_pack(request: Request) -> Response:
        return await _kernel(request, "/employees/import")

    @router.post("/api/employees/import-demo")
    @router.post("/api/kernel/employees/import-demo", include_in_schema=False)
    async def import_demo_pack(request: Request) -> Response:
        return await _kernel(request, "/employees/import-demo")

    @router.get("/api/employees/{employee_id}")
    @router.get("/api/kernel/employees/{employee_id}", include_in_schema=False)
    async def get_employee(request: Request, employee_id: str) -> Response:
        return await _kernel(request, f"/employees/{employee_id}")

    @router.patch("/api/employees/{employee_id}")
    @router.patch(
        "/api/kernel/employees/{employee_id}", include_in_schema=False
    )
    async def update_employee_capability(
        request: Request, employee_id: str
    ) -> Response:
        return await _kernel(request, f"/employees/{employee_id}")

    @router.put("/api/employees/{employee_id}/prompt")
    @router.put(
        "/api/kernel/employees/{employee_id}/prompt", include_in_schema=False
    )
    async def update_employee_prompt(
        request: Request, employee_id: str
    ) -> Response:
        return await _kernel(request, f"/employees/{employee_id}/prompt")

    @router.post("/api/employees/{employee_id}/status")
    @router.post(
        "/api/kernel/employees/{employee_id}/status", include_in_schema=False
    )
    async def update_employee_status(
        request: Request, employee_id: str
    ) -> Response:
        return await _kernel(request, f"/employees/{employee_id}/status")

    # --------------------------------------------------------------- 模型（kernel）
    @router.get("/api/model/status")
    @router.get("/api/kernel/model/status", include_in_schema=False)
    async def model_status(request: Request) -> Response:
        return await _kernel(request, "/model/status")

    @router.get("/api/models/templates")
    @router.get("/api/kernel/models/templates", include_in_schema=False)
    async def list_model_templates(request: Request) -> Response:
        return await _kernel(request, "/models/templates")

    @router.get("/api/models/providers")
    @router.get("/api/kernel/models/providers", include_in_schema=False)
    async def list_model_providers(request: Request) -> Response:
        return await _kernel(request, "/models/providers")

    @router.post("/api/models/discover")
    @router.post("/api/kernel/models/discover", include_in_schema=False)
    async def discover_models(request: Request) -> Response:
        return await _kernel(request, "/models/discover")

    @router.post("/api/models/providers")
    @router.post("/api/kernel/models/providers", include_in_schema=False)
    async def create_model_provider(request: Request) -> Response:
        return await _kernel(request, "/models/providers")

    @router.put("/api/models/providers/{provider_id}")
    @router.put(
        "/api/kernel/models/providers/{provider_id}", include_in_schema=False
    )
    async def update_model_provider(request: Request, provider_id: str) -> Response:
        return await _kernel(request, f"/models/providers/{provider_id}")

    @router.delete("/api/models/providers/{provider_id}")
    @router.delete(
        "/api/kernel/models/providers/{provider_id}", include_in_schema=False
    )
    async def delete_model_provider(request: Request, provider_id: str) -> Response:
        return await _kernel(request, f"/models/providers/{provider_id}")

    @router.post("/api/models/providers/{provider_id}/refresh")
    @router.post(
        "/api/kernel/models/providers/{provider_id}/refresh",
        include_in_schema=False,
    )
    async def refresh_model_provider(request: Request, provider_id: str) -> Response:
        return await _kernel(request, f"/models/providers/{provider_id}/refresh")

    @router.post("/api/models/providers/{provider_id}/test")
    @router.post(
        "/api/kernel/models/providers/{provider_id}/test",
        include_in_schema=False,
    )
    async def test_model_provider(request: Request, provider_id: str) -> Response:
        return await _kernel(request, f"/models/providers/{provider_id}/test")

    @router.post("/api/models/providers/{provider_id}/default")
    @router.post(
        "/api/kernel/models/providers/{provider_id}/default",
        include_in_schema=False,
    )
    async def set_default_model(request: Request, provider_id: str) -> Response:
        return await _kernel(request, f"/models/providers/{provider_id}/default")

    # ----------------------------------------------------- 能力目录：联网配置（kernel）
    @router.get("/api/settings/web")
    @router.get("/api/kernel/settings/web", include_in_schema=False)
    async def web_settings_get(request: Request) -> Response:
        return await _kernel(request, "/settings/web")

    @router.put("/api/settings/web")
    @router.put("/api/kernel/settings/web", include_in_schema=False)
    async def web_settings_set(request: Request) -> Response:
        return await _kernel(request, "/settings/web")

    @router.post("/api/settings/web/test")
    @router.post("/api/kernel/settings/web/test", include_in_schema=False)
    async def web_settings_test(request: Request) -> Response:
        return await _kernel(request, "/settings/web/test")

    return router
