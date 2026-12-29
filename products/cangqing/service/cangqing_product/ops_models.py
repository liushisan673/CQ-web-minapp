"""运营端 · 模型管理接口（受控复用既有模型配置能力）。

前端只调用 ``/api/ops/models*``；本模块先校验运营会话（``cq_ops_session``）
与运营权限码（``ops.model.read`` / ``ops.model.manage``），再以受控内部身份
转发到既有 kernel 模型配置接口（``console_api`` 的 ``/models/*`` 实现），
复用厂商模板、模型发现/刷新、连通性测试、默认模型切换与 ``llm_provider``
配置表（凭证 AES-GCM 密文保存、接口只返回 ``api_key_set``，不回显明文）。

平台运营身份使用固定产品租户（``CQ_PRODUCT_TENANT``，默认 ``default``），
内部转发身份固定为租户管理员角色（``admin``），只在本进程内受控调用。
审计只记录方法/路径/状态与操作原因，不记录请求体（避免 API Key 落审计）。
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


def create_ops_models_router(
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
        target_id: str = "",
        body_override: bytes | None = None,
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
        if body_override is not None:
            body = body_override
        elif has_body:
            body = await request.body()
        else:
            body = None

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
            return JSONResponse({"detail": "内部能力服务暂不可用"}, status_code=502)

        response = Response(content=upstream.content, status_code=upstream.status_code)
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
                    target_type="ops_model",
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

    # ------------------------------------------------------------ 模板与发现
    @router.get("/api/ops/models/templates")
    async def list_model_templates(request: Request) -> Response:
        return await _forward(
            request,
            "GET",
            "/models/templates",
            permission="ops.model.read",
            action="ops.model.templates",
        )

    @router.post("/api/ops/models/discover")
    async def discover_models(request: Request) -> Response:
        return await _forward(
            request,
            "POST",
            "/models/discover",
            permission="ops.model.manage",
            action="ops.model.discover",
        )

    # ---------------------------------------------------------- 供应商 CRUD
    @router.get("/api/ops/models/providers")
    async def list_model_providers(request: Request) -> Response:
        return await _forward(
            request,
            "GET",
            "/models/providers",
            permission="ops.model.read",
            action="ops.model.provider_list",
        )

    @router.post("/api/ops/models/providers")
    async def create_model_provider(request: Request) -> Response:
        return await _forward(
            request,
            "POST",
            "/models/providers",
            permission="ops.model.manage",
            action="ops.model.provider_create",
        )

    @router.put("/api/ops/models/providers/{provider_id}")
    async def put_model_provider(request: Request, provider_id: str) -> Response:
        return await _forward(
            request,
            "PUT",
            f"/models/providers/{_quote(provider_id)}",
            permission="ops.model.manage",
            action="ops.model.provider_update",
            target_id=provider_id,
        )

    @router.patch("/api/ops/models/providers/{provider_id}")
    async def patch_model_provider(request: Request, provider_id: str) -> Response:
        # kernel 仅提供 PUT；PATCH 按 O6 契约映射为同语义更新。
        return await _forward(
            request,
            "PUT",
            f"/models/providers/{_quote(provider_id)}",
            permission="ops.model.manage",
            action="ops.model.provider_update",
            target_id=provider_id,
        )

    @router.delete("/api/ops/models/providers/{provider_id}")
    async def delete_model_provider(request: Request, provider_id: str) -> Response:
        return await _forward(
            request,
            "DELETE",
            f"/models/providers/{_quote(provider_id)}",
            permission="ops.model.manage",
            action="ops.model.provider_delete",
            target_id=provider_id,
        )

    @router.post("/api/ops/models/providers/{provider_id}/credentials")
    async def write_model_provider_credentials(
        request: Request, provider_id: str
    ) -> Response:
        """凭证只写接口：仅接受 api_key 字段转发为供应商更新，不回显明文。"""
        try:
            raw = await request.body()
            payload = json.loads(raw or b"{}")
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "请求体必须为 JSON"}, status_code=400)
        api_key = payload.get("api_key") if isinstance(payload, dict) else None
        if not isinstance(api_key, str) or not api_key.strip():
            return JSONResponse({"detail": "api_key 不能为空"}, status_code=400)
        return await _forward(
            request,
            "PUT",
            f"/models/providers/{_quote(provider_id)}",
            permission="ops.model.manage",
            action="ops.model.credentials_write",
            target_id=provider_id,
            body_override=json.dumps({"api_key": api_key.strip()}).encode("utf-8"),
        )

    @router.post("/api/ops/models/providers/{provider_id}/refresh")
    async def refresh_model_provider(request: Request, provider_id: str) -> Response:
        return await _forward(
            request,
            "POST",
            f"/models/providers/{_quote(provider_id)}/refresh",
            permission="ops.model.manage",
            action="ops.model.provider_refresh",
            target_id=provider_id,
        )

    @router.post("/api/ops/models/providers/{provider_id}/test")
    async def test_model_provider(request: Request, provider_id: str) -> Response:
        return await _forward(
            request,
            "POST",
            f"/models/providers/{_quote(provider_id)}/test",
            permission="ops.model.manage",
            action="ops.model.provider_test",
            target_id=provider_id,
        )

    @router.post("/api/ops/models/providers/{provider_id}/default")
    async def set_default_model(request: Request, provider_id: str) -> Response:
        return await _forward(
            request,
            "POST",
            f"/models/providers/{_quote(provider_id)}/default",
            permission="ops.model.manage",
            action="ops.model.set_default",
            target_id=provider_id,
        )

    return router
