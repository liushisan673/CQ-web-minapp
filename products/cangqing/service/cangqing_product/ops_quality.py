"""O5 WP13 运营端文档质量治理 API（/api/ops/knowledge/quality/* 与场景下 /quality/*）。

- 质量规则配置：GET/PUT /api/ops/knowledge/quality/config；
- 质检任务：POST/GET 场景下 /quality/checks（复用 background_job，异步执行）；
- 问题清单与处置复核：/quality/issues、/quality/issues/{id}/dispose；
- 全部写操作要求 ops.knowledge.manage、原因（X-Ops-Reason）、审计；处置复核记录只增。
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cangqing_product import knowledge_quality as quality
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


def create_ops_quality_router() -> APIRouter:
    router = APIRouter()

    # ============================================================ 质量规则配置
    @router.get("/api/ops/knowledge/quality/config")
    async def get_quality_config(request: Request) -> JSONResponse:
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, quality.get_quality_settings(db))

    @router.put("/api/ops/knowledge/quality/config")
    async def put_quality_config(request: Request) -> JSONResponse:
        body = await _json_body(request)
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.manage", require_reason=True,
            )
            before = quality.get_quality_settings(db)
            patch = {k: v for k, v in body.items() if k not in ("reason", "comment")}
            data = quality.save_quality_settings(
                db, patch, actor=_actor(context), reason=reason,
            )
            _audit_ok(
                db, request, context, action="knowledge.quality.config.update",
                target_type="knowledge_quality_config", target_id="default",
                reason=reason,
                before={"enabled": before.get("enabled"), "rules": before.get("rules")},
                after={"enabled": data.get("enabled"), "rules": data.get("rules")},
            )
            return _ok(request, data)

    # ============================================================ 质量看板
    @router.get("/api/ops/knowledge/scenes/{scene_id}/quality/summary")
    async def quality_summary(scene_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, quality.quality_summary(db, tenant, scene_id))

    # ============================================================ 质检任务
    @router.get("/api/ops/knowledge/scenes/{scene_id}/quality/checks")
    async def list_quality_checks(
        scene_id: str, request: Request,
        status: str = "", limit: str = "20", offset: str = "0",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            items, page = quality.list_quality_runs(
                db, tenant, scene_id, status=status, limit=limit, offset=offset,
            )
            return _page(request, items, page)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/quality/checks")
    async def create_quality_check(scene_id: str, request: Request) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            data = quality.create_quality_run(db, tenant, scene_id, _actor(context))
            _audit_ok(
                db, request, context, action="knowledge.quality.check.create",
                target_type="knowledge_quality_run", target_id=data["id"],
                after={"scene_id": scene_id, "status": data["status"], "job_id": data.get("job_id")},
            )
            return _ok(request, data)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/quality/checks/{run_id}")
    async def get_quality_check(
        scene_id: str, run_id: str, request: Request,
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, quality.get_quality_run(db, tenant, scene_id, run_id))

    # ============================================================ 问题清单与处置
    @router.get("/api/ops/knowledge/scenes/{scene_id}/quality/issues")
    async def list_quality_issues(
        scene_id: str, request: Request,
        status: str = "", issue_type: str = "", severity: str = "",
        document_id: str = "", q: str = "", limit: str = "20", offset: str = "0",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            items, page = quality.list_quality_issues(
                db, tenant, scene_id, status=status, issue_type=issue_type,
                severity=severity, document_id=document_id, q=q,
                limit=limit, offset=offset,
            )
            return _page(request, items, page)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/quality/issues/{issue_id}")
    async def get_quality_issue(
        scene_id: str, issue_id: str, request: Request,
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, quality.get_quality_issue(db, tenant, scene_id, issue_id))

    @router.post("/api/ops/knowledge/scenes/{scene_id}/quality/issues/{issue_id}/dispose")
    async def dispose_quality_issue(
        scene_id: str, issue_id: str, request: Request,
    ) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.manage", require_reason=True,
            )
            if not str(body.get("reason") or "").strip():
                body = {**body, "reason": reason}
            before = quality.get_quality_issue(db, tenant, scene_id, issue_id)
            data = quality.dispose_quality_issue(
                db, tenant, scene_id, issue_id, _actor(context), body,
            )
            _audit_ok(
                db, request, context, action="knowledge.quality.issue.dispose",
                target_type="knowledge_quality_issue", target_id=issue_id,
                reason=reason,
                before={"status": before.get("status")},
                after={"status": data.get("status"), "action": body.get("action")},
            )
            return _ok(request, data)

    return router


__all__ = ["create_ops_quality_router"]
