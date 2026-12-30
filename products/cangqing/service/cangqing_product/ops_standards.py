"""O5 WP13 运营端标准知识、教材目录树与章节结构 API（/api/ops/knowledge/*）。

复用 ops_knowledge 的运营会话鉴权、ops.knowledge.read/manage 权限、原因/reauth/审计约定。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cangqing_product import knowledge_standards as standards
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


def create_ops_standards_router() -> APIRouter:
    router = APIRouter()

    # ============================================================ 场景文档（供标准绑定/教材树选择）
    @router.get("/api/ops/knowledge/scenes/{scene_id}/documents")
    async def list_scene_documents(
        scene_id: str, request: Request,
        q: str = "", status: str = "", limit: str = "50", offset: str = "0",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            items, page = standards.list_scene_documents(
                db, tenant, scene_id, q=q, status=status, limit=limit, offset=offset,
            )
            return _page(request, items, page)

    # ============================================================ 标准知识
    @router.get("/api/ops/knowledge/scenes/{scene_id}/standards")
    async def list_standards(
        scene_id: str, request: Request,
        standard_type: str = "", status: str = "", review_status: str = "",
        document_id: str = "", q: str = "", effective: str = "",
        limit: str = "20", offset: str = "0",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            items, page = standards.list_standards(
                db, tenant, scene_id, standard_type=standard_type, status=status,
                review_status=review_status, document_id=document_id, q=q,
                effective=effective, limit=limit, offset=offset,
            )
            return _page(request, items, page)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/standards")
    async def create_standard(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            data = standards.create_standard(db, tenant, scene_id, _actor(context), body)
            _audit_ok(
                db, request, context, action="knowledge.standard.create",
                target_type="knowledge_standard", target_id=data["id"],
                after={
                    "scene_id": scene_id, "title": data["title"],
                    "standard_type": data["standard_type"],
                    "document_id": data["document_id"], "status": data["status"],
                },
            )
            return _ok(request, data)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/standards/{standard_id}")
    async def get_standard(scene_id: str, standard_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, standards.get_standard_detail(db, tenant, scene_id, standard_id))

    @router.patch("/api/ops/knowledge/scenes/{scene_id}/standards/{standard_id}")
    async def update_standard(
        scene_id: str, standard_id: str, request: Request,
    ) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            before = standards.get_standard_detail(db, tenant, scene_id, standard_id)
            data = standards.update_standard(
                db, tenant, scene_id, standard_id, _actor(context), body,
            )
            _audit_ok(
                db, request, context, action="knowledge.standard.update",
                target_type="knowledge_standard", target_id=standard_id,
                before={
                    "title": before.get("title"), "scope": before.get("scope"),
                    "effective_from": before.get("effective_from"),
                    "effective_to": before.get("effective_to"),
                    "document_id": before.get("document_id"),
                },
                after={
                    "title": data.get("title"), "scope": data.get("scope"),
                    "effective_from": data.get("effective_from"),
                    "effective_to": data.get("effective_to"),
                    "document_id": data.get("document_id"),
                },
            )
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/standards/{standard_id}/actions")
    async def standard_action(
        scene_id: str, standard_id: str, request: Request,
    ) -> JSONResponse:
        body = await _json_body(request)
        action = str(body.get("action") or "").strip().lower()
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.manage", require_reason=True,
                reauth=action in ("publish", "archive"),
            )
            if not str(body.get("reason") or "").strip():
                body = {**body, "reason": reason}
            data = standards.standard_action(
                db, tenant, scene_id, standard_id, _actor(context), body,
            )
            _audit_ok(
                db, request, context, action=f"knowledge.standard.{action}",
                target_type="knowledge_standard", target_id=str(data.get("id") or standard_id),
                reason=reason,
                after={
                    "source_standard_id": standard_id, "status": data.get("status"),
                    "review_status": data.get("review_status"),
                    "version": data.get("version"),
                },
            )
            return _ok(request, data)

    # ============================================================ 教材目录树与章节
    @router.get("/api/ops/knowledge/scenes/{scene_id}/textbooks/tree")
    async def textbook_tree(scene_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, standards.get_textbook_tree(db, tenant, scene_id))

    @router.post("/api/ops/knowledge/scenes/{scene_id}/documents/classify")
    async def classify_scene_documents(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request) if await request.body() else {}
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            data = standards.classify_scene_documents(
                db, tenant, scene_id, _actor(context), force=bool(body.get("force")),
            )
            _audit_ok(
                db, request, context, action="knowledge.document.classify_bulk",
                target_type="knowledge_scene", target_id=scene_id,
                after={"documents_total": data.get("documents_total"),
                       "classified": data.get("classified"), "skipped": data.get("skipped")},
            )
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/documents/{document_id}/classify")
    async def classify_document(
        scene_id: str, document_id: str, request: Request,
    ) -> JSONResponse:
        body = await _json_body(request) if await request.body() else {}
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            data = standards.classify_document(
                db, tenant, scene_id, document_id, _actor(context),
                mode=str(body.get("mode") or "auto"),
                directory_id=str(body.get("directory_id") or ""),
                force=bool(body.get("force")),
            )
            _audit_ok(
                db, request, context, action="knowledge.document.classify",
                target_type="knowledge_scene_document", target_id=document_id,
                after={
                    "mode": data.get("mode"), "classified": data.get("classified"),
                    "directory_id": data.get("directory_id"),
                    "directory_path": data.get("directory_path"),
                    "reason": data.get("reason"),
                },
            )
            return _ok(request, data)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/documents/{document_id}/chapters")
    async def list_document_chapters(
        scene_id: str, document_id: str, request: Request, version_id: str = "",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(
                request,
                standards.list_document_chapters(db, tenant, scene_id, document_id, version_id),
            )

    @router.post("/api/ops/knowledge/scenes/{scene_id}/documents/{document_id}/chapters/rebuild")
    async def rebuild_document_chapters(
        scene_id: str, document_id: str, request: Request,
    ) -> JSONResponse:
        body = await _json_body(request) if await request.body() else {}
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            data = standards.rebuild_document_chapters(
                db, tenant, scene_id, document_id,
                str(body.get("version_id") or ""), actor=_actor(context),
            )
            _audit_ok(
                db, request, context, action="knowledge.chapter.rebuild",
                target_type="knowledge_scene_document", target_id=document_id,
                after={"document_version_id": data.get("document_version_id"),
                       "chapter_count": data.get("chapter_count"),
                       "source": data.get("source")},
            )
            return _ok(request, data)

    return router


__all__ = ["create_ops_standards_router"]
