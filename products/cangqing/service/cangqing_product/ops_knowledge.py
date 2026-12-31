"""运营端 O5 知识场景平台 API（/api/ops/knowledge/*）。

- 仅运营端会话 cq_ops_session + O5 RBAC 五权限；
- 敏感操作按 V1.1 矩阵校验 reauth + X-Ops-Reason；
- 所有写操作写 ops_audit_log；不记录密钥/文档全文；
- 统一响应包 {data, meta} / {data, page}；错误由 O5Error 统一处理为 {error:{code,message,details}}。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse

from cangqing_product import knowledge_ingestion as ingestion
from cangqing_product import knowledge_runtime as runtime
from cangqing_product import knowledge_scene_documents as docs
from cangqing_product import knowledge_scenes as scenes
from cangqing_product.knowledge_scenes import O5Error, platform_tenant
from cangqing_product.ops import (
    _audit,
    _current_session,
    _ops_db,
    _role_permissions,
)
from cangqing_product.ops_center import _consume_reauth, _decode_reason

logger = logging.getLogger("cangqing_product.ops_knowledge")


def _request_id(request: Request) -> str:
    raw = str(request.headers.get("x-request-id", "") or "").strip()
    return raw[:64] if raw else uuid.uuid4().hex


def _ok(request: Request, data: Any) -> JSONResponse:
    return JSONResponse({"data": data, "meta": {"request_id": _request_id(request)}})


def _page(request: Request, items: list[dict[str, Any]], page: dict[str, Any]) -> JSONResponse:
    return JSONResponse({"data": items, "page": page, "meta": {"request_id": _request_id(request)}})


async def _json_body(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise O5Error("KNOWLEDGE_INVALID_BODY", "请求体必须为 JSON 对象", 422) from exc
    if not isinstance(payload, dict):
        raise O5Error("KNOWLEDGE_INVALID_BODY", "请求体必须为 JSON 对象", 422)
    return payload


def _auth(
    db: Any,
    request: Request,
    permission: str,
    *,
    reauth: bool = False,
    require_reason: bool = False,
) -> tuple[dict[str, Any], str]:
    context, error = _current_session(db, request)
    if error is not None:
        status = int(getattr(error, "status_code", 401) or 401)
        if status == 403:
            raise O5Error("KNOWLEDGE_PERMISSION_DENIED", "运营账号不可用或无权限", 403)
        raise O5Error("KNOWLEDGE_UNAUTHORIZED", "未登录或会话已过期，请重新登录", 401)
    assert context is not None
    account = context["account"]
    if account["must_change_password"]:
        raise O5Error("KNOWLEDGE_PASSWORD_CHANGE_REQUIRED", "首次登录需先修改初始密码", 403)
    _role_name, permissions = _role_permissions(db, account["role_id"])
    if permission not in permissions:
        raise O5Error("KNOWLEDGE_PERMISSION_DENIED", f"缺少权限码：{permission}", 403)
    reason = _decode_reason(request) if require_reason else ""
    if require_reason and not reason:
        raise O5Error("KNOWLEDGE_REASON_REQUIRED", "写操作需提供 X-Ops-Reason 操作原因", 400)
    if reauth and not _consume_reauth(db, request, account["account_id"]):
        raise O5Error("KNOWLEDGE_REAUTH_REQUIRED", "敏感操作需要再验证当前密码", 403)
    return context, reason


def _actor(context: dict[str, Any]) -> str:
    return str(context["account"].get("account_id") or "")


def _audit_ok(
    db: Any, request: Request, context: dict[str, Any], *,
    action: str, target_type: str, target_id: str = "", reason: str = "",
    before: Any = None, after: Any = None,
) -> None:
    account = context["account"]
    try:
        _audit(
            db, request,
            account_id=str(account.get("account_id") or ""),
            account_name=str(account.get("username") or ""),
            action=action,
            target_type=target_type,
            target_id=str(target_id or ""),
            before=before,
            after=after,
            reason=reason,
        )
    except Exception:  # noqa: BLE001 - 审计失败不阻断已完成业务
        logger.warning("O5 审计写入失败 action=%s", action, exc_info=True)


def create_ops_knowledge_router() -> APIRouter:
    router = APIRouter()

    # ============================================================ Health
    @router.get("/api/ops/knowledge/health")
    async def knowledge_api_health(request: Request) -> JSONResponse:
        return _ok(request, {"status": "ok", "module": "knowledge"})

    # ============================================================ Embedding / parser runtime config
    def _storage_db(db: Any, tenant: str) -> tuple[Any, bool]:
        if getattr(db, "tenant_id", tenant) == tenant:
            return db, False
        return db.for_tenant(tenant), True

    def _embedding_runtime_payload(db: Any) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.knowledge.parsing import engine as parse_engine
        from cangqing_product.runtime.kernel.knowledge.parsing import mineru_adapter, ocr as ocr_mod
        from cangqing_product.runtime.kernel.knowledge.parsing import settings as parsing_settings
        from cangqing_product.runtime.kernel.knowledge.retrieval import RetrievalSettingsStore
        from cangqing_product.runtime.kernel.llm import embeddings as emb

        tenant = platform_tenant()
        sdb, owned = _storage_db(db, tenant)
        try:
            store = RetrievalSettingsStore(sdb)
            data = store.get()
            try:
                profile = emb.embedding_profile(sdb)
            except Exception as exc:  # noqa: BLE001
                profile = {"error": f"{type(exc).__name__}: {exc}"}
            parsing_cfg = parsing_settings.get_parsing_settings(sdb)
            return {
                **data,
                "current_profile": profile,
                "embedding_model_presets": emb.EMBEDDING_MODEL_PRESETS,
                "parsing": parsing_cfg,
                "parser": {
                    "pdf_engine": parse_engine.pdf_engine_mode(),
                    "pdf_native_min_chars": parse_engine.pdf_native_min_chars(),
                    "ocr": ocr_mod.ocr_status(),
                    "mineru": mineru_adapter.mineru_status(),
                    "ocr_images_enabled": bool(parsing_cfg.get("ocr_images_enabled", False)),
                    "parsing": parsing_cfg,
                },
            }
        finally:
            if owned:
                try:
                    sdb.close()
                except Exception:  # noqa: BLE001
                    pass

    @router.get("/api/ops/knowledge/embedding-config")
    async def get_embedding_config(request: Request) -> JSONResponse:
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, _embedding_runtime_payload(db))

    @router.put("/api/ops/knowledge/embedding-config")
    async def put_embedding_config(request: Request) -> JSONResponse:
        body = await _json_body(request)
        with _ops_db() as db:
            context, reason = _auth(db, request, "ops.knowledge.manage")
            tenant = platform_tenant()
            sdb, owned = _storage_db(db, tenant)
            try:
                from cangqing_product.runtime.kernel.knowledge.retrieval import RetrievalSettingsStore
                from cangqing_product.runtime.kernel.knowledge.parsing import settings as parsing_settings

                store = RetrievalSettingsStore(sdb)
                current = store.get()
                embedding = current.get("embedding") or {}
                vector = current.get("vector") or {}
                hybrid = current.get("hybrid") or {}
                rerank = current.get("rerank") or {}

                def pick(key: str, default: Any) -> Any:
                    return body.get(key, default)

                try:
                    store.save(
                        embedding_provider=str(pick("embedding_provider", embedding.get("provider") or "local_onnx")),
                        embedding_model=str(pick("embedding_model", embedding.get("model") or "")),
                        embedding_base_url=str(pick("embedding_base_url", embedding.get("base_url") or "")),
                        embedding_timeout=int(pick("embedding_timeout", embedding.get("timeout") or 20)),
                        embedding_model_dir=str(pick("embedding_model_dir", embedding.get("model_dir") or "")),
                        embedding_max_tokens=int(
                            pick("embedding_max_tokens", embedding.get("max_tokens") or 0)
                        ),
                        embedding_dimension=int(pick("embedding_dimension", embedding.get("dimension") or 0)),
                        embedding_pooling=str(pick("embedding_pooling", embedding.get("pooling") or "")),
                        embedding_query_prefix=str(pick("embedding_query_prefix", embedding.get("query_prefix") or "")),
                        embedding_model_version=str(pick("embedding_model_version", embedding.get("model_version") or "")),
                        vector_backend=str(vector.get("backend") or "chroma"),
                        vector_url=str(vector.get("url") or ""),
                        vector_timeout=int(vector.get("timeout") or 30),
                        hybrid_enabled=bool(hybrid.get("enabled", True)),
                        rerank_enabled=bool(rerank.get("enabled", False)),
                        rerank_api_url=str(rerank.get("api_url") or ""),
                        rerank_model=str(rerank.get("model") or ""),
                        rerank_timeout=int(rerank.get("timeout") or 10),
                    )
                except Exception as exc:  # noqa: BLE001
                    raise O5Error("KNOWLEDGE_EMBEDDING_CONFIG_INVALID", f"Embedding 配置不合法: {exc}", 422) from exc
                # WP11：解析/切片运行时配置（max_pdf_pages/max_chunks/解析并发/OCR 筛选等）
                parsing_patch: dict[str, Any] = {}
                if isinstance(body.get("parsing"), dict):
                    parsing_patch.update(body["parsing"])
                parsing_keys = (
                    "max_pdf_pages", "max_chunks_per_doc", "parse_concurrency", "ocr_concurrency",
                    "ocr_images_enabled", "ocr_page_min_chars", "ocr_dpi", "ocr_max_image_side",
                    "ocr_suspected_filter", "ocr_image_min_width",
                    "ocr_image_min_height", "ocr_image_min_edge_ratio",
                    "memory_high_watermark_percent", "max_queue", "docx_heading_heuristic",
                )
                for key in parsing_keys:
                    if key in body:
                        parsing_patch[key] = body[key]
                if parsing_patch:
                    try:
                        parsing_settings.save_parsing_settings(
                            sdb, parsing_patch, actor=_actor(context), reason=reason,
                        )
                    except Exception as exc:  # noqa: BLE001
                        raise O5Error("KNOWLEDGE_PARSING_CONFIG_INVALID", f"解析配置不合法: {exc}", 422) from exc
            finally:
                if owned:
                    try:
                        sdb.close()
                    except Exception:  # noqa: BLE001
                        pass
            payload = _embedding_runtime_payload(db)
            _audit_ok(db, request, context, action="knowledge.embedding_config.update",
                      target_type="knowledge_embedding_config", target_id="retrieval",
                      reason=reason, after={
                          "embedding_provider": (payload.get("embedding") or {}).get("provider"),
                          "embedding_model": (payload.get("embedding") or {}).get("model"),
                          "embedding_dimension": (payload.get("embedding") or {}).get("dimension"),
                          "profile_id": (payload.get("current_profile") or {}).get("profile_id"),
                          "parsing": payload.get("parsing") or {},
                      })
            return _ok(request, payload)

    # ============================================================ Scenes
    @router.post("/api/ops/knowledge/scenes")
    async def create_scene(request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            data = scenes.create_scene(db, tenant, _actor(context), body)
            _audit_ok(db, request, context, action="knowledge.scene.create",
                      target_type="knowledge_scene", target_id=data["id"],
                      after={"scene_key": data["scene_key"], "name": data["name"]})
            return _ok(request, data)

    @router.get("/api/ops/knowledge/scenes")
    async def list_scenes(
        request: Request, status: str = "", q: str = "", limit: str = "20",
        cursor: str = "", sort: str = "updated_at",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            items, page = scenes.list_scenes(
                db, tenant, status=status, q=q, limit=limit, cursor=cursor, sort=sort,
            )
            return _page(request, items, page)

    @router.get("/api/ops/knowledge/scenes/{scene_id}")
    async def get_scene(scene_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, scenes.get_scene_detail(db, tenant, scene_id))

    @router.patch("/api/ops/knowledge/scenes/{scene_id}")
    async def update_scene(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(db, request, "ops.knowledge.manage")
            before = scenes.require_scene(db, tenant, scene_id)
            if before.get("scene_key") == "agent-knowledge":
                raise O5Error("KNOWLEDGE_FIXED_SCENE", "智能体场景为平台固定场景，不支持手动修改", 409)
            data = scenes.update_scene(
                db, tenant, _actor(context), scene_id, body,
                reason=str(body.get("change_reason") or reason or ""),
            )
            _audit_ok(db, request, context, action="knowledge.scene.update",
                      target_type="knowledge_scene", target_id=scene_id, reason=reason,
                      before={"name": before["name"], "description": before["description"]},
                      after={"name": data["name"], "metadata_schema_version": data["metadata_schema_version"],
                             "retrieval_config_version": data["retrieval_config_version"]})
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/activate")
    async def activate_scene(scene_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.manage", reauth=True, require_reason=True,
            )
            data = scenes.activate_scene(db, tenant, _actor(context), scene_id)
            _audit_ok(db, request, context, action="knowledge.scene.activate",
                      target_type="knowledge_scene", target_id=scene_id, reason=reason,
                      after={"status": data["status"]})
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/disable")
    async def disable_scene(scene_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.manage", reauth=True, require_reason=True,
            )
            scene = scenes.require_scene(db, tenant, scene_id)
            if scene.get("scene_key") == "agent-knowledge":
                raise O5Error("KNOWLEDGE_FIXED_SCENE", "智能体场景始终保持启用，不支持停用", 409)
            data = scenes.disable_scene(db, tenant, _actor(context), scene_id)
            _audit_ok(db, request, context, action="knowledge.scene.disable",
                      target_type="knowledge_scene", target_id=scene_id, reason=reason,
                      after={"status": data["status"]})
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/archive")
    async def archive_scene(scene_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(db, request, "ops.knowledge.manage")
            scene = scenes.require_scene(db, tenant, scene_id)
            if scene.get("scene_key") == "agent-knowledge":
                raise O5Error("KNOWLEDGE_FIXED_SCENE", "智能体场景为平台固定场景，不支持归档", 409)
            data = scenes.archive_scene(db, tenant, _actor(context), scene_id)
            _audit_ok(db, request, context, action="knowledge.scene.archive",
                      target_type="knowledge_scene", target_id=scene_id, reason=reason,
                      after={"status": data["status"]})
            return _ok(request, data)

    # ============================================================ Config
    @router.get("/api/ops/knowledge/scenes/{scene_id}/metadata-schema")
    async def get_metadata_schema(scene_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, scenes.get_metadata_schema(db, tenant, scene_id))

    @router.put("/api/ops/knowledge/scenes/{scene_id}/metadata-schema")
    async def put_metadata_schema(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(db, request, "ops.knowledge.manage")
            schema = body.get("schema", body.get("metadata_schema", body))
            data = scenes.put_metadata_schema(
                db, tenant, _actor(context), scene_id, schema,
                reason=str(body.get("change_reason") or reason or ""),
            )
            _audit_ok(db, request, context, action="knowledge.metadata_schema.update",
                      target_type="knowledge_scene", target_id=scene_id, reason=reason,
                      after={"version": data["version"], "fields": len(data["schema"].get("fields") or [])})
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/metadata-schema/rollback")
    async def rollback_metadata_schema(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        try:
            version_no = int(body.get("version_no"))
        except (TypeError, ValueError) as exc:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "version_no 必须为整数", 422) from exc
        with _ops_db() as db:
            context, reason = _auth(db, request, "ops.knowledge.manage")
            data = scenes.rollback_metadata_schema(
                db, tenant, _actor(context), scene_id, version_no,
                reason=str(body.get("change_reason") or reason or ""),
            )
            _audit_ok(db, request, context, action="knowledge.metadata_schema.rollback",
                      target_type="knowledge_scene", target_id=scene_id, reason=reason,
                      after={"version": data["version"], "rollback_to": version_no})
            return _ok(request, data)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/retrieval-config")
    async def get_scene_retrieval_config(scene_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, scenes.get_retrieval_config(db, tenant, scene_id))

    @router.put("/api/ops/knowledge/scenes/{scene_id}/retrieval-config")
    async def put_scene_retrieval_config(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        config = body.get("config", body.get("retrieval_config", body))
        with _ops_db() as db:
            context, reason = _auth(db, request, "ops.knowledge.manage")
            data = scenes.put_retrieval_config(
                db, tenant, _actor(context), scene_id, None, config,
                reason=str(body.get("change_reason") or reason or ""),
            )
            _audit_ok(db, request, context, action="knowledge.retrieval_config.update",
                      target_type="knowledge_scene", target_id=scene_id, reason=reason,
                      after={"version": data["version"]})
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/retrieval-config/rollback")
    async def rollback_scene_retrieval_config(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        try:
            version_no = int(body.get("version_no"))
        except (TypeError, ValueError) as exc:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "version_no 必须为整数", 422) from exc
        with _ops_db() as db:
            context, reason = _auth(db, request, "ops.knowledge.manage")
            data = scenes.rollback_retrieval_config(
                db, tenant, _actor(context), scene_id, None, version_no,
                reason=str(body.get("change_reason") or reason or ""),
            )
            _audit_ok(db, request, context, action="knowledge.retrieval_config.rollback",
                      target_type="knowledge_scene", target_id=scene_id, reason=reason,
                      after={"version": data["version"], "rollback_to": version_no})
            return _ok(request, data)

    # ============================================================ Bases
    @router.post("/api/ops/knowledge/scenes/{scene_id}/bases")
    async def create_base(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            scene = scenes.require_scene(db, tenant, scene_id)
            if scene.get("scene_key") == "agent-knowledge":
                raise O5Error("KNOWLEDGE_FIXED_SCENE", "智能体专属知识库由系统自动创建，不支持手动新建", 409)
            data = scenes.create_base(db, tenant, _actor(context), scene_id, body)
            _audit_ok(db, request, context, action="knowledge.base.create",
                      target_type="knowledge_base", target_id=data["id"],
                      after={"scene_id": scene_id, "base_key": data["base_key"], "name": data["name"]})
            return _ok(request, data)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/bases")
    async def list_bases(
        scene_id: str, request: Request, status: str = "", q: str = "",
        limit: str = "20", cursor: str = "",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            items, page = scenes.list_bases(
                db, tenant, scene_id, status=status, q=q, limit=limit, cursor=cursor,
            )
            return _page(request, items, page)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}")
    async def get_base(scene_id: str, base_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, scenes.get_base_detail(db, tenant, scene_id, base_id))

    @router.patch("/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}")
    async def update_base(scene_id: str, base_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(db, request, "ops.knowledge.manage")
            scene = scenes.require_scene(db, tenant, scene_id)
            if scene.get("scene_key") == "agent-knowledge":
                raise O5Error("KNOWLEDGE_FIXED_SCENE", "智能体专属知识库名称由智能体资料自动维护", 409)
            before = scenes.require_base(db, tenant, scene_id, base_id)
            data = scenes.update_base(db, tenant, _actor(context), scene_id, base_id, body)
            _audit_ok(db, request, context, action="knowledge.base.update",
                      target_type="knowledge_base", target_id=base_id, reason=reason,
                      before={"name": before["name"], "description": before["description"]},
                      after={"name": data["name"], "retrieval_config_version": data["retrieval_config_version"]})
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}/disable")
    async def disable_base(scene_id: str, base_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.manage", reauth=True, require_reason=True,
            )
            scene = scenes.require_scene(db, tenant, scene_id)
            if scene.get("scene_key") == "agent-knowledge":
                raise O5Error("KNOWLEDGE_FIXED_SCENE", "智能体专属知识库由系统维护，不支持停用", 409)
            data = scenes.disable_base(db, tenant, _actor(context), scene_id, base_id)
            _audit_ok(db, request, context, action="knowledge.base.disable",
                      target_type="knowledge_base", target_id=base_id, reason=reason,
                      after={"status": data["status"]})
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}/activate")
    async def activate_base(scene_id: str, base_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.manage", reauth=True, require_reason=True,
            )
            scene = scenes.require_scene(db, tenant, scene_id)
            if scene.get("scene_key") == "agent-knowledge":
                raise O5Error("KNOWLEDGE_FIXED_SCENE", "智能体专属知识库状态由系统维护", 409)
            data = scenes.activate_base(db, tenant, _actor(context), scene_id, base_id)
            _audit_ok(db, request, context, action="knowledge.base.activate",
                      target_type="knowledge_base", target_id=base_id, reason=reason,
                      after={"status": data["status"]})
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}/archive")
    async def archive_base(scene_id: str, base_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(db, request, "ops.knowledge.manage")
            scene = scenes.require_scene(db, tenant, scene_id)
            if scene.get("scene_key") == "agent-knowledge":
                raise O5Error("KNOWLEDGE_FIXED_SCENE", "智能体专属知识库由系统维护，不支持归档", 409)
            data = scenes.archive_base(db, tenant, _actor(context), scene_id, base_id)
            _audit_ok(db, request, context, action="knowledge.base.archive",
                      target_type="knowledge_base", target_id=base_id, reason=reason,
                      after={"status": data["status"]})
            return _ok(request, data)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}/retrieval-config")
    async def get_base_retrieval_config(scene_id: str, base_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, scenes.get_retrieval_config(db, tenant, scene_id, base_id))

    @router.put("/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}/retrieval-config")
    async def put_base_retrieval_config(scene_id: str, base_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        config = body.get("config", body.get("retrieval_config", body))
        with _ops_db() as db:
            context, reason = _auth(db, request, "ops.knowledge.manage")
            data = scenes.put_retrieval_config(
                db, tenant, _actor(context), scene_id, base_id, config,
                reason=str(body.get("change_reason") or reason or ""),
            )
            _audit_ok(db, request, context, action="knowledge.retrieval_config.update",
                      target_type="knowledge_base", target_id=base_id, reason=reason,
                      after={"version": data["version"]})
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}/retrieval-config/rollback")
    async def rollback_base_retrieval_config(scene_id: str, base_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        try:
            version_no = int(body.get("version_no"))
        except (TypeError, ValueError) as exc:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "version_no 必须为整数", 422) from exc
        with _ops_db() as db:
            context, reason = _auth(db, request, "ops.knowledge.manage")
            data = scenes.rollback_retrieval_config(
                db, tenant, _actor(context), scene_id, base_id, version_no,
                reason=str(body.get("change_reason") or reason or ""),
            )
            _audit_ok(db, request, context, action="knowledge.retrieval_config.rollback",
                      target_type="knowledge_base", target_id=base_id, reason=reason,
                      after={"version": data["version"], "rollback_to": version_no})
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}/index/rollback")
    async def rollback_base_index(scene_id: str, base_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(db, request, "ops.knowledge.manage")
            data = ingestion.rollback_base_index(db, tenant, scene_id, base_id)
            _audit_ok(db, request, context, action="knowledge.index.rollback",
                      target_type="knowledge_base", target_id=base_id, reason=reason,
                      after={"index_embedding_profile": data.get("index_embedding_profile")})
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}/rebuild")
    async def rebuild_base(scene_id: str, base_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.process")
            idem = str(request.headers.get("idempotency-key", "") or "").strip() or None
            data = ingestion.start_rebuild(db, tenant, scene_id, base_id, idempotency_key=idem)
            _audit_ok(db, request, context, action="knowledge.index.rebuild",
                      target_type="knowledge_base", target_id=base_id,
                      after={"outbox_id": data["outbox_id"], "job_id": data.get("job_id", "")})
            return _ok(request, data)

    # ============================================================ Documents
    @router.post("/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}/documents")
    async def upload_document(
        scene_id: str,
        base_id: str,
        request: Request,
        file: UploadFile = File(...),
        source: str = Form("upload"),
        content_type: str = Form(""),
        metadata: str = Form(""),
        duplicate_mode: str = Form("new_version"),
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.process")
            raw = await file.read(docs.max_upload_bytes() + 1)
            idem = request.headers.get("idempotency-key")
            data = docs.upload_document(
                db, tenant, _actor(context), scene_id, base_id,
                file_name=file.filename or "",
                raw=raw,
                source=source,
                content_type=content_type,
                metadata=metadata or None,
                duplicate_mode=duplicate_mode,
                idempotency_key=idem,
            )
            _audit_ok(db, request, context, action="knowledge.document.upload",
                      target_type="knowledge_scene_document", target_id=data["document_id"],
                      after={"version_id": data["version_id"], "ingest_run_id": data["ingest_run_id"],
                             "source": source, "duplicate_mode": duplicate_mode})
            return JSONResponse(
                {"data": data, "meta": {"request_id": _request_id(request)}}, status_code=202,
            )

    @router.get("/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}/documents")
    async def list_documents(
        scene_id: str, base_id: str, request: Request, q: str = "", status: str = "",
        source: str = "", content_type: str = "", limit: str = "20",
        cursor: str = "", sort: str = "updated_at",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            items, page = docs.list_documents(
                db, tenant, scene_id, base_id, q=q, status=status, source=source,
                content_type=content_type, limit=limit, cursor=cursor, sort=sort,
            )
            return _page(request, items, page)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}/documents/{document_id}")
    async def get_document(scene_id: str, base_id: str, document_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, docs.get_document_detail(db, tenant, scene_id, base_id, document_id))

    @router.get("/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}/documents/{document_id}/versions")
    async def list_document_versions(
        scene_id: str, base_id: str, document_id: str, request: Request
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            versions = docs.list_versions(db, tenant, scene_id, base_id, document_id)
            return _ok(request, {"document_id": document_id, "versions": versions, "total": len(versions)})

    @router.get(
        "/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}/documents/"
        "{document_id}/versions/{version_id}/download"
    )
    async def download_document_version(
        scene_id: str, base_id: str, document_id: str, version_id: str, request: Request
    ) -> StreamingResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.read")
            stream, file_name, mime, _size = docs.download_version(
                db, tenant, scene_id, base_id, document_id, version_id,
            )
            _audit_ok(db, request, context, action="knowledge.document.download",
                      target_type="knowledge_document_version", target_id=version_id,
                      after={"document_id": document_id, "file_name": file_name})
        encoded = quote(file_name)
        ascii_name = "".join(ch if ord(ch) < 128 and ch not in '"\\' else "_" for ch in file_name) or "download"
        disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"
        return StreamingResponse(
            stream, media_type=mime, headers={"Content-Disposition": disposition},
        )

    @router.get(
        "/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}/documents/"
        "{document_id}/versions/{version_id}/chunks"
    )
    async def list_document_chunks(
        scene_id: str, base_id: str, document_id: str, version_id: str,
        request: Request, limit: str = "20", cursor: str = "",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            items, page = docs.list_document_chunks(
                db, tenant, scene_id, base_id, document_id, version_id,
                limit=limit, cursor=cursor,
            )
            return _page(request, items, page)

    @router.post(
        "/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}/documents/{document_id}/retry"
    )
    async def retry_document(
        scene_id: str, base_id: str, document_id: str, request: Request
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.process")
            data = docs.retry_document(
                db, tenant, _actor(context), scene_id, base_id, document_id,
                idempotency_key=request.headers.get("idempotency-key"),
            )
            _audit_ok(db, request, context, action="knowledge.document.retry",
                      target_type="knowledge_scene_document", target_id=document_id,
                      after={"version_id": data["version_id"], "ingest_run_id": data["ingest_run_id"]})
            return JSONResponse(
                {"data": data, "meta": {"request_id": _request_id(request)}}, status_code=202,
            )

    @router.delete(
        "/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}/documents/{document_id}"
    )
    async def delete_document(
        scene_id: str, base_id: str, document_id: str, request: Request
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.delete", reauth=True, require_reason=True,
            )
            data = docs.soft_delete_document(
                db, tenant, _actor(context), scene_id, base_id, document_id, reason=reason,
            )
            _audit_ok(db, request, context, action="knowledge.document.delete",
                      target_type="knowledge_scene_document", target_id=document_id,
                      reason=reason, after={"status": "deleted", "cleanup": data["cleanup"]})
            return _ok(request, data)

    # ============================================================ Retrieval / Health / Jobs
    @router.post("/api/ops/knowledge/scenes/{scene_id}/retrieval-test")
    async def retrieval_test(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            data = runtime.test_retrieval(
                db, tenant, scene_id, body.get("query", ""),
                knowledge_base_ids=body.get("knowledge_base_ids"),
                top_k=body.get("top_k"),
                filters=body.get("filters"),
            )
            return _ok(request, data)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/health")
    async def scene_health(scene_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            scenes.require_scene(db, tenant, scene_id)
            data = runtime.compute_scene_health(db, tenant, scene_id)
            return _ok(request, data)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/jobs")
    async def list_jobs(
        scene_id: str, request: Request, status: str = "", base_id: str = "",
        limit: str = "20", cursor: str = "",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            items, page = docs.list_ingest_runs(
                db, tenant, scene_id, status=status, base_id=base_id,
                limit=limit, cursor=cursor,
            )
            return _page(request, items, page)

    # ============================================================ Agent bindings
    def _binding_dict(row: tuple[Any, ...]) -> dict[str, Any]:
        return {
            "id": str(row[0]),
            "scene_id": str(row[1]),
            "employee_id": str(row[2]),
            "access_mode": str(row[3] or "read"),
            "status": str(row[4] or "active"),
            "retrieval_profile": scenes.loads(row[5], {}),
            "created_by": str(row[6] or ""),
            "created_at": scenes.iso_value(row[7]),
            "revoked_at": scenes.iso_value(row[8]),
            "revoked_by": str(row[9]) if row[9] else None,
            "employee_name": str(row[10] or "") if len(row) > 10 else "",
        }

    _BINDING_SELECT = (
        "SELECT b.id, b.scene_id, b.employee_id, b.access_mode, b.status, "
        "b.retrieval_profile, b.created_by, b.created_at, b.revoked_at, b.revoked_by, "
        "COALESCE(e.name, '') FROM knowledge_scene_agent_binding b "
        "LEFT JOIN employee e ON e.id = b.employee_id AND e.tenant_id = b.tenant_id "
    )

    @router.get("/api/ops/knowledge/scenes/{scene_id}/agent-bindings")
    async def list_agent_bindings(scene_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            scenes.require_scene(db, tenant, scene_id)
            rows = db.query(
                f"{_BINDING_SELECT} WHERE b.tenant_id = ? AND b.scene_id = ? "
                "ORDER BY b.created_at ASC, b.id ASC",
                (tenant, scene_id),
            )
            items = [_binding_dict(r) for r in rows]
            return _ok(request, {"scene_id": scene_id, "items": items, "total": len(items)})

    @router.post("/api/ops/knowledge/scenes/{scene_id}/agent-bindings")
    async def create_agent_binding(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        employee_id = str(body.get("employee_id") or "").strip()
        if not employee_id:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "employee_id 不能为空", 422)
        access_mode = str(body.get("access_mode") or "read").strip()
        if access_mode != "read":
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "V1 仅支持 access_mode=read", 422)
        profile = body.get("retrieval_profile") or {}
        if not isinstance(profile, dict):
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "retrieval_profile 必须为对象", 422)
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.bind_agent", reauth=True, require_reason=True,
            )
            scene = scenes.require_scene(db, tenant, scene_id)
            if scene.get("scene_key") == "agent-knowledge":
                raise O5Error("KNOWLEDGE_FIXED_SCENE", "智能体场景的身份绑定由系统自动维护，不支持手动添加", 409)
            if scene["status"] == "archived":
                raise O5Error("KNOWLEDGE_SCENE_INACTIVE", "已归档场景不可绑定", 409)
            emp = db.query(
                "SELECT 1 FROM employee WHERE id = ? AND tenant_id = ? LIMIT 1",
                (employee_id, tenant),
            )
            if not emp:
                raise O5Error("KNOWLEDGE_AGENT_NOT_IN_TENANT", "Agent 不属于当前租户", 403)
            existing = db.query(
                "SELECT id, status FROM knowledge_scene_agent_binding "
                "WHERE tenant_id = ? AND scene_id = ? AND employee_id = ?",
                (tenant, scene_id, employee_id),
            )
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc).isoformat()
            if existing:
                binding_id = str(existing[0][0])
                if str(existing[0][1]) == "active":
                    rows = db.query(f"{_BINDING_SELECT} WHERE b.id = ? AND b.tenant_id = ?", (binding_id, tenant))
                    return _ok(request, _binding_dict(rows[0]))
                db.execute(
                    "UPDATE knowledge_scene_agent_binding SET status = 'active', access_mode = ?, "
                    "retrieval_profile = ?, created_by = ?, created_at = ?, revoked_at = NULL, "
                    "revoked_by = NULL WHERE id = ? AND tenant_id = ?",
                    (access_mode, scenes.dumps(profile), _actor(context)[:128], now, binding_id, tenant),
                )
            else:
                binding_id = scenes.new_id()
                db.execute(
                    "INSERT INTO knowledge_scene_agent_binding "
                    "(id, tenant_id, scene_id, employee_id, access_mode, status, retrieval_profile, "
                    "created_by, created_at) VALUES (?,?,?,?,?, 'active', ?, ?, ?)",
                    (binding_id, tenant, scene_id, employee_id, access_mode,
                     scenes.dumps(profile), _actor(context)[:128], now),
                )
            _audit_ok(db, request, context, action="knowledge.agent_binding.create",
                      target_type="knowledge_scene_agent_binding", target_id=binding_id,
                      reason=reason, after={"scene_id": scene_id, "employee_id": employee_id,
                                             "retrieval_profile": profile})
            rows = db.query(f"{_BINDING_SELECT} WHERE b.id = ? AND b.tenant_id = ?", (binding_id, tenant))
            return JSONResponse(
                {"data": _binding_dict(rows[0]), "meta": {"request_id": _request_id(request)}},
                status_code=201,
            )

    @router.delete("/api/ops/knowledge/scenes/{scene_id}/agent-bindings/{binding_id}")
    async def revoke_agent_binding(
        scene_id: str, binding_id: str, request: Request
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.bind_agent", reauth=True, require_reason=True,
            )
            scene = scenes.require_scene(db, tenant, scene_id)
            if scene.get("scene_key") == "agent-knowledge":
                raise O5Error("KNOWLEDGE_FIXED_SCENE", "智能体场景的身份绑定由系统自动维护，不支持手动撤销", 409)
            rows = db.query(
                "SELECT id, employee_id, status FROM knowledge_scene_agent_binding "
                "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
                (binding_id, tenant, scene_id),
            )
            if not rows:
                raise O5Error("KNOWLEDGE_BINDING_NOT_FOUND", "Agent 绑定不存在", 404)
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc).isoformat()
            db.execute(
                "UPDATE knowledge_scene_agent_binding SET status = 'revoked', revoked_at = ?, "
                "revoked_by = ? WHERE id = ? AND tenant_id = ?",
                (now, _actor(context)[:128], binding_id, tenant),
            )
            _audit_ok(db, request, context, action="knowledge.agent_binding.revoke",
                      target_type="knowledge_scene_agent_binding", target_id=binding_id,
                      reason=reason, after={"scene_id": scene_id, "employee_id": str(rows[0][1])})
            out = db.query(f"{_BINDING_SELECT} WHERE b.id = ? AND b.tenant_id = ?", (binding_id, tenant))
            return _ok(request, _binding_dict(out[0]))

    @router.get("/api/ops/knowledge/agents/{employee_id}/knowledge-scenes")
    async def agent_knowledge_scenes(employee_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            emp = db.query(
                "SELECT 1 FROM employee WHERE id = ? AND tenant_id = ? LIMIT 1",
                (employee_id, tenant),
            )
            if not emp:
                raise O5Error("KNOWLEDGE_AGENT_NOT_IN_TENANT", "Agent 不属于当前租户", 403)
            rows = db.query(
                "SELECT b.id, b.scene_id, s.name, s.status, b.access_mode, b.status, "
                "b.retrieval_profile, b.created_at, b.revoked_at "
                "FROM knowledge_scene_agent_binding b "
                "JOIN knowledge_scene s ON s.id = b.scene_id AND s.tenant_id = b.tenant_id "
                "WHERE b.tenant_id = ? AND b.employee_id = ? "
                "ORDER BY b.created_at ASC, b.id ASC",
                (tenant, employee_id),
            )
            items = [
                {
                    "binding_id": str(r[0]),
                    "scene_id": str(r[1]),
                    "scene_name": str(r[2] or ""),
                    "scene_status": str(r[3] or ""),
                    "access_mode": str(r[4] or "read"),
                    "status": str(r[5] or ""),
                    "retrieval_profile": scenes.loads(r[6], {}),
                    "created_at": scenes.iso_value(r[7]),
                    "revoked_at": scenes.iso_value(r[8]),
                }
                for r in rows
            ]
            return _ok(request, {
                "employee_id": employee_id,
                "knowledge_access_mode": runtime.get_employee_access_mode(db, tenant, employee_id),
                "items": items,
                "total": len(items),
            })

    # ============================================================ Agent access mode
    @router.put("/api/ops/agents/{employee_id}/knowledge-access-mode")
    async def set_agent_access_mode(employee_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(db, request, "ops.knowledge.bind_agent")
            result = runtime.set_employee_access_mode(
                db, tenant, employee_id, str(body.get("knowledge_access_mode") or ""),
            )
            _audit_ok(db, request, context, action="knowledge.agent_access_mode.update",
                      target_type="employee", target_id=employee_id, reason=reason,
                      before={"knowledge_access_mode": result["before"]},
                      after={"knowledge_access_mode": result["knowledge_access_mode"]})
            return _ok(request, result)

    return router


__all__ = ["create_ops_knowledge_router"]
