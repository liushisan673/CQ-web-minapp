"""O5 WP15 运营端试题与试卷库 API（/api/ops/knowledge/exams/* 与场景下 /papers*、/questions*）。

复用 ops_knowledge 的运营会话鉴权、ops.knowledge.read/manage 权限、原因/reauth/审计约定；
试卷原始文件经授权下载接口读取，不直接暴露对象存储 blob_key。
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse

from cangqing_product import knowledge_exams as exams_mod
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


def _config_summary(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "question_types": len(data.get("question_types") or []),
        "difficulties": len(data.get("difficulties") or []),
        "subjects": len(data.get("subjects") or []),
        "exam_types": len(data.get("exam_types") or []),
        "import": {
            "max_questions": (data.get("import") or {}).get("max_questions"),
            "max_file_size_mb": (data.get("import") or {}).get("max_file_size_mb"),
            "allowed_extensions": (data.get("import") or {}).get("allowed_extensions") or [],
            "auto_extract_enabled": (data.get("import") or {}).get("auto_extract_enabled"),
        },
    }


def create_ops_exams_router() -> APIRouter:
    router = APIRouter()

    # ============================================================ 试卷库配置
    @router.get("/api/ops/knowledge/exams/config")
    async def get_exam_config(request: Request) -> JSONResponse:
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, exams_mod.get_exam_config(db))

    @router.put("/api/ops/knowledge/exams/config")
    async def put_exam_config(request: Request) -> JSONResponse:
        body = await _json_body(request)
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.manage", require_reason=True,
            )
            before = exams_mod.get_exam_config(db)
            patch = {k: v for k, v in body.items() if k not in ("reason", "comment")}
            data = exams_mod.save_exam_config(
                db, patch, actor=_actor(context), reason=reason,
            )
            _audit_ok(
                db, request, context, action="knowledge.exam.config.update",
                target_type="knowledge_exam_config", target_id="default",
                reason=reason, before=_config_summary(before), after=_config_summary(data),
            )
            return _ok(request, data)

    # ============================================================ 试卷
    @router.get("/api/ops/knowledge/scenes/{scene_id}/papers")
    async def list_papers(
        scene_id: str, request: Request,
        q: str = "", year: str = "", region: str = "", exam_type: str = "",
        subject: str = "", stage: str = "", grade: str = "", status: str = "",
        review_status: str = "", knowledge_base_id: str = "", limit: str = "20", offset: str = "0",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            items, page = exams_mod.list_papers(
                db, tenant, scene_id, q=q, year=year, region=region,
                exam_type=exam_type, subject=subject, stage=stage, grade=grade,
                status=status, review_status=review_status, knowledge_base_id=knowledge_base_id, limit=limit, offset=offset,
            )
            return _page(request, items, page)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/papers/facets")
    async def paper_facets(scene_id: str, request: Request, knowledge_base_id: str = "") -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, exams_mod.get_paper_facets(db, tenant, scene_id, knowledge_base_id))

    @router.post("/api/ops/knowledge/scenes/{scene_id}/papers")
    async def create_paper(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            data = exams_mod.create_paper(db, tenant, scene_id, _actor(context), body)
            _audit_ok(
                db, request, context, action="knowledge.exam.paper.create",
                target_type="knowledge_exam_paper", target_id=data["id"],
                after={
                    "scene_id": scene_id, "title": data["title"], "year": data["year"],
                    "region": data["region"], "exam_type": data["exam_type"],
                    "subject": data["subject"], "status": data["status"],
                },
            )
            return _ok(request, data)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/papers/{paper_id}")
    async def get_paper(scene_id: str, paper_id: str, request: Request, knowledge_base_id: str = "") -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, exams_mod.get_paper_detail(db, tenant, scene_id, paper_id, knowledge_base_id))

    @router.patch("/api/ops/knowledge/scenes/{scene_id}/papers/{paper_id}")
    async def update_paper(
        scene_id: str, paper_id: str, request: Request, knowledge_base_id: str = "",
    ) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            before = exams_mod.get_paper_detail(db, tenant, scene_id, paper_id, knowledge_base_id)
            data = exams_mod.update_paper(
                db, tenant, scene_id, paper_id, _actor(context), body, knowledge_base_id,
            )
            _audit_ok(
                db, request, context, action="knowledge.exam.paper.update",
                target_type="knowledge_exam_paper", target_id=paper_id,
                before={
                    "title": before.get("title"), "year": before.get("year"),
                    "region": before.get("region"), "exam_type": before.get("exam_type"),
                    "subject": before.get("subject"),
                },
                after={
                    "title": data.get("title"), "year": data.get("year"),
                    "region": data.get("region"), "exam_type": data.get("exam_type"),
                    "subject": data.get("subject"),
                },
            )
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/papers/{paper_id}/file")
    async def upload_paper_file(
        scene_id: str, paper_id: str, request: Request, file: UploadFile = File(...),
        knowledge_base_id: str = Form(""),
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            config = exams_mod.get_exam_config(db)
            max_bytes = int(config["import"]["max_file_size_mb"]) * 1024 * 1024
            raw = await file.read(max_bytes + 1)
            data = exams_mod.upload_paper_file(
                db, tenant, scene_id, paper_id, _actor(context),
                raw=raw, file_name=file.filename or "", knowledge_base_id=knowledge_base_id,
            )
            _audit_ok(
                db, request, context, action="knowledge.exam.paper.upload_file",
                target_type="knowledge_exam_paper", target_id=paper_id,
                after={
                    "scene_id": scene_id, "source_file_name": data.get("source_file_name"),
                    "source_sha256": data.get("source_sha256"),
                    "source_file_size": data.get("source_file_size"),
                },
            )
            return _ok(request, data)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/papers/{paper_id}/file")
    async def download_paper_file(
        scene_id: str, paper_id: str, request: Request, knowledge_base_id: str = "",
    ) -> StreamingResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            stream, file_name, mime, _size = exams_mod.paper_file_stream(
                db, tenant, scene_id, paper_id, knowledge_base_id,
            )
        encoded = quote(file_name)
        ascii_name = "".join(
            ch if ord(ch) < 128 and ch not in '"\\' else "_" for ch in file_name
        ) or "paper"
        disposition = f'inline; filename="{ascii_name}"; filename*=UTF-8\'\'{encoded}'
        return StreamingResponse(
            stream, media_type=mime,
            headers={
                "Content-Disposition": disposition,
                "Cache-Control": "private, max-age=300",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.post("/api/ops/knowledge/scenes/{scene_id}/papers/{paper_id}/actions")
    async def paper_action(
        scene_id: str, paper_id: str, request: Request, knowledge_base_id: str = "",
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
            data = exams_mod.paper_action(
                db, tenant, scene_id, paper_id, _actor(context), body, knowledge_base_id,
            )
            _audit_ok(
                db, request, context, action=f"knowledge.exam.paper.{action}",
                target_type="knowledge_exam_paper", target_id=paper_id, reason=reason,
                after={"status": data.get("status"), "review_status": data.get("review_status")},
            )
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/papers/{paper_id}/auto-extract")
    async def auto_extract_paper(
        scene_id: str, paper_id: str, request: Request, knowledge_base_id: str = "",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.manage")
            return _ok(request, exams_mod.auto_extract_paper(db, tenant, scene_id, paper_id, knowledge_base_id))

    # ============================================================ 试题
    @router.get("/api/ops/knowledge/scenes/{scene_id}/questions")
    async def list_questions(
        scene_id: str, request: Request,
        q: str = "", paper_id: str = "", standalone: str = "",
        question_type: str = "", difficulty: str = "", status: str = "",
        review_status: str = "", knowledge_point: str = "", knowledge_base_id: str = "",
        limit: str = "20", offset: str = "0",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            items, page = exams_mod.list_questions(
                db, tenant, scene_id, q=q, paper_id=paper_id,
                standalone=str(standalone or "").strip().lower() in ("1", "true", "yes"),
                question_type=question_type, difficulty=difficulty, status=status,
                review_status=review_status, knowledge_point=knowledge_point,
                knowledge_base_id=knowledge_base_id, limit=limit, offset=offset,
            )
            return _page(request, items, page)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/questions")
    async def create_question(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            data = exams_mod.create_question(db, tenant, scene_id, _actor(context), body)
            _audit_ok(
                db, request, context, action="knowledge.exam.question.create",
                target_type="knowledge_exam_question", target_id=data["id"],
                after={
                    "scene_id": scene_id, "paper_id": data["paper_id"],
                    "question_no": data["question_no"],
                    "question_type": data["question_type"],
                    "status": data["status"],
                },
            )
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/questions/import")
    async def import_questions(scene_id: str, request: Request) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.manage", require_reason=True,
            )
            data = exams_mod.import_questions_json(
                db, tenant, scene_id, _actor(context), body,
            )
            _audit_ok(
                db, request, context, action="knowledge.exam.question.import",
                target_type="knowledge_exam_paper" if data.get("paper_id") else "knowledge_scene",
                target_id=str(data.get("paper_id") or scene_id), reason=reason,
                after={
                    "scene_id": scene_id, "paper_id": data.get("paper_id"),
                    "mode": data.get("mode"), "total": data.get("total"),
                    "created": data.get("created"), "updated": data.get("updated"),
                    "skipped": data.get("skipped"),
                },
            )
            return _ok(request, data)

    @router.get("/api/ops/knowledge/scenes/{scene_id}/questions/{question_id}")
    async def get_question(
        scene_id: str, question_id: str, request: Request, knowledge_base_id: str = "",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(
                request, exams_mod.get_question_detail(db, tenant, scene_id, question_id, knowledge_base_id),
            )

    @router.patch("/api/ops/knowledge/scenes/{scene_id}/questions/{question_id}")
    async def update_question(
        scene_id: str, question_id: str, request: Request, knowledge_base_id: str = "",
    ) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            before = exams_mod.get_question_detail(db, tenant, scene_id, question_id, knowledge_base_id)
            data = exams_mod.update_question(
                db, tenant, scene_id, question_id, _actor(context), body, knowledge_base_id,
            )
            _audit_ok(
                db, request, context, action="knowledge.exam.question.update",
                target_type="knowledge_exam_question", target_id=question_id,
                before={
                    "question_no": before.get("question_no"),
                    "question_type": before.get("question_type"),
                    "difficulty": before.get("difficulty"),
                    "score": before.get("score"),
                },
                after={
                    "question_no": data.get("question_no"),
                    "question_type": data.get("question_type"),
                    "difficulty": data.get("difficulty"),
                    "score": data.get("score"),
                },
            )
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/questions/{question_id}/actions")
    async def question_action(
        scene_id: str, question_id: str, request: Request, knowledge_base_id: str = "",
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
            data = exams_mod.question_action(
                db, tenant, scene_id, question_id, _actor(context), body, knowledge_base_id,
            )
            _audit_ok(
                db, request, context, action=f"knowledge.exam.question.{action}",
                target_type="knowledge_exam_question", target_id=question_id, reason=reason,
                after={"status": data.get("status"), "review_status": data.get("review_status")},
            )
            return _ok(request, data)

    return router


__all__ = ["create_ops_exams_router"]
