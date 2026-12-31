"""O5 WP14 运营端图片素材库 API（/api/ops/knowledge/* 与场景下 /images*）。

复用 ops_knowledge 的运营会话鉴权、ops.knowledge.read/manage 权限、原因/reauth/审计约定；
图片内容经授权读取接口返回，不直接暴露对象存储 blob_key。
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse

from cangqing_product import knowledge_images as images_mod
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


def _parse_json_object(raw: Any, field: str) -> dict[str, Any]:
    text = str(raw or "").strip()
    if not text:
        return {}
    from cangqing_product.knowledge_scenes import loads

    parsed = loads(text, None)
    if not isinstance(parsed, dict):
        raise O5Error("KNOWLEDGE_INVALID_INPUT", f"{field} 必须为 JSON 对象", 422)
    return parsed


def _with_content_url(scene_id: str, item: dict[str, Any]) -> dict[str, Any]:
    out = dict(item)
    base_id = str(item.get("knowledge_base_id") or "")
    out["content_url"] = f"/api/ops/knowledge/scenes/{scene_id}/images/{item['id']}/content?knowledge_base_id={quote(base_id)}"
    return out


def create_ops_images_router() -> APIRouter:
    router = APIRouter()

    # ============================================================ 处理配置
    @router.get("/api/ops/knowledge/images/config")
    async def get_image_config(request: Request) -> JSONResponse:
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, images_mod.get_image_processing_settings(db))

    @router.put("/api/ops/knowledge/images/config")
    async def put_image_config(request: Request) -> JSONResponse:
        body = await _json_body(request)
        with _ops_db() as db:
            context, reason = _auth(
                db, request, "ops.knowledge.manage", require_reason=True,
            )
            before = images_mod.get_image_processing_settings(db)
            patch = {k: v for k, v in body.items() if k not in ("reason", "comment")}
            data = images_mod.save_image_processing_settings(
                db, patch, actor=_actor(context), reason=reason,
            )
            _audit_ok(
                db, request, context, action="knowledge.image.config.update",
                target_type="knowledge_image_config", target_id="default",
                reason=reason,
                before={"ocr_enabled": before.get("ocr_enabled"),
                        "description_enabled": before.get("description_enabled"),
                        "classify_enabled": before.get("classify_enabled"),
                        "provider": before.get("provider"), "model": before.get("model")},
                after={"ocr_enabled": data.get("ocr_enabled"),
                       "description_enabled": data.get("description_enabled"),
                       "classify_enabled": data.get("classify_enabled"),
                       "provider": data.get("provider"), "model": data.get("model")},
            )
            return _ok(request, data)

    # ============================================================ 图片列表 / 目录视图
    @router.get("/api/ops/knowledge/scenes/{scene_id}/images")
    async def list_images(
        scene_id: str, request: Request,
        q: str = "", image_type: str = "", stage: str = "", grade: str = "",
        subject: str = "", textbook_version: str = "", source_type: str = "",
        status: str = "", review_status: str = "", document_id: str = "",
        knowledge_base_id: str = "", limit: str = "20", offset: str = "0",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            items, page = images_mod.list_images(
                db, tenant, scene_id, q=q, image_type=image_type, stage=stage,
                grade=grade, subject=subject, textbook_version=textbook_version,
                source_type=source_type, status=status, review_status=review_status,
                document_id=document_id, knowledge_base_id=knowledge_base_id, limit=limit, offset=offset,
            )
            return _page(
                request, [_with_content_url(scene_id, item) for item in items], page,
            )

    @router.get("/api/ops/knowledge/scenes/{scene_id}/images/facets")
    async def image_facets(
        scene_id: str, request: Request, knowledge_base_id: str = "",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            return _ok(request, images_mod.get_image_facets(db, tenant, scene_id, knowledge_base_id))

    @router.post("/api/ops/knowledge/scenes/{scene_id}/images")
    async def upload_image(
        scene_id: str, request: Request,
        file: UploadFile = File(...),
        title: str = Form(""),
        description: str = Form(""),
        image_type: str = Form("unclassified"),
        stage: str = Form(""),
        grade: str = Form(""),
        subject: str = Form(""),
        textbook_version: str = Form(""),
        chapter_path: str = Form(""),
        knowledge_points: str = Form(""),
        tags: str = Form(""),
        license_type: str = Form(""),
        source_note: str = Form(""),
        metadata: str = Form(""),
        knowledge_base_id: str = Form(""),
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            raw = await file.read(images_mod.max_image_bytes() + 1)
            body: dict[str, Any] = {
                "title": title, "description": description, "image_type": image_type,
                "stage": stage, "grade": grade, "subject": subject,
                "textbook_version": textbook_version, "chapter_path": chapter_path,
                "knowledge_points": knowledge_points, "tags": tags,
                "license_type": license_type, "source_note": source_note,
                "knowledge_base_id": knowledge_base_id,
                "metadata": _parse_json_object(metadata, "metadata"),
            }
            data = images_mod.create_image_from_upload(
                db, tenant, scene_id, _actor(context),
                raw=raw, file_name=file.filename or "", body=body,
            )
            image = data["image"]
            _audit_ok(
                db, request, context, action="knowledge.image.upload",
                target_type="knowledge_image_asset", target_id=data["image_id"],
                after={
                    "scene_id": scene_id, "file_name": image.get("file_name"),
                    "sha256": image.get("sha256"), "deduplicated": data.get("deduplicated"),
                    "width": image.get("width"), "height": image.get("height"),
                },
            )
            return _ok(request, _with_content_url(scene_id, image) | {
                "deduplicated": data.get("deduplicated"),
                "source_added": data.get("source_added"),
            })

    @router.post("/api/ops/knowledge/scenes/{scene_id}/images/review")
    async def batch_review_images(scene_id: str, request: Request) -> JSONResponse:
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
            image_ids = body.get("image_ids") if isinstance(body.get("image_ids"), list) else []
            data = images_mod.batch_image_action(
                db, tenant, scene_id, image_ids, _actor(context), body,
                knowledge_base_id=str(body.get("knowledge_base_id") or ""),
            )
            _audit_ok(
                db, request, context, action="knowledge.image.batch_review",
                target_type="knowledge_image_asset", target_id=scene_id, reason=reason,
                after={"action": action, "total": data.get("total"),
                       "succeeded": data.get("succeeded"), "failed": data.get("failed")},
            )
            return _ok(request, data)

    @router.post("/api/ops/knowledge/scenes/{scene_id}/documents/{document_id}/images/extract")
    async def extract_document_images(
        scene_id: str, document_id: str, request: Request,
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            job = images_mod.enqueue_image_extract(db, tenant, scene_id, document_id)
            _audit_ok(
                db, request, context, action="knowledge.image.extract",
                target_type="knowledge_scene_document", target_id=document_id,
                after={"scene_id": scene_id, "job_id": job.get("job_id", "")},
            )
            return _ok(request, {"document_id": document_id, "job_id": job.get("job_id", ""),
                                 "status": job.get("status", "pending")})

    @router.get("/api/ops/knowledge/scenes/{scene_id}/images/{image_id}")
    async def get_image(scene_id: str, image_id: str, request: Request, knowledge_base_id: str = "") -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            data = images_mod.get_image_detail(db, tenant, scene_id, image_id, knowledge_base_id)
            return _ok(request, _with_content_url(scene_id, data))

    @router.get("/api/ops/knowledge/scenes/{scene_id}/images/{image_id}/content")
    async def image_content(scene_id: str, image_id: str, request: Request, knowledge_base_id: str = "") -> StreamingResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            _auth(db, request, "ops.knowledge.read")
            stream, file_name, mime, _size = images_mod.image_content_stream(
                db, tenant, scene_id, image_id, knowledge_base_id,
            )
        encoded = quote(file_name)
        ascii_name = "".join(ch if ord(ch) < 128 and ch not in '"\\' else "_" for ch in file_name) or "image"
        disposition = f'inline; filename="{ascii_name}"; filename*=UTF-8\'\'{encoded}'
        return StreamingResponse(
            stream, media_type=mime,
            headers={
                "Content-Disposition": disposition,
                "Cache-Control": "private, max-age=300",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.patch("/api/ops/knowledge/scenes/{scene_id}/images/{image_id}")
    async def update_image(
        scene_id: str, image_id: str, request: Request, knowledge_base_id: str = "",
    ) -> JSONResponse:
        body = await _json_body(request)
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            before = images_mod.get_image_detail(db, tenant, scene_id, image_id, knowledge_base_id)
            data = images_mod.update_image(
                db, tenant, scene_id, image_id, _actor(context), body, knowledge_base_id,
            )
            _audit_ok(
                db, request, context, action="knowledge.image.update",
                target_type="knowledge_image_asset", target_id=image_id,
                before={"title": before.get("title"), "image_type": before.get("image_type"),
                        "stage": before.get("stage"), "grade": before.get("grade"),
                        "subject": before.get("subject"),
                        "textbook_version": before.get("textbook_version")},
                after={"title": data.get("title"), "image_type": data.get("image_type"),
                       "stage": data.get("stage"), "grade": data.get("grade"),
                       "subject": data.get("subject"),
                       "textbook_version": data.get("textbook_version")},
            )
            return _ok(request, _with_content_url(scene_id, data))

    @router.post("/api/ops/knowledge/scenes/{scene_id}/images/{image_id}/actions")
    async def image_action(
        scene_id: str, image_id: str, request: Request, knowledge_base_id: str = "",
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
            data = images_mod.image_action(
                db, tenant, scene_id, image_id, _actor(context), body, knowledge_base_id,
            )
            _audit_ok(
                db, request, context, action=f"knowledge.image.{action}",
                target_type="knowledge_image_asset", target_id=image_id, reason=reason,
                after={"status": data.get("status"), "review_status": data.get("review_status")},
            )
            return _ok(request, _with_content_url(scene_id, data))

    @router.post("/api/ops/knowledge/scenes/{scene_id}/images/{image_id}/process")
    async def process_image(
        scene_id: str, image_id: str, request: Request, knowledge_base_id: str = "",
    ) -> JSONResponse:
        tenant = platform_tenant()
        with _ops_db() as db:
            context, _reason = _auth(db, request, "ops.knowledge.manage")
            job = images_mod.enqueue_image_process(
                db, tenant, scene_id, image_id, actor=_actor(context),
                knowledge_base_id=knowledge_base_id,
            )
            _audit_ok(
                db, request, context, action="knowledge.image.process",
                target_type="knowledge_image_asset", target_id=image_id,
                after={"scene_id": scene_id, "job_id": job.get("job_id", "")},
            )
            return _ok(request, {"image_id": image_id, "job_id": job.get("job_id", ""),
                                 "status": job.get("status", "pending")})

    return router


__all__ = ["create_ops_images_router"]
