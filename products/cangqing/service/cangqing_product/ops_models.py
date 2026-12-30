"""W6/O6 · 运营端模型管理接口（受控复用既有模型配置能力）。

前端只调用 ``/api/ops/models*``；本模块先校验运营会话（``cq_ops_session``）
与运营权限码（``ops.model.read`` / ``ops.model.manage``），再以受控内部身份
转发到既有 kernel 模型配置接口（``console_api`` 的 ``/models/*`` 实现），
复用厂商模板、模型发现/刷新、连通性测试、默认模型切换与 ``llm_provider``
配置表（凭证 AES-GCM 密文保存、接口只返回 ``api_key_set``，不回显明文）。

补充（O6 收尾）：
- ``GET /api/ops/models`` 模型清单（按 llm_provider 聚合，含 disabled_models 启停
  状态与默认标记）；
- ``PATCH /api/ops/models/{provider_id}/{model}`` 模型启停；
- ``POST /api/ops/models/{provider_id}/{model}/default`` 单模型设为默认；
- 写操作权限 + 原因（X-Ops-Reason）+ 必要时一次性 reauth + Idempotency-Key 幂等
  + ops_audit_log；被价格版本/员工配置引用的供应商不可误删；
- 凭证/API Key 只写不回显：审计只记录方法/路径/状态与字段标记，不记录请求体；
  响应只透传上游脱敏结果（不新增任何密钥回显）。
"""

from __future__ import annotations

import json
import os
from typing import Any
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
from cangqing_product.ops_write import (
    audit,
    error_response,
    idem_get,
    idem_key,
    idem_put,
    json_load,
    read_json,
    write_guard,
)


def _quote(value: str) -> str:
    return quote(str(value), safe="")


def _require_read(account_context: tuple[Any, Any], permission: str):  # type: ignore[no-untyped-def]
    pass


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

    def _require_read_ops(request: Request, permission: str):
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
        mutating: bool = False,
        reauth: bool = False,
        require_reason: bool = False,
        idem_action: str = "",
        audit_extra: dict[str, Any] | None = None,
    ) -> Response:
        context: dict[str, Any] | None = None
        reason = ""
        idem = ""
        if mutating or require_reason:
            with _ops_db() as db:
                context, reason, error = write_guard(
                    db, request, permission,
                    reauth=reauth, require_reason=require_reason,
                    require_idem=mutating,
                )
                if error is not None:
                    return error
                assert context is not None
                if mutating:
                    idem = idem_key(request)
                    cached = idem_get(db, idem, idem_action or action, target_id or "model")
                    if cached is not None:
                        return JSONResponse(cached)
        else:
            account, error = _require_read_ops(request, permission)
            if error is not None:
                return error
            assert account is not None
            context = {"account": account, "session_id": ""}
            reason = unquote(str(request.headers.get("x-ops-reason", "")))[:500]

        account = context["account"]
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
                after_extra: dict[str, Any] = {
                    "method": method,
                    "path": upstream_path,
                    "status": upstream.status_code,
                }
                if audit_extra:
                    after_extra.update(audit_extra)
                audit(
                    db, request, context,
                    action=action, target_type="ops_model", target_id=target_id,
                    reason=reason, after=after_extra,
                    result="success" if ok else "failed",
                    error_summary="" if ok else f"http_{upstream.status_code}",
                )
                if mutating and ok and idem:
                    try:
                        parsed = upstream.json()
                    except Exception:  # noqa: BLE001
                        parsed = {"detail": "ok"}
                    if isinstance(parsed, dict):
                        idem_put(db, idem, idem_action or action, target_id or "model", parsed)
        except Exception:  # noqa: BLE001 - 审计失败不阻断已返回的真实上游结果
            pass
        return response

    async def _body_dict(request: Request) -> dict[str, Any]:
        try:
            raw = await request.body()
            parsed = json.loads(raw or b"{}")
            return parsed if isinstance(parsed, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def _model_store():  # type: ignore[no-untyped-def]
        from cangqing_product.runtime.kernel.llm.model_store import ModelConfigStore
        from cangqing_product.runtime.storage.db import Database

        db = Database(tenant_id=tenant)
        return db, ModelConfigStore(db, tenant_id=tenant)

    def _provider_references(provider_id: str) -> list[str]:
        """引用保护：被价格版本模型倍率或员工配置引用的供应商/模型不可误删。"""
        refs: list[str] = []
        try:
            db, _store = _model_store()
        except Exception:  # noqa: BLE001
            return refs
        try:
            rows = db.query(
                "SELECT models_json, default_model FROM llm_provider WHERE id = ? AND tenant_id = ? LIMIT 1",
                (provider_id, tenant),
            )
            if not rows:
                return refs
            models = json_load(rows[0][0], []) or []
            if rows[0][1]:
                models = [*models, str(rows[0][1])]
            model_names = [str(item) for item in models if str(item or "").strip()]
            if not model_names:
                return refs
            try:
                pricing_rows = db.query("SELECT DISTINCT model_name FROM model_pricing")
                pricing = {str(r[0]) for r in pricing_rows}
                for name in model_names:
                    if name in pricing:
                        refs.append(f"pricing_version:{name}")
            except Exception:  # noqa: BLE001
                pass
            try:
                employee_rows = db.query(
                    "SELECT id, config FROM employee WHERE tenant_id = ?", (tenant,)
                )
                for emp_id, config in employee_rows:
                    text = str(config or "")
                    if not text:
                        continue
                    for name in model_names:
                        if name and name in text:
                            refs.append(f"employee:{emp_id}:{name}")
                            break
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass
        finally:
            try:
                db.close()
            except Exception:  # noqa: BLE001
                pass
        return sorted(set(refs))

    # ------------------------------------------------------------ 模板与发现
    @router.get("/api/ops/models/templates")
    async def list_model_templates(request: Request) -> Response:
        return await _forward(
            request, "GET", "/models/templates",
            permission="ops.model.read", action="ops.model.templates",
        )

    @router.post("/api/ops/models/discover")
    async def discover_models(request: Request) -> Response:
        return await _forward(
            request, "POST", "/models/discover",
            permission="ops.model.manage", action="ops.model.discover",
        )

    # ---------------------------------------------------------- 供应商 CRUD
    @router.get("/api/ops/models/providers")
    async def list_model_providers(request: Request) -> Response:
        return await _forward(
            request, "GET", "/models/providers",
            permission="ops.model.read", action="ops.model.provider_list",
        )

    @router.post("/api/ops/models/providers")
    async def create_model_provider(request: Request) -> Response:
        body = await _body_dict(request)
        has_key = bool(str(body.get("api_key") or "").strip())
        return await _forward(
            request, "POST", "/models/providers",
            permission="ops.model.manage", action="ops.model.provider_create",
            audit_extra={"api_key_supplied": has_key},
        )

    @router.put("/api/ops/models/providers/{provider_id}")
    async def put_model_provider(request: Request, provider_id: str) -> Response:
        body = await _body_dict(request)
        has_key = bool(str(body.get("api_key") or "").strip())
        return await _forward(
            request, "PUT", f"/models/providers/{_quote(provider_id)}",
            permission="ops.model.manage", action="ops.model.provider_update",
            target_id=provider_id,
            audit_extra={"api_key_supplied": has_key},
        )

    @router.patch("/api/ops/models/providers/{provider_id}")
    async def patch_model_provider(request: Request, provider_id: str) -> Response:
        body = await _body_dict(request)
        has_key = bool(str(body.get("api_key") or "").strip())
        return await _forward(
            request, "PUT", f"/models/providers/{_quote(provider_id)}",
            permission="ops.model.manage", action="ops.model.provider_update",
            target_id=provider_id,
            audit_extra={"api_key_supplied": has_key},
        )

    @router.delete("/api/ops/models/providers/{provider_id}")
    async def delete_model_provider(request: Request, provider_id: str) -> Response:
        refs = _provider_references(provider_id)
        if refs:
            return error_response(
                f"模型供应商被引用，禁止删除：{', '.join(refs[:5])}",
                code="model_in_use", status_code=409,
            )
        return await _forward(
            request, "DELETE", f"/models/providers/{_quote(provider_id)}",
            permission="ops.model.manage", action="ops.model.provider_delete",
            target_id=provider_id,
            audit_extra={"references": refs},
        )

    @router.post("/api/ops/models/providers/{provider_id}/credentials")
    async def write_model_provider_credentials(
        request: Request, provider_id: str,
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
            request, "PUT", f"/models/providers/{_quote(provider_id)}",
            permission="ops.model.manage", action="ops.model.credentials_write",
            target_id=provider_id,
            body_override=json.dumps({"api_key": api_key.strip()}).encode("utf-8"),
            audit_extra={"credential_updated": True},
        )

    @router.post("/api/ops/models/providers/{provider_id}/refresh")
    async def refresh_model_provider(request: Request, provider_id: str) -> Response:
        return await _forward(
            request, "POST", f"/models/providers/{_quote(provider_id)}/refresh",
            permission="ops.model.manage", action="ops.model.provider_refresh",
            target_id=provider_id,
        )

    @router.post("/api/ops/models/providers/{provider_id}/test")
    async def test_model_provider(request: Request, provider_id: str) -> Response:
        return await _forward(
            request, "POST", f"/models/providers/{_quote(provider_id)}/test",
            permission="ops.model.manage", action="ops.model.provider_test",
            target_id=provider_id,
        )

    @router.post("/api/ops/models/providers/{provider_id}/default")
    async def set_default_model(request: Request, provider_id: str) -> Response:
        return await _forward(
            request, "POST", f"/models/providers/{_quote(provider_id)}/default",
            permission="ops.model.manage", action="ops.model.set_default",
            target_id=provider_id,
        )

    # ------------------------------------------------- 模型清单 / 启停 / 默认
    def _model_catalog() -> tuple[list[dict[str, Any]] | None, str | None]:
        try:
            db, store = _model_store()
        except Exception:  # noqa: BLE001
            return None, "模型配置读取不可用"
        try:
            providers = store.list()
            items: list[dict[str, Any]] = []
            for provider in providers:
                public = provider.public()
                disabled = set(public.get("disabled_models") or [])
                for model in public.get("models") or []:
                    items.append({
                        "provider_id": provider.id,
                        "provider_name": provider.name,
                        "template_id": provider.template_id,
                        "model": model,
                        "enabled": bool(provider.enabled and model not in disabled),
                        "model_enabled": model not in disabled,
                        "provider_enabled": bool(provider.enabled),
                        "is_default_model": provider.default_model == model,
                        "provider_is_default": bool(provider.is_default),
                    })
            return items, None
        except Exception as exc:  # noqa: BLE001
            return None, str(exc) or "模型配置读取失败"
        finally:
            try:
                db.close()
            except Exception:  # noqa: BLE001
                pass

    @router.get("/api/ops/models")
    async def list_models(request: Request) -> JSONResponse:
        account, error = _require_read_ops(request, "ops.model.read")
        if error is not None:
            return error  # type: ignore[return-value]
        items, store_error = _model_catalog()
        if items is None:
            return JSONResponse({"detail": store_error}, status_code=503)
        return JSONResponse({"items": items, "total": len(items)})

    @router.patch("/api/ops/models/{provider_id}/{model:path}")
    async def patch_model_enabled(provider_id: str, model: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(
                db, request, "ops.model.manage", reauth=True, require_reason=True,
                require_idem=True,
            )
            if error is not None:
                return error  # type: ignore[return-value]
            assert context is not None
            idem = idem_key(request)
            idem_action = "ops.model.toggle"
            cached = idem_get(db, idem, idem_action, f"{provider_id}:{model}")
            if cached is not None:
                return JSONResponse(cached)
            body = await read_json(request)
            if "enabled" not in body or not isinstance(body.get("enabled"), bool):
                return error_response("请求体需包含布尔字段 enabled")
            from cangqing_product.runtime.kernel.llm.model_store import ModelProviderError

            db2, store = _model_store()
            try:
                before_provider = store.get(provider_id)
                before_enabled = None
                if before_provider is not None:
                    before_enabled = model not in set(before_provider.public().get("disabled_models") or [])
                updated = store.set_model_enabled(provider_id, model, bool(body["enabled"]))
            except ModelProviderError as exc:
                return error_response(str(exc), code="model_toggle_rejected", status_code=400)
            finally:
                try:
                    db2.close()
                except Exception:  # noqa: BLE001
                    pass
            model_enabled = model not in set(updated.public().get("disabled_models") or [])
            audit(
                db, request, context, action="ops.model.toggle",
                target_type="ops_model", target_id=f"{provider_id}:{model}",
                reason=reason,
                before={"model_enabled": before_enabled},
                after={"model_enabled": model_enabled, "provider_id": provider_id, "model": model},
            )
            response = {
                "provider_id": provider_id,
                "model": model,
                "model_enabled": model_enabled,
                "enabled": bool(updated.enabled and model_enabled),
                "disabled_models": updated.public().get("disabled_models") or [],
                "is_default_model": updated.default_model == model,
            }
            idem_put(db, idem, idem_action, f"{provider_id}:{model}", response)
            return JSONResponse(response)

    @router.post("/api/ops/models/{provider_id}/{model:path}/default")
    async def set_model_default(provider_id: str, model: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(
                db, request, "ops.model.manage", reauth=True, require_reason=True,
                require_idem=True,
            )
            if error is not None:
                return error  # type: ignore[return-value]
            assert context is not None
            idem = idem_key(request)
            idem_action = "ops.model.model_default"
            target = f"{provider_id}:{model}"
            cached = idem_get(db, idem, idem_action, target)
            if cached is not None:
                return JSONResponse(cached)
            from cangqing_product.runtime.kernel.llm.model_store import ModelProviderError

            db2, store = _model_store()
            try:
                before_provider = store.get(provider_id)
                if before_provider is None:
                    return error_response("模型供应商不存在", status_code=404)
                if model in set(before_provider.public().get("disabled_models") or []):
                    return error_response("已停用的模型不可设为默认", code="model_disabled", status_code=409)
                before = {
                    "provider_id": provider_id,
                    "is_default_provider": before_provider.is_default,
                    "default_model": before_provider.default_model,
                }
                updated = store.set_default(provider_id, model)
            except ModelProviderError as exc:
                return error_response(str(exc), code="model_default_rejected", status_code=400)
            finally:
                try:
                    db2.close()
                except Exception:  # noqa: BLE001
                    pass
            public = updated.public()
            audit(
                db, request, context, action="ops.model.model_default",
                target_type="ops_model", target_id=target, reason=reason,
                before=before,
                after={"provider_id": provider_id, "is_default_provider": public["is_default"],
                       "default_model": public["default_model"]},
            )
            response = {"provider": {k: v for k, v in public.items() if k != "api_key_cipher"}}
            idem_put(db, idem, idem_action, target, response)
            return JSONResponse(response)

    return router
