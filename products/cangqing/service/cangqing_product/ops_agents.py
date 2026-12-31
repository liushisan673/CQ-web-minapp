"""运营端 · 内部智能体运营接口（复用苍擎员工/技能领域能力）。

前端只调用 ``/api/ops/agents*``；本模块先校验运营会话（``cq_ops_session``）
与运营权限码（``ops.agent.read`` / ``ops.agent.manage``），再以受控内部身份
转发到既有 kernel 组件（``console_api`` 的员工/技能实现），复用场景包上传
导入、提示词（official 区）修改、能力卡、上岗/下岗、技能 CRUD/启停/版本
回滚/测试/导入等标准逻辑，不复制第二套实现。

平台运营身份使用固定产品租户（``CQ_PRODUCT_TENANT``，默认 ``default``），
内部转发身份固定为租户管理员角色（``admin``），只在本进程内受控调用。
"""

from __future__ import annotations

import json
import os
from urllib.parse import quote, unquote

import httpx
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from cangqing_product.ops import (
    _audit,
    _current_session,
    _forbidden,
    _ops_db,
    _password_change_required,
    _role_permissions,
    _storage_unavailable,
)


def _quote(value: str) -> str:
    return quote(str(value), safe="")


def create_ops_agents_router(
    *,
    kernel_base_url: str | None = None,
    kernel_transport: httpx.AsyncBaseTransport | None = None,
    tenant_key: str | None = None,
) -> APIRouter:
    base_url = kernel_base_url or os.environ.get(
        "CQ_KERNEL_URL", "http://127.0.0.1:8001"
    )
    tenant = tenant_key or os.environ.get("CQ_PRODUCT_TENANT") or "default"
    router = APIRouter()

    def _require_ops(request: Request, permission: str):
        try:
            with _ops_db() as db:
                context, error = _current_session(db, request)
                if error is not None:
                    return None, error
                assert context is not None
                account = context["account"]
                if account["must_change_password"]:
                    return None, _password_change_required()
                _role_name, permissions = _role_permissions(db, account["role_id"])
                if permission not in permissions:
                    return None, _forbidden(f"缺少权限码：{permission}")
                return account, None
        except Exception:  # noqa: BLE001
            return None, _storage_unavailable()

    async def _forward(
        request: Request,
        method: str,
        upstream_path: str,
        *,
        permission: str,
        action: str,
        target_type: str = "ops_agent",
        target_id: str = "",
    ) -> Response:
        account, error = _require_ops(request, permission)
        if error is not None:
            return error
        assert account is not None

        headers: dict[str, str] = {
            "x-cq-user": account["username"],
            "x-cq-role": "admin",
            "x-cq-tenant-id": tenant,
        }
        if request.headers.get("idempotency-key"):
            headers["idempotency-key"] = str(request.headers["idempotency-key"])
        has_body = method not in ("GET", "HEAD", "OPTIONS")
        if has_body:
            content_type = request.headers.get("content-type")
            if content_type:
                headers["content-type"] = content_type
        body = await request.body() if has_body else None

        try:
            async with httpx.AsyncClient(
                base_url=base_url.rstrip("/"),
                transport=kernel_transport,
                timeout=60.0,
                trust_env=False,
            ) as client:
                upstream = await client.request(
                    method,
                    upstream_path,
                    params=request.query_params,
                    headers=headers,
                    content=body,
                )
        except httpx.HTTPError:
            return JSONResponse(
                {"detail": "内部能力服务暂不可用"}, status_code=502
            )

        response = Response(
            content=upstream.content, status_code=upstream.status_code
        )
        for header_name in ("content-type", "content-disposition", "cache-control"):
            header_value = upstream.headers.get(header_name)
            if header_value:
                response.headers[header_name] = header_value

        ok = upstream.status_code < 400
        try:
            with _ops_db() as db:
                _audit(
                    db,
                    request,
                    account_id=account["account_id"],
                    account_name=account["username"],
                    action=action,
                    target_type=target_type,
                    target_id=target_id,
                    after={
                        "method": method,
                        "path": upstream_path,
                        "status": upstream.status_code,
                    },
                    reason=unquote(str(request.headers.get("x-ops-reason", "")))[:500],
                    result="success" if ok else "failed",
                    error_summary="" if ok else f"http_{upstream.status_code}",
                )
        except Exception:  # noqa: BLE001 - 审计失败不阻断已返回的真实上游结果
            pass
        return response

    # O5：知识场景只读智能体清单，使用知识权限，不要求拥有智能体配置权限。
    @router.get("/api/ops/knowledge/agents")
    async def list_knowledge_agents(request: Request) -> Response:
        return await _forward(
            request,
            "GET",
            "/employees",
            permission="ops.knowledge.read",
            action="ops.knowledge.agent_list",
            target_type="ops_knowledge",
        )

    # ------------------------------------------------------- 智能体（员工）
    @router.get("/api/ops/agents")
    async def list_agents(request: Request) -> Response:
        return await _forward(
            request,
            "GET",
            "/employees",
            permission="ops.agent.read",
            action="ops.agent.list",
            target_type="ops_agent",
        )

    @router.post("/api/ops/agents")
    async def create_agent(request: Request) -> Response:
        return await _forward(
            request,
            "POST",
            "/employees",
            permission="ops.agent.manage",
            action="ops.agent.create",
            target_type="ops_agent",
        )

    @router.post("/api/ops/agents/import")
    async def import_agent(request: Request) -> Response:
        return await _forward(
            request,
            "POST",
            "/employees/import",
            permission="ops.agent.manage",
            action="ops.agent.import_pack",
            target_type="ops_agent",
        )

    @router.post("/api/ops/agents/import-demo")
    async def import_demo_agent(request: Request) -> Response:
        return await _forward(
            request,
            "POST",
            "/employees/import-demo",
            permission="ops.agent.manage",
            action="ops.agent.import_demo",
            target_type="ops_agent",
        )

    @router.get("/api/ops/agents/{employee_id}/knowledge-sources")
    async def get_agent_knowledge_sources(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "GET",
            f"/knowledge/sources?employee_id={_quote(employee_id)}",
            permission="ops.agent.read",
            action="ops.agent.knowledge_sources",
            target_id=employee_id,
        )

    @router.get("/api/ops/agents/{employee_id}/knowledge-overview")
    async def get_agent_knowledge_overview(request: Request, employee_id: str) -> Response:
        folders_response = await _forward(
            request,
            "GET",
            f"/knowledge/folders?employee_id={_quote(employee_id)}",
            permission="ops.knowledge.read",
            action="ops.knowledge.agent_knowledge_folders",
            target_id=employee_id,
        )
        if folders_response.status_code >= 400:
            return folders_response
        documents_response = await _forward(
            request,
            "GET",
            f"/knowledge/documents?employee_id={_quote(employee_id)}&page=1&page_size=100",
            permission="ops.knowledge.read",
            action="ops.knowledge.agent_knowledge_documents",
            target_id=employee_id,
        )
        if documents_response.status_code >= 400:
            return documents_response
        try:
            return JSONResponse({
                "folders": json.loads(folders_response.body or b"{}"),
                "documents": json.loads(documents_response.body or b"{}"),
            })
        except (ValueError, TypeError):
            return JSONResponse({"detail": "知识库响应格式异常"}, status_code=502)

    @router.get("/api/ops/agents/{employee_id}")
    async def get_agent(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "GET",
            f"/employees/{_quote(employee_id)}",
            permission="ops.agent.read",
            action="ops.agent.detail",
            target_id=employee_id,
        )

    @router.patch("/api/ops/agents/{employee_id}")
    async def update_agent_capability(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "PATCH",
            f"/employees/{_quote(employee_id)}",
            permission="ops.agent.manage",
            action="ops.agent.capability_update",
            target_id=employee_id,
        )

    @router.put("/api/ops/agents/{employee_id}/prompt")
    async def update_agent_prompt(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "PUT",
            f"/employees/{_quote(employee_id)}/prompt",
            permission="ops.agent.manage",
            action="ops.agent.prompt_update",
            target_id=employee_id,
        )

    @router.post("/api/ops/agents/{employee_id}/status")
    async def update_agent_status(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/status",
            permission="ops.agent.manage",
            action="ops.agent.status_update",
            target_id=employee_id,
        )

    # ------------------------------------------------------------ 技能配置
    @router.get("/api/ops/agents/{employee_id}/skills")
    async def list_skills(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "GET",
            f"/employees/{_quote(employee_id)}/skills",
            permission="ops.agent.read",
            action="ops.agent.skill_list",
            target_id=employee_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills")
    async def create_skill(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills",
            permission="ops.agent.manage",
            action="ops.agent.skill_create",
            target_id=employee_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/import")
    async def import_skills(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/import",
            permission="ops.agent.manage",
            action="ops.agent.skill_import",
            target_id=employee_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/install-office")
    async def install_office_skill(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/install-office",
            permission="ops.agent.manage",
            action="ops.agent.skill_install_office",
            target_id=employee_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/generate")
    async def generate_skill(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/generate",
            permission="ops.agent.manage",
            action="ops.agent.skill_generate",
            target_id=employee_id,
        )

    @router.get("/api/ops/agents/{employee_id}/skills/generations")
    async def list_skill_generations(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "GET",
            f"/employees/{_quote(employee_id)}/skills/generations",
            permission="ops.agent.read",
            action="ops.agent.skill_generations",
            target_id=employee_id,
        )

    @router.post(
        "/api/ops/agents/{employee_id}/skills/generations/{generation_id}/approve"
    )
    async def approve_skill_generation(
        request: Request, employee_id: str, generation_id: str
    ) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/generations/{_quote(generation_id)}/approve",
            permission="ops.agent.manage",
            action="ops.agent.skill_generation_approve",
            target_id=employee_id,
        )

    @router.post(
        "/api/ops/agents/{employee_id}/skills/generations/{generation_id}/reject"
    )
    async def reject_skill_generation(
        request: Request, employee_id: str, generation_id: str
    ) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/generations/{_quote(generation_id)}/reject",
            permission="ops.agent.manage",
            action="ops.agent.skill_generation_reject",
            target_id=employee_id,
        )

    @router.put("/api/ops/agents/{employee_id}/skills/{skill_id}")
    async def update_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "PUT",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}",
            permission="ops.agent.manage",
            action="ops.agent.skill_update",
            target_id=skill_id,
        )

    @router.delete("/api/ops/agents/{employee_id}/skills/{skill_id}")
    async def delete_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "DELETE",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}",
            permission="ops.agent.manage",
            action="ops.agent.skill_delete",
            target_id=skill_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/{skill_id}/enable")
    async def enable_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/enable",
            permission="ops.agent.manage",
            action="ops.agent.skill_enable",
            target_id=skill_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/{skill_id}/disable")
    async def disable_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/disable",
            permission="ops.agent.manage",
            action="ops.agent.skill_disable",
            target_id=skill_id,
        )

    @router.get("/api/ops/agents/{employee_id}/skills/{skill_id}/revisions")
    async def skill_revisions(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "GET",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/revisions",
            permission="ops.agent.read",
            action="ops.agent.skill_revisions",
            target_id=skill_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/{skill_id}/rollback")
    async def rollback_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/rollback",
            permission="ops.agent.manage",
            action="ops.agent.skill_rollback",
            target_id=skill_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/{skill_id}/test")
    async def test_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/test",
            permission="ops.agent.manage",
            action="ops.agent.skill_test",
            target_id=skill_id,
        )

    @router.get("/api/ops/agents/{employee_id}/skills/{skill_id}/test-runs")
    async def skill_test_runs(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "GET",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/test-runs",
            permission="ops.agent.read",
            action="ops.agent.skill_test_runs",
            target_id=skill_id,
        )

    @router.get("/api/ops/agents/{employee_id}/skills/{skill_id}/dependencies")
    async def skill_dependencies(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "GET",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/dependencies",
            permission="ops.agent.read",
            action="ops.agent.skill_dependencies",
            target_id=skill_id,
        )

    @router.put("/api/ops/agents/{employee_id}/skills/{skill_id}/dependencies")
    async def update_skill_dependencies(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "PUT",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/dependencies",
            permission="ops.agent.manage",
            action="ops.agent.skill_dependencies_update",
            target_id=skill_id,
        )

    @router.get("/api/ops/agents/{employee_id}/skills/{skill_id}/overrides")
    async def skill_overrides(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "GET",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/overrides",
            permission="ops.agent.read",
            action="ops.agent.skill_overrides",
            target_id=skill_id,
        )

    @router.put("/api/ops/agents/{employee_id}/skills/{skill_id}/overrides")
    async def update_skill_overrides(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "PUT",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/overrides",
            permission="ops.agent.manage",
            action="ops.agent.skill_override_set",
            target_id=skill_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/{skill_id}/install")
    async def install_skill_dependencies(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/install",
            permission="ops.agent.manage",
            action="ops.agent.skill_install",
            target_id=skill_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/{skill_id}/publish")
    async def publish_skill(
        request: Request, employee_id: str, skill_id: str
    ) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/{_quote(skill_id)}/publish",
            permission="ops.agent.manage",
            action="ops.agent.skill_publish",
            target_id=skill_id,
        )

    @router.post("/api/ops/agents/{employee_id}/skills/market/install")
    async def install_market_skill(request: Request, employee_id: str) -> Response:
        return await _forward(
            request,
            "POST",
            f"/employees/{_quote(employee_id)}/skills/market/install",
            permission="ops.agent.manage",
            action="ops.agent.skill_market_install",
            target_id=employee_id,
        )

    @router.get("/api/ops/skills/market")
    async def skills_market(request: Request) -> Response:
        return await _forward(
            request,
            "GET",
            "/skills/market",
            permission="ops.agent.read",
            action="ops.agent.skill_market_list",
            target_type="ops_skill",
        )

    return router
