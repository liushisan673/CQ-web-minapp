"""O5 WP17 运营端统一资产调用 API（调用监控/组合导出/绑定资产授权扩展）。

复用 ops_knowledge 的运营会话鉴权、权限/原因/reauth/审计约定；
导出走项目工作区 ChangeService（待审查变更/回收站机制），PDF 暂未开通明确 501。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cangqing_product import knowledge_asset_hub as hub_mod
from cangqing_product.knowledge_scenes import O5Error, loads, platform_tenant
from cangqing_product.ops import _ops_db
from cangqing_product.ops_knowledge import (
    _actor,
    _audit_ok,
    _auth,
    _json_body,
    _ok,
    _page,
)


def _eval_summary(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "window_days": data.get("window_days"),
        "min_calls_for_eval": data.get("min_calls_for_eval"),
        "denial_rate_warning": data.get("denial_rate_warning"),
        "error_rate_warning": data.get("error_rate_warning"),
        "avg_duration_warning_ms": data.get("avg_duration_warning_ms"),
        "p95_duration_warning_ms": data.get("p95_duration_warning_ms"),
        "note": data.get("note"),
    }


def create_ops_hub_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/ops/knowledge/asset-hub/meta")
    async def asset_hub_meta(request: Request) -> JSONResponse:
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, {
                "kinds": list(hub_mod.ASSET_KINDS),
                "default_asset_types": ["document"],
                "allowlist_keys": dict(hub_mod.ALLOWLIST_KEYS),
                "export_formats": list(hub_mod.SUPPORTED_EXPORT_FORMATS),
                "pdf_status": "not_available",
                "pdf_note": "PDF 导出暂未开通（当前支持 Word/docx）",
                "permission_note": "统一资产调用按 Agent 活动场景绑定与 retrieval_profile.asset_auth 校验；未授权/未发布/跨场景资产不返回且不隐式回退。",
            })

    # ============================================================ 评估配置
    @router.get("/api/ops/knowledge/asset-hub/eval-config")
    async def get_eval_config(request: Request) -> JSONResponse:
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, hub_mod.get_eval_config(db))

    @router.put("/api/ops/knowledge/asset-hub/eval-config")
    async def put_eval_config(request: Request) -> JSONResponse:
        body = await _json_body(request)
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.manage", require_reason=True,
            )
            before = hub_mod.get_eval_config(db)
            patch = {k: v for k, v in body.items() if k not in ("reason", "comment")}
            data = hub_mod.save_eval_config(
                db, patch, actor=_actor(context), reason=reason,
            )
            _audit_ok(
                db, request, context, action="knowledge.asset.eval_config.update",
                target_type="knowledge_asset_eval_config", target_id="default",
                reason=reason, before=_eval_summary(before), after=_eval_summary(data),
            )
            return _ok(request, data)

    # ============================================================ 调用监控
    @router.get("/api/ops/knowledge/scenes/{scene_id}/asset-calls")
    async def asset_calls(
        scene_id: str, request: Request,
        employee_id: str = "", status: str = "", tool: str = "",
        action: str = "", kind: str = "", limit: str = "20", offset: str = "0",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            items, page = hub_mod.list_call_logs(
                db, tenant, scene_id=scene_id, employee_id=employee_id, status=status,
                tool=tool, action=action, kind=kind, limit=limit, offset=offset,
            )
            return _page(request, items, page)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/asset-calls/quality")
    async def asset_call_quality(
        scene_id: str, request: Request, days: str = "0",
        employee_id: str = "", kind: str = "", tool: str = "", action: str = "",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            data = hub_mod.get_call_quality(
                db, tenant, scene_id, days=days, employee_id=employee_id,
                kind=kind, tool=tool, action=action,
            )
            return _ok(request, data)

    # ============================================================ 组合导出（Word）
    @router.post("/api/ops/knowledge/scenes/{scene_id}/asset-export")
    async def asset_export(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.manage", require_reason=True,
            )
            from cangqing_product.knowledge_scenes import require_scene

            require_scene(db, tenant, scene_id)
            employee_id = str(body.get("employee_id") or "").strip()
            if not employee_id:
                raise O5Error("KNOWLEDGE_INVALID_INPUT", "employee_id 不能为空", 422)
            payload = {k: v for k, v in body.items() if k not in ("employee_id", "reason", "comment")}
            data = hub_mod.export_document(
                db, tenant, employee_id, payload,
                user_id=_actor(context), project_id=str(body.get("project_id") or ""),
                scene_id=scene_id, tool="ops.asset.export",
            )
            _audit_ok(
                db, request, context, action="knowledge.asset.export",
                target_type="knowledge_scene", target_id=scene_id, reason=reason,
                after={
                    "employee_id": employee_id, "format": data.get("format"),
                    "path": data.get("path"), "size": data.get("size"),
                    "change_set_id": data.get("change_set_id"),
                    "embedded_images": len(data.get("embedded_images") or []),
                },
            )
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/asset-export/preview")
    async def asset_export_preview(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.read")
            from cangqing_product.knowledge_scenes import require_scene

            require_scene(db, tenant, scene_id)
            employee_id = str(body.get("employee_id") or "").strip()
            if not employee_id:
                raise O5Error("KNOWLEDGE_INVALID_INPUT", "employee_id 不能为空", 422)
            payload = {
                k: v for k, v in body.items() if k not in ("employee_id", "reason", "comment")
            }
            data = hub_mod.preview_export(
                db, tenant, employee_id, payload, scene_id=scene_id,
                user_id=_actor(context),
            )
            _audit_ok(
                db, request, context, action="knowledge.asset.export_preview",
                target_type="knowledge_scene", target_id=scene_id,
                after={
                    "employee_id": employee_id, "title": data.get("title"),
                    "filename": data.get("filename"), "size": data.get("size"),
                    "embedded_images": len(data.get("embedded_images") or []),
                    "skipped_images": len(data.get("skipped_images") or []),
                },
            )
            return _ok(request, data)

    # ============================================================ Agent 绑定资产授权
    @router.put("/api/ops/knowledge/scenes/{scene_id}/agent-bindings/{binding_id}/asset-auth")
    async def update_binding_asset_auth(
        scene_id: str, binding_id: str, request: Request,
    ) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.bind_agent", reauth=True, require_reason=True,
            )
            rows = db.query(
                "SELECT b.id, b.scene_id, b.employee_id, b.access_mode, b.status, b.retrieval_profile, "
                "b.created_by, b.created_at, b.revoked_at, b.revoked_by, COALESCE(e.name, '') "
                "FROM knowledge_scene_agent_binding b "
                "LEFT JOIN employee e ON e.id = b.employee_id AND e.tenant_id = b.tenant_id "
                "WHERE b.id = ? AND b.tenant_id = ? AND b.scene_id = ?",
                (binding_id, tenant, scene_id),
            )
            if not rows:
                raise O5Error("KNOWLEDGE_BINDING_NOT_FOUND", "Agent 绑定不存在", 404)
            row = rows[0]
            if str(row[4] or "") != "active":
                raise O5Error("KNOWLEDGE_BINDING_INACTIVE", "已撤销的绑定不可修改资产授权", 409)
            raw_auth = body.get("asset_auth") if isinstance(body.get("asset_auth"), dict) else body
            if not isinstance(raw_auth, dict):
                raise O5Error("ASSET_AUTH_CONFIG_INVALID", "asset_auth 必须为对象", 422)
            auth_payload = {k: v for k, v in raw_auth.items() if k not in ("reason", "comment")}
            normalized = hub_mod.normalize_asset_auth(auth_payload, strict=True)
            profile = loads(row[5], {})
            if not isinstance(profile, dict):
                profile = {}
            before_auth = hub_mod.binding_asset_auth(profile)
            profile["asset_auth"] = normalized
            from datetime import datetime, timezone

            now = datetime.now(timezone.utc).isoformat()
            db.execute(
                "UPDATE knowledge_scene_agent_binding SET retrieval_profile = ? "
                "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
                (
                    __import__("json").dumps(profile, ensure_ascii=False, default=str),
                    binding_id, tenant, scene_id,
                ),
            )
            _audit_ok(
                db, request, context, action="knowledge.agent_binding.asset_auth.update",
                target_type="knowledge_scene_agent_binding", target_id=binding_id,
                reason=reason,
                before={"employee_id": str(row[2]), "asset_auth": before_auth},
                after={"employee_id": str(row[2]), "asset_auth": normalized},
            )
            return _ok(request, {
                "id": str(row[0]),
                "scene_id": str(row[1]),
                "employee_id": str(row[2]),
                "access_mode": str(row[3] or "read"),
                "status": str(row[4] or "active"),
                "retrieval_profile": profile,
                "created_by": str(row[6] or ""),
                "created_at": row[7].isoformat() if hasattr(row[7], "isoformat") else str(row[7] or ""),
                "revoked_at": row[8].isoformat() if hasattr(row[8], "isoformat") else (str(row[8]) if row[8] else None),
                "revoked_by": str(row[9]) if row[9] else None,
                "employee_name": str(row[10] or ""),
                "updated_at": now,
            })

    return router


__all__ = ["create_ops_hub_router"]
