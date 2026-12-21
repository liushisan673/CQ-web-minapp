"""W3：技能与知识门面（docs/73 §4 W3）。

技能货架、员工技能 CRUD/启停/版本/回滚/测试/依赖/覆盖、技能安装/导入/生成
草稿与审批仍由 legacy kernel 的 ``SkillStore`` 持有；技能执行短期仍走 legacy
沙箱（``/sandbox/execute``）。本模块只搬入口：

- 技能 → legacy kernel ``/employees/{id}/skills*``、``/skills/market*``；
- 技能执行 → legacy 沙箱 ``/sandbox/execute``（长期是否抽独立 Sandbox
  Service 需单独设计，不在本任务包内静默决定）；
- 知识 → legacy kernel ``/knowledge/*``，检索不直连向量库。

响应结构、状态码与错误体保持与旧入口一致。同时注册旧控制台路径
（``/api/kernel/*``）作为兼容别名，W6 迁移控制台时可直接切换上游。
"""

from __future__ import annotations

import os

import httpx
from fastapi import APIRouter, Request, Response

from cangqing_product.identity import gateway_actor
from cangqing_product.legacy_proxy import forward_request


def create_skills_router(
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

    # ------------------------------------------------------- 员工技能（kernel）
    @router.get("/api/employees/{employee_id}/skills")
    @router.get(
        "/api/kernel/employees/{employee_id}/skills", include_in_schema=False
    )
    async def list_employee_skills(request: Request, employee_id: str) -> Response:
        return await _kernel(request, f"/employees/{employee_id}/skills")

    @router.post("/api/employees/{employee_id}/skills")
    @router.post(
        "/api/kernel/employees/{employee_id}/skills", include_in_schema=False
    )
    async def create_employee_skill(request: Request, employee_id: str) -> Response:
        return await _kernel(request, f"/employees/{employee_id}/skills")

    @router.put("/api/employees/{employee_id}/skills/{skill_id}")
    @router.put(
        "/api/kernel/employees/{employee_id}/skills/{skill_id}",
        include_in_schema=False,
    )
    async def update_employee_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _kernel(request, f"/employees/{employee_id}/skills/{skill_id}")

    @router.delete("/api/employees/{employee_id}/skills/{skill_id}")
    @router.delete(
        "/api/kernel/employees/{employee_id}/skills/{skill_id}",
        include_in_schema=False,
    )
    async def delete_employee_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _kernel(request, f"/employees/{employee_id}/skills/{skill_id}")

    @router.post("/api/employees/{employee_id}/skills/{skill_id}/enable")
    @router.post(
        "/api/kernel/employees/{employee_id}/skills/{skill_id}/enable",
        include_in_schema=False,
    )
    async def enable_employee_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _kernel(
            request, f"/employees/{employee_id}/skills/{skill_id}/enable"
        )

    @router.post("/api/employees/{employee_id}/skills/{skill_id}/disable")
    @router.post(
        "/api/kernel/employees/{employee_id}/skills/{skill_id}/disable",
        include_in_schema=False,
    )
    async def disable_employee_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _kernel(
            request, f"/employees/{employee_id}/skills/{skill_id}/disable"
        )

    @router.get("/api/employees/{employee_id}/skills/{skill_id}/revisions")
    @router.get(
        "/api/kernel/employees/{employee_id}/skills/{skill_id}/revisions",
        include_in_schema=False,
    )
    async def skill_revisions(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _kernel(
            request, f"/employees/{employee_id}/skills/{skill_id}/revisions"
        )

    @router.post("/api/employees/{employee_id}/skills/{skill_id}/rollback")
    @router.post(
        "/api/kernel/employees/{employee_id}/skills/{skill_id}/rollback",
        include_in_schema=False,
    )
    async def rollback_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _kernel(
            request, f"/employees/{employee_id}/skills/{skill_id}/rollback"
        )

    @router.post("/api/employees/{employee_id}/skills/{skill_id}/test")
    @router.post(
        "/api/kernel/employees/{employee_id}/skills/{skill_id}/test",
        include_in_schema=False,
    )
    async def test_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _kernel(
            request, f"/employees/{employee_id}/skills/{skill_id}/test"
        )

    @router.get("/api/employees/{employee_id}/skills/{skill_id}/test-runs")
    @router.get(
        "/api/kernel/employees/{employee_id}/skills/{skill_id}/test-runs",
        include_in_schema=False,
    )
    async def skill_test_runs(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _kernel(
            request, f"/employees/{employee_id}/skills/{skill_id}/test-runs"
        )

    @router.post("/api/employees/{employee_id}/skills/{skill_id}/install")
    @router.post(
        "/api/kernel/employees/{employee_id}/skills/{skill_id}/install",
        include_in_schema=False,
    )
    async def skill_install_deps(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _kernel(
            request, f"/employees/{employee_id}/skills/{skill_id}/install"
        )

    @router.get("/api/employees/{employee_id}/skills/{skill_id}/runs")
    @router.get(
        "/api/kernel/employees/{employee_id}/skills/{skill_id}/runs",
        include_in_schema=False,
    )
    async def skill_runs(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _kernel(
            request, f"/employees/{employee_id}/skills/{skill_id}/runs"
        )

    @router.get("/api/employees/{employee_id}/skills/{skill_id}/overrides")
    @router.get(
        "/api/kernel/employees/{employee_id}/skills/{skill_id}/overrides",
        include_in_schema=False,
    )
    async def skill_overrides(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _kernel(
            request, f"/employees/{employee_id}/skills/{skill_id}/overrides"
        )

    @router.put("/api/employees/{employee_id}/skills/{skill_id}/overrides")
    @router.put(
        "/api/kernel/employees/{employee_id}/skills/{skill_id}/overrides",
        include_in_schema=False,
    )
    async def set_skill_overrides(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _kernel(
            request, f"/employees/{employee_id}/skills/{skill_id}/overrides"
        )

    @router.get("/api/employees/{employee_id}/skills/{skill_id}/dependencies")
    @router.get(
        "/api/kernel/employees/{employee_id}/skills/{skill_id}/dependencies",
        include_in_schema=False,
    )
    async def skill_dependencies(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _kernel(
            request, f"/employees/{employee_id}/skills/{skill_id}/dependencies"
        )

    @router.put("/api/employees/{employee_id}/skills/{skill_id}/dependencies")
    @router.put(
        "/api/kernel/employees/{employee_id}/skills/{skill_id}/dependencies",
        include_in_schema=False,
    )
    async def set_skill_dependencies(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _kernel(
            request, f"/employees/{employee_id}/skills/{skill_id}/dependencies"
        )

    @router.post("/api/employees/{employee_id}/skills/{skill_id}/publish")
    @router.post(
        "/api/kernel/employees/{employee_id}/skills/{skill_id}/publish",
        include_in_schema=False,
    )
    async def publish_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _kernel(
            request, f"/employees/{employee_id}/skills/{skill_id}/publish"
        )

    # --------------------------------------- 安装 / 导入 / 生成草稿（kernel）
    @router.post("/api/employees/{employee_id}/skills/market/install")
    @router.post(
        "/api/kernel/employees/{employee_id}/skills/market/install",
        include_in_schema=False,
    )
    async def install_skill_from_market(
        request: Request, employee_id: str
    ) -> Response:
        return await _kernel(
            request, f"/employees/{employee_id}/skills/market/install"
        )

    @router.post("/api/employees/{employee_id}/skills/install-office")
    @router.post(
        "/api/kernel/employees/{employee_id}/skills/install-office",
        include_in_schema=False,
    )
    async def install_office_skills(request: Request, employee_id: str) -> Response:
        return await _kernel(
            request, f"/employees/{employee_id}/skills/install-office"
        )

    @router.post("/api/employees/{employee_id}/skills/import")
    @router.post(
        "/api/kernel/employees/{employee_id}/skills/import",
        include_in_schema=False,
    )
    async def import_skills(request: Request, employee_id: str) -> Response:
        return await _kernel(request, f"/employees/{employee_id}/skills/import")

    @router.post("/api/employees/{employee_id}/skills/generate")
    @router.post(
        "/api/kernel/employees/{employee_id}/skills/generate",
        include_in_schema=False,
    )
    async def generate_skill(request: Request, employee_id: str) -> Response:
        return await _kernel(request, f"/employees/{employee_id}/skills/generate")

    @router.get("/api/employees/{employee_id}/skills/generations")
    @router.get(
        "/api/kernel/employees/{employee_id}/skills/generations",
        include_in_schema=False,
    )
    async def list_skill_generations(request: Request, employee_id: str) -> Response:
        return await _kernel(
            request, f"/employees/{employee_id}/skills/generations"
        )

    @router.post(
        "/api/employees/{employee_id}/skills/generations/{generation_id}/approve"
    )
    @router.post(
        "/api/kernel/employees/{employee_id}/skills/generations/{generation_id}/approve",
        include_in_schema=False,
    )
    async def approve_skill_generation(
        request: Request, employee_id: str, generation_id: str
    ) -> Response:
        return await _kernel(
            request,
            f"/employees/{employee_id}/skills/generations/{generation_id}/approve",
        )

    @router.post(
        "/api/employees/{employee_id}/skills/generations/{generation_id}/reject"
    )
    @router.post(
        "/api/kernel/employees/{employee_id}/skills/generations/{generation_id}/reject",
        include_in_schema=False,
    )
    async def reject_skill_generation(
        request: Request, employee_id: str, generation_id: str
    ) -> Response:
        return await _kernel(
            request,
            f"/employees/{employee_id}/skills/generations/{generation_id}/reject",
        )

    # ---------------------------------------------------------- 技能货架（kernel）
    @router.get("/api/skills/market")
    @router.get("/api/kernel/skills/market", include_in_schema=False)
    async def list_skill_market(request: Request) -> Response:
        return await _kernel(request, "/skills/market")

    @router.post("/api/skills/market/{market_id}/verify")
    @router.post(
        "/api/kernel/skills/market/{market_id}/verify", include_in_schema=False
    )
    async def verify_skill_market(request: Request, market_id: str) -> Response:
        return await _kernel(request, f"/skills/market/{market_id}/verify")

    @router.post("/api/skills/market/{market_id}/approve")
    @router.post(
        "/api/kernel/skills/market/{market_id}/approve", include_in_schema=False
    )
    async def approve_skill_market(request: Request, market_id: str) -> Response:
        return await _kernel(request, f"/skills/market/{market_id}/approve")

    # ------------------------------------------------------- 技能执行（沙箱）
    @router.post("/api/sandbox/execute")
    @router.post("/api/kernel/sandbox/execute", include_in_schema=False)
    async def execute_sandbox(request: Request) -> Response:
        return await _kernel(request, "/sandbox/execute")

    return router
