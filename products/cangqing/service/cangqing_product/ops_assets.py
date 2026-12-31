"""O5 WP12 运营端统一资产/目录/审核/关系/来源 API（/api/ops/knowledge/*）。

复用 ops_knowledge 的运营会话鉴权、权限码（read/manage）、原因/审计约定。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cangqing_product import knowledge_assets as assets
from cangqing_product.knowledge_scenes import O5Error, platform_tenant
from cangqing_product.ops import _ops_db
from cangqing_product.ops_knowledge import (
    _actor,
    _audit_ok,
    _auth,
    _json_body,
    _ok,
    _page,
)




def _require_knowledge_base_id(value: str) -> str:
    base_id = str(value or "").strip()
    if not base_id:
        raise O5Error("KNOWLEDGE_BASE_REQUIRED", "资产操作必须明确指定知识库", 422)
    return base_id


def create_ops_assets_router() -> APIRouter:
    router = APIRouter()

    # ============================================================ directories
    @router.get("/api/ops/knowledge/scenes/{scene_id}/directories")
    async def list_directories(
        scene_id: str, request: Request, knowledge_base_id: str = "",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, assets.list_directories(
                db, tenant, scene_id, knowledge_base_id=knowledge_base_id,
            ))

    @router.post("/api/ops/knowledge/scenes/{scene_id}/directories")
    async def create_directory(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            data = assets.create_directory(
                db, tenant, scene_id, _actor(context), body,
                str(body.get("knowledge_base_id") or "").strip(),
            )
            _audit_ok(db, request, context, action="knowledge.directory.create",
                      target_type="knowledge_directory", target_id=data["id"],
                      after={"scene_id": scene_id, "name": data["name"], "parent_id": data["parent_id"]})
            return _ok(request, data)

    @router.patch("/api/ops/knowledge/scenes/{scene_id}/directories/{directory_id}")
    async def update_directory(
        scene_id: str, directory_id: str, request: Request, knowledge_base_id: str = "",
    ) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            data = assets.update_directory(
                db, tenant, scene_id, directory_id, _actor(context), body, knowledge_base_id,
            )
            _audit_ok(db, request, context, action="knowledge.directory.update",
                      target_type="knowledge_directory", target_id=directory_id,
                      after={"scene_id": scene_id, "name": data["name"], "parent_id": data["parent_id"]})
            return _ok(request, data)

    @router.delete("/api/ops/knowledge/scenes/{scene_id}/directories/{directory_id}")
    async def delete_directory(
        scene_id: str, directory_id: str, request: Request, knowledge_base_id: str = "",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(db, request, "ops.knowledge.manage", require_reason=True)
            data = assets.delete_directory(db, tenant, scene_id, directory_id, knowledge_base_id)
            _audit_ok(db, request, context, action="knowledge.directory.delete",
                      target_type="knowledge_directory", target_id=directory_id,
                      reason=reason, before={"scene_id": scene_id})
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/directories/{directory_id}/assets")
    async def link_directory_asset(
        scene_id: str, directory_id: str, request: Request, knowledge_base_id: str = "",
    ) -> JSONResponse:
        body = await _json_body(request)
        asset_id = str(body.get("asset_id") or "").strip()
        if not asset_id:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "asset_id 不能为空", 422)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            data = assets.link_asset_to_directory(
                db, tenant, scene_id, directory_id, asset_id, _actor(context), knowledge_base_id,
            )
            if not data.get("replayed"):
                _audit_ok(db, request, context, action="knowledge.directory.link_asset",
                          target_type="knowledge_directory", target_id=directory_id,
                          after={"scene_id": scene_id, "asset_id": asset_id})
            return _ok(request, data)

    @router.delete("/api/ops/knowledge/scenes/{scene_id}/directories/{directory_id}/assets/{asset_id}")
    async def unlink_directory_asset(
        scene_id: str, directory_id: str, asset_id: str, request: Request, knowledge_base_id: str = "",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            data = assets.unlink_asset_from_directory(
                db, tenant, scene_id, directory_id, asset_id, knowledge_base_id,
            )
            _audit_ok(db, request, context, action="knowledge.directory.unlink_asset",
                      target_type="knowledge_directory", target_id=directory_id,
                      after={"scene_id": scene_id, "asset_id": asset_id})
            return _ok(request, data)

    # ============================================================ assets
    @router.get("/api/ops/knowledge/scenes/{scene_id}/assets")
    async def list_assets(
        scene_id: str, request: Request,
        asset_type: str = "", status: str = "", review_status: str = "",
        directory_id: str = "", q: str = "", limit: str = "20", offset: str = "0",
        knowledge_base_id: str = "",
    ) -> JSONResponse:
        knowledge_base_id = _require_knowledge_base_id(knowledge_base_id)
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            items, page = assets.list_assets(
                db, tenant, scene_id, asset_type=asset_type, status=status,
                knowledge_base_id=knowledge_base_id,
                review_status=review_status, directory_id=directory_id, q=q,
                limit=limit, offset=offset,
            )
            return _page(request, items, page)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/assets")
    async def create_asset(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            data = assets.create_asset_manual(db, tenant, scene_id, _actor(context), body)
            _audit_ok(db, request, context, action="knowledge.asset.create",
                      target_type="knowledge_asset", target_id=data["id"],
                      after={"scene_id": scene_id, "asset_type": data["asset_type"], "title": data["title"]})
            return _ok(request, data)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/assets/{asset_id}")
    async def get_asset(scene_id: str, asset_id: str, request: Request, knowledge_base_id: str = "") -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            base_id = _require_knowledge_base_id(knowledge_base_id)
            return _ok(request, assets.get_asset_detail(db, tenant, scene_id, asset_id, base_id))

    @router.patch("/api/ops/knowledge/scenes/{scene_id}/assets/{asset_id}")
    async def update_asset(scene_id: str, asset_id: str, request: Request, knowledge_base_id: str = "") -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            base_id = _require_knowledge_base_id(knowledge_base_id)
            before = assets.get_asset_detail(db, tenant, scene_id, asset_id, base_id)
            data = assets.update_asset(db, tenant, scene_id, asset_id, _actor(context), body, base_id)
            _audit_ok(db, request, context, action="knowledge.asset.update",
                      target_type="knowledge_asset", target_id=asset_id,
                      before={"title": before.get("title"), "status": before.get("status"),
                              "review_status": before.get("review_status")},
                      after={"title": data.get("title"), "status": data.get("status"),
                             "review_status": data.get("review_status")})
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/assets/{asset_id}/reviews")
    async def add_asset_review(scene_id: str, asset_id: str, request: Request, knowledge_base_id: str = "") -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(db, request, "ops.knowledge.manage", require_reason=True)
            if not str(body.get("reason") or "").strip():
                body = {**body, "reason": reason}
            base_id = _require_knowledge_base_id(knowledge_base_id)
            data = assets.add_asset_review(db, tenant, scene_id, asset_id, _actor(context), body, base_id)
            _audit_ok(db, request, context, action="knowledge.asset.review",
                      target_type="knowledge_asset", target_id=asset_id,
                      reason=reason, after={"action": data["action"], "status": data["status"]})
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/assets/{asset_id}/relations")
    async def add_asset_relation(scene_id: str, asset_id: str, request: Request, knowledge_base_id: str = "") -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            base_id = _require_knowledge_base_id(knowledge_base_id)
            data = assets.add_asset_relation(db, tenant, scene_id, asset_id, _actor(context), body, base_id)
            _audit_ok(db, request, context, action="knowledge.asset.relation.create",
                      target_type="knowledge_asset", target_id=asset_id,
                      after={"scene_id": scene_id, "relation_id": data["id"],
                             "to_asset_id": data["to_asset_id"], "relation_type": data["relation_type"]})
            return _ok(request, data)

    @router.delete("/api/ops/knowledge/scenes/{scene_id}/assets/{asset_id}/relations/{relation_id}")
    async def delete_asset_relation(scene_id: str, asset_id: str, relation_id: str, request: Request, knowledge_base_id: str = "") -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            base_id = _require_knowledge_base_id(knowledge_base_id)
            data = assets.delete_asset_relation(db, tenant, scene_id, asset_id, relation_id, base_id)
            _audit_ok(db, request, context, action="knowledge.asset.relation.delete",
                      target_type="knowledge_asset", target_id=asset_id,
                      before={"relation_id": relation_id})
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/assets/{asset_id}/sources")
    async def add_asset_source(scene_id: str, asset_id: str, request: Request, knowledge_base_id: str = "") -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            base_id = _require_knowledge_base_id(knowledge_base_id)
            data = assets.add_asset_source(db, tenant, scene_id, asset_id, body, base_id)
            _audit_ok(db, request, context, action="knowledge.asset.source.create",
                      target_type="knowledge_asset", target_id=asset_id,
                      after={"scene_id": scene_id, "source_id": data["id"], "source_type": data["source_type"]})
            return _ok(request, data)

    return router


__all__ = ["create_ops_assets_router"]
