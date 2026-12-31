"""O5 WP16 运营端知识图谱 API（/api/ops/knowledge/graph/* 与场景下 /graph*）。

复用 ops_knowledge 的运营会话鉴权、ops.knowledge.read/manage 权限、原因/reauth/审计约定；
实体/关系/证据/合并拆分/邻域查询与 Agent 抽取配置均按 tenant+scene 隔离。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cangqing_product import knowledge_graph as graph_mod
from cangqing_product.knowledge_scenes import platform_tenant
from cangqing_product.ops import _ops_db
from cangqing_product.ops_knowledge import (
    _actor,
    _audit_ok,
    _auth,
    _json_body,
    _ok,
    _page,
)


def _config_summary(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "enabled": data.get("enabled"),
        "provider": data.get("provider"),
        "model": data.get("model"),
        "max_entities": data.get("max_entities"),
        "max_relations": data.get("max_relations"),
        "min_confidence": data.get("min_confidence"),
        "entity_types": len(data.get("entity_types") or []),
        "relation_types": len(data.get("relation_types") or []),
    }


def create_ops_graph_router() -> APIRouter:
    router = APIRouter()

    # ============================================================ 图谱抽取配置
    @router.get("/api/ops/knowledge/graph/config")
    async def get_graph_config(request: Request) -> JSONResponse:
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, graph_mod.get_graph_config(db))

    @router.put("/api/ops/knowledge/graph/config")
    async def put_graph_config(request: Request) -> JSONResponse:
        body = await _json_body(request)
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.manage", require_reason=True,
            )
            before = graph_mod.get_graph_config(db)
            patch = {k: v for k, v in body.items() if k not in ("reason", "comment")}
            data = graph_mod.save_graph_config(
                db, patch, actor=_actor(context), reason=reason,
            )
            _audit_ok(
                db, request, context, action="knowledge.graph.config.update",
                target_type="knowledge_graph_config", target_id="default",
                reason=reason, before=_config_summary(before), after=_config_summary(data),
            )
            return _ok(request, data)

    # ============================================================ 实体
    @router.get("/api/ops/knowledge/scenes/{scene_id}/graph/entities")
    async def list_entities(
        scene_id: str, request: Request,
        q: str = "", entity_type: str = "", status: str = "",
        review_status: str = "", source_kind: str = "", manual_locked: str = "",
        merged_into: str = "", only_published: str = "", knowledge_base_id: str = "",
        limit: str = "20", offset: str = "0",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            items, page = graph_mod.list_entities(
                db, tenant, scene_id, q=q, entity_type=entity_type, status=status,
                review_status=review_status, source_kind=source_kind,
                manual_locked=manual_locked, merged_into=merged_into,
                only_published=str(only_published or "").strip().lower() in ("1", "true", "yes"),
                knowledge_base_id=knowledge_base_id, limit=limit, offset=offset,
            )
            return _page(request, items, page)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/graph/entities")
    async def create_entity(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            data = graph_mod.create_entity(db, tenant, scene_id, _actor(context), body)
            _audit_ok(
                db, request, context, action="knowledge.graph.entity.create",
                target_type="kg_entity", target_id=data["id"],
                after={
                    "scene_id": scene_id, "name": data["name"],
                    "entity_type": data["entity_type"],
                    "canonical_key": data["canonical_key"], "status": data["status"],
                },
            )
            return _ok(request, data)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/graph/entities/{entity_id}")
    async def get_entity(
        scene_id: str, entity_id: str, request: Request, knowledge_base_id: str = "",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(
                request, graph_mod.get_entity_detail(db, tenant, scene_id, entity_id, knowledge_base_id),
            )

    @router.patch("/api/ops/knowledge/scenes/{scene_id}/graph/entities/{entity_id}")
    async def update_entity(
        scene_id: str, entity_id: str, request: Request, knowledge_base_id: str = "",
    ) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            before = graph_mod.get_entity_detail(db, tenant, scene_id, entity_id, knowledge_base_id)
            data = graph_mod.update_entity(
                db, tenant, scene_id, entity_id, _actor(context), body, knowledge_base_id,
            )
            _audit_ok(
                db, request, context, action="knowledge.graph.entity.update",
                target_type="kg_entity", target_id=entity_id,
                before={
                    "name": before.get("name"), "entity_type": before.get("entity_type"),
                    "canonical_key": before.get("canonical_key"),
                    "aliases": before.get("aliases"),
                    "manual_locked": before.get("manual_locked"),
                },
                after={
                    "name": data.get("name"), "entity_type": data.get("entity_type"),
                    "canonical_key": data.get("canonical_key"),
                    "aliases": data.get("aliases"),
                    "manual_locked": data.get("manual_locked"),
                },
            )
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/graph/entities/{entity_id}/actions")
    async def entity_action(
        scene_id: str, entity_id: str, request: Request, knowledge_base_id: str = "",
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
            data = graph_mod.entity_action(
                db, tenant, scene_id, entity_id, _actor(context), body, knowledge_base_id,
            )
            _audit_ok(
                db, request, context, action=f"knowledge.graph.entity.{action}",
                target_type="kg_entity", target_id=entity_id, reason=reason,
                after={"status": data.get("status"), "review_status": data.get("review_status")},
            )
            return _ok(request, data)

    # ============================================================ 关系
    @router.get("/api/ops/knowledge/scenes/{scene_id}/graph/relations")
    async def list_relations(
        scene_id: str, request: Request,
        q: str = "", relation_type: str = "", status: str = "",
        review_status: str = "", source_kind: str = "", manual_locked: str = "",
        entity_id: str = "", only_published: str = "", knowledge_base_id: str = "",
        limit: str = "20", offset: str = "0",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            items, page = graph_mod.list_relations(
                db, tenant, scene_id, q=q, relation_type=relation_type, status=status,
                review_status=review_status, source_kind=source_kind,
                manual_locked=manual_locked, entity_id=entity_id,
                only_published=str(only_published or "").strip().lower() in ("1", "true", "yes"),
                knowledge_base_id=knowledge_base_id, limit=limit, offset=offset,
            )
            return _page(request, items, page)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/graph/relations")
    async def create_relation(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            data = graph_mod.create_relation(db, tenant, scene_id, _actor(context), body)
            _audit_ok(
                db, request, context, action="knowledge.graph.relation.create",
                target_type="kg_relation", target_id=data["id"],
                after={
                    "scene_id": scene_id,
                    "source_entity_id": data["source_entity_id"],
                    "target_entity_id": data["target_entity_id"],
                    "relation_type": data["relation_type"], "status": data["status"],
                },
            )
            return _ok(request, data)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/graph/relations/{relation_id}")
    async def get_relation(
        scene_id: str, relation_id: str, request: Request, knowledge_base_id: str = "",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(
                request, graph_mod.get_relation_detail(db, tenant, scene_id, relation_id, knowledge_base_id),
            )

    @router.patch("/api/ops/knowledge/scenes/{scene_id}/graph/relations/{relation_id}")
    async def update_relation(
        scene_id: str, relation_id: str, request: Request, knowledge_base_id: str = "",
    ) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            before = graph_mod.get_relation_detail(db, tenant, scene_id, relation_id, knowledge_base_id)
            data = graph_mod.update_relation(
                db, tenant, scene_id, relation_id, _actor(context), body, knowledge_base_id,
            )
            _audit_ok(
                db, request, context, action="knowledge.graph.relation.update",
                target_type="kg_relation", target_id=relation_id,
                before={
                    "source_entity_id": before.get("source_entity_id"),
                    "target_entity_id": before.get("target_entity_id"),
                    "relation_type": before.get("relation_type"),
                    "manual_locked": before.get("manual_locked"),
                },
                after={
                    "source_entity_id": data.get("source_entity_id"),
                    "target_entity_id": data.get("target_entity_id"),
                    "relation_type": data.get("relation_type"),
                    "manual_locked": data.get("manual_locked"),
                },
            )
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/graph/relations/{relation_id}/actions")
    async def relation_action(
        scene_id: str, relation_id: str, request: Request, knowledge_base_id: str = "",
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
            data = graph_mod.relation_action(
                db, tenant, scene_id, relation_id, _actor(context), body, knowledge_base_id,
            )
            _audit_ok(
                db, request, context, action=f"knowledge.graph.relation.{action}",
                target_type="kg_relation", target_id=relation_id, reason=reason,
                after={"status": data.get("status"), "review_status": data.get("review_status")},
            )
            return _ok(request, data)

    # ============================================================ 证据
    @router.post("/api/ops/knowledge/scenes/{scene_id}/graph/evidence")
    async def add_evidence(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            data = graph_mod.add_evidence(db, tenant, scene_id, _actor(context), body)
            _audit_ok(
                db, request, context, action="knowledge.graph.evidence.add",
                target_type="kg_evidence", target_id=data["id"],
                after={
                    "scene_id": scene_id, "entity_id": data.get("entity_id"),
                    "relation_id": data.get("relation_id"),
                    "source_asset_id": data.get("source_asset_id"),
                    "source_type": data.get("source_type"),
                },
            )
            return _ok(request, data)

    # ============================================================ 合并/拆分
    @router.post("/api/ops/knowledge/scenes/{scene_id}/graph/merge")
    async def merge_entities(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.manage", require_reason=True, reauth=True,
            )
            if not str(body.get("reason") or "").strip():
                body = {**body, "reason": reason}
            data = graph_mod.merge_entities(
                db, tenant, scene_id, _actor(context), body,
            )
            _audit_ok(
                db, request, context, action="knowledge.graph.entity.merge",
                target_type="kg_entity", target_id=str(data.get("id") or ""),
                reason=reason,
                before={"source_entity_ids": body.get("source_entity_ids") or []},
                after=data.get("merge_summary") or {},
            )
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/graph/split")
    async def split_entity(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.manage", require_reason=True, reauth=True,
            )
            if not str(body.get("reason") or "").strip():
                body = {**body, "reason": reason}
            data = graph_mod.split_entity(db, tenant, scene_id, _actor(context), body)
            entity = data.get("entity") or {}
            _audit_ok(
                db, request, context, action="knowledge.graph.entity.split",
                target_type="kg_entity", target_id=str(entity.get("id") or ""),
                reason=reason,
                before={"source_entity_id": body.get("entity_id") or body.get("source_entity_id")},
                after={
                    "new_entity_id": entity.get("id"),
                    "name": entity.get("name"),
                    "migrated_relation_ids": data.get("migrated_relation_ids") or [],
                },
            )
            return _ok(request, data)

    # ============================================================ 教材结构规则图谱 / 批量审核
    @router.post("/api/ops/knowledge/scenes/{scene_id}/graph/build-structure")
    async def build_structure(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request) if await request.body() else {}
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            data = graph_mod.build_structure_graph(
                db, tenant, scene_id, _actor(context), body,
            )
            _audit_ok(
                db, request, context, action="knowledge.graph.build_structure",
                target_type="knowledge_scene", target_id=scene_id,
                after={
                    "documents": data.get("documents"),
                    "entities_created": data.get("entities_created"),
                    "entities_skipped": data.get("entities_skipped"),
                    "relations_created": data.get("relations_created"),
                    "relations_skipped": data.get("relations_skipped"),
                    "evidence_created": data.get("evidence_created"),
                },
            )
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/graph/batch-action")
    async def batch_action(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        action = str(body.get("action") or "").strip().lower()
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.manage", require_reason=True,
                reauth=action in ("publish", "approve_publish", "archive"),
            )
            if not str(body.get("reason") or "").strip():
                body = {**body, "reason": reason}
            data = graph_mod.batch_graph_action(
                db, tenant, scene_id, _actor(context), body,
            )
            _audit_ok(
                db, request, context, action="knowledge.graph.batch_action",
                target_type="knowledge_scene", target_id=scene_id, reason=reason,
                after={
                    "kind": data.get("kind"), "action": data.get("action"),
                    "total": data.get("total"), "succeeded": data.get("succeeded"),
                    "failed": data.get("failed"), "skipped": data.get("skipped"),
                },
            )
            return _ok(request, data)

    # ============================================================ 图谱查询/邻域
    @router.get("/api/ops/knowledge/scenes/{scene_id}/graph/query")
    async def query_graph(
        scene_id: str, request: Request,
        q: str = "", entity_type: str = "", relation_type: str = "",
        status: str = "", source_kind: str = "", only_published: str = "",
        knowledge_base_id: str = "", limit: str = "50",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            data = graph_mod.query_graph(
                db, tenant, scene_id, q=q, entity_type=entity_type,
                relation_type=relation_type, status=status, source_kind=source_kind,
                only_published=str(only_published or "").strip().lower() in ("1", "true", "yes"),
                knowledge_base_id=knowledge_base_id, limit=limit,
            )
            return _ok(request, data)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/graph/neighborhood/{entity_id}")
    async def neighborhood(
        scene_id: str, entity_id: str, request: Request,
        depth: str = "1", only_published: str = "", relation_types: str = "",
        limit: str = "200", knowledge_base_id: str = "",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            data = graph_mod.get_neighborhood(
                db, tenant, scene_id, entity_id, depth=depth,
                only_published=str(only_published or "").strip().lower() in ("1", "true", "yes"),
                relation_types=relation_types, knowledge_base_id=knowledge_base_id, limit=limit,
            )
            return _ok(request, data)

    # ============================================================ 抽取任务
    @router.post("/api/ops/knowledge/scenes/{scene_id}/graph/extract")
    async def trigger_extract(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request) if await request.body() else {}
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            data = graph_mod.enqueue_graph_extract(
                db, tenant, scene_id, _actor(context), body,
            )
            _audit_ok(
                db, request, context, action="knowledge.graph.extract",
                target_type="knowledge_scene", target_id=scene_id,
                after={
                    "job_id": data.get("job_id"), "status": data.get("status"),
                    "provider": data.get("provider"), "model": data.get("model"),
                },
            )
            return _ok(request, data)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/graph/extracts")
    async def list_extracts(
        scene_id: str, request: Request, limit: str = "20", knowledge_base_id: str = "",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(
                request,
                graph_mod.list_graph_extract_jobs(db, tenant, scene_id, knowledge_base_id=knowledge_base_id, limit=limit),
            )

    return router


__all__ = ["create_ops_graph_router"]
