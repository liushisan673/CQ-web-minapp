"""O5 WP14 图片素材库：图片资产元数据、来源追溯、去重、审核与可配置处理任务。

- 图片二进制存 KnowledgeStorage（Local/MinIO/OSS），DB 只存元数据与 blob 引用；
- ``knowledge_image_asset`` 以 ``sha256`` 在场景内去重，同一图片多次来源追加
  ``knowledge_asset_source`` 记录而不复制业务元数据；
- 复用统一资产 ``knowledge_asset``（asset_type=image）与审核 ``knowledge_asset_review``、
  关系 ``knowledge_asset_relation``、来源 ``knowledge_asset_source``；
- DOCX 解析产物 figure 块中的已保存图片可由后台任务登记为图片资产（保留文档/版本/页码/章节/图注）；
- OCR/描述/分类通过 ``system_setting['knowledge_image_processing']`` 配置，复用
  ``background_job`` 任务；外部 AI 描述/分类未接入时明确记录 not_configured，
  不伪造描述或分类结果。
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import struct
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from cangqing_product.knowledge_scenes import (
    O5Error,
    dumps,
    iso_value,
    loads,
    new_id,
    require_scene,
)
from cangqing_product.knowledge_storage import (
    KnowledgeStorageError,
    ObjectRef,
    get_knowledge_storage,
)

logger = logging.getLogger("cangqing_product.knowledge_images")

PROCESSING_SETTING_KEY = "knowledge_image_processing"
_JOB_EXTRACT = "knowledge_image_extract"
_JOB_PROCESS = "knowledge_image_process"

IMAGE_TYPES = (
    "unclassified", "textbook_figure", "chart", "formula", "object_photo",
    "diagram", "exam_figure", "other",
)
IMAGE_SOURCE_TYPES = ("manual_upload", "docx_extract", "pdf_extract", "extracted", "ai_generated", "import")
IMAGE_STATUSES = ("draft", "pending_review", "ready", "published", "archived")
REVIEW_STATUSES = ("none", "pending", "approved", "rejected")
REVIEW_ACTIONS = ("submit_review", "approve", "reject", "publish", "archive")
_IMAGE_TYPE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")

PROCESSING_DEFAULTS: dict[str, Any] = {
    "ocr_enabled": False,
    "description_enabled": False,
    "classify_enabled": False,
    "provider": "",
    "model": "",
}

_IMAGE_COLUMNS = (
    "id, tenant_id, scene_id, knowledge_base_id, asset_id, storage_backend, blob_key, sha256, mime_type, "
    "file_size, width, height, file_name, title, description, image_type, stage, grade, "
    "subject, textbook_version, chapter_path, knowledge_points, tags, source_type, "
    "source_document_id, source_version_id, source_page, source_bbox, source_file_name, "
    "caption, extraction_method, extractor_version, ocr_text, description_source, "
    "license_type, source_note, status, review_status, metadata, created_by, updated_by, "
    "created_at, updated_at"
)
_SOURCE_COLUMNS = (
    "id, tenant_id, scene_id, asset_id, source_type, source_ref_type, source_ref_id, "
    "source_version_id, page_start, page_end, chapter_path, locator, bbox_json, quote, "
    "extractor, extractor_version, confidence, created_at"
)
_REVIEW_COLUMNS = (
    "id, tenant_id, scene_id, asset_id, asset_type, review_type, action, status, reviewer, "
    "reason, before_json, after_json, created_at"
)
_RELATION_COLUMNS = (
    "id, tenant_id, scene_id, from_asset_id, to_asset_id, relation_type, metadata, "
    "created_by, created_at"
)
_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tenant_id(db: Any = None) -> str:
    tenant = getattr(db, "tenant_id", None) if db is not None else None
    return str(tenant or "default")


def max_image_bytes() -> int:
    raw = os.environ.get("CQ_O5_KNOWLEDGE_MAX_IMAGE_MB", "").strip()
    try:
        mb = max(1, min(int(raw), 200)) if raw else 20
    except ValueError:
        mb = 20
    return mb * 1024 * 1024


# ================================================================ 配置
def _normalize_processing_settings(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    out: dict[str, Any] = {}
    for key in ("ocr_enabled", "description_enabled", "classify_enabled"):
        value = data.get(key, PROCESSING_DEFAULTS[key])
        out[key] = bool(value) if isinstance(value, bool) else PROCESSING_DEFAULTS[key]
    for key in ("provider", "model"):
        out[key] = str(data.get(key) or "").strip()[:128]
    if isinstance(data.get("_meta"), dict):
        out["meta"] = dict(data["_meta"])
    return out


def _read_processing_stored(db: Any) -> dict[str, Any]:
    try:
        rows = db.query(
            "SELECT value FROM system_setting WHERE tenant_id = ? AND key = ?",
            (_tenant_id(db), PROCESSING_SETTING_KEY),
        )
        if rows and rows[0] and rows[0][0]:
            parsed = json.loads(rows[0][0])
            if isinstance(parsed, dict):
                return parsed
    except Exception:  # noqa: BLE001
        pass
    return {}


def get_image_processing_settings(db: Any = None) -> dict[str, Any]:
    return _normalize_processing_settings(_read_processing_stored(db))


def save_image_processing_settings(
    db: Any, patch: dict[str, Any], *, actor: str = "", reason: str = "",
) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise O5Error("KNOWLEDGE_IMAGE_CONFIG_INVALID", "图片处理配置必须为对象", 422)
    allowed = {"ocr_enabled", "description_enabled", "classify_enabled", "provider", "model"}
    unknown = set(patch) - allowed
    if unknown:
        raise O5Error(
            "KNOWLEDGE_IMAGE_CONFIG_INVALID",
            f"未知配置字段: {', '.join(sorted(unknown))}",
            422,
        )
    current = get_image_processing_settings(db)
    merged = {key: current.get(key, PROCESSING_DEFAULTS[key]) for key in allowed}
    for key in ("ocr_enabled", "description_enabled", "classify_enabled"):
        if key in patch:
            if not isinstance(patch[key], bool):
                raise O5Error("KNOWLEDGE_IMAGE_CONFIG_INVALID", f"{key} 必须为布尔值", 422)
            merged[key] = patch[key]
    for key in ("provider", "model"):
        if key in patch:
            if patch[key] is not None and not isinstance(patch[key], str):
                raise O5Error("KNOWLEDGE_IMAGE_CONFIG_INVALID", f"{key} 必须为字符串", 422)
            merged[key] = str(patch[key] or "").strip()[:128]
    stored = {
        **merged,
        "_meta": {"updated_by": actor, "updated_reason": str(reason or ""), "updated_at": _now()},
    }
    with _lock:
        db.execute(
            "INSERT INTO system_setting (tenant_id, key, value, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(tenant_id, key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (_tenant_id(db), PROCESSING_SETTING_KEY, json.dumps(stored, ensure_ascii=False), _now()),
        )
    return get_image_processing_settings(db)


# ================================================================ 基础校验/转换
def _text(value: Any, *, field: str, max_len: int = 500, required: bool = False) -> str:
    text = " ".join(str(value or "").split()) if field not in ("description", "ocr_text", "chapter_path") else str(value or "").strip()
    if required and not text:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", f"{field} 不能为空", 422)
    if len(text) > max_len:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", f"{field} 长度不能超过 {max_len}", 422)
    return text


def _validate_image_type(value: Any, *, default: str = "unclassified") -> str:
    text = str(value or default).strip().lower()
    if not text:
        text = default
    if not _IMAGE_TYPE_RE.fullmatch(text):
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "image_type 仅支持小写字母/数字/_/-，最长 40", 422)
    return text


def _validate_source_type(value: Any) -> str:
    text = str(value or "manual_upload").strip().lower()
    if text not in IMAGE_SOURCE_TYPES:
        raise O5Error(
            "KNOWLEDGE_INVALID_INPUT",
            f"未知图片来源类型: {text}",
            422,
        )
    return text


def _string_list(value: Any, *, field: str, max_items: int = 100) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        if raw.startswith("["):
            parsed = loads(raw, [])
            value = parsed if isinstance(parsed, list) else []
        else:
            value = [part.strip() for part in re.split(r"[,，]", raw)]
    if not isinstance(value, (list, tuple)):
        raise O5Error("KNOWLEDGE_INVALID_INPUT", f"{field} 必须为数组", 422)
    out: list[str] = []
    for item in value:
        if isinstance(item, (dict, list)):
            raise O5Error("KNOWLEDGE_INVALID_INPUT", f"{field} 元素必须为字符串", 422)
        text = str(item or "").strip()[:200]
        if text and text not in out:
            out.append(text)
    if len(out) > max_items:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", f"{field} 项数不能超过 {max_items}", 422)
    return out


def _sniff_image_mime(file_name: str, raw: bytes) -> str:
    if not raw:
        raise O5Error("KNOWLEDGE_IMAGE_EMPTY", "图片内容为空", 422)
    if len(raw) > max_image_bytes():
        raise O5Error("KNOWLEDGE_IMAGE_TOO_LARGE", f"图片大小超过限制 {max_image_bytes()} 字节", 413)
    head = raw[:32]
    mime = ""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif head.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif head.startswith((b"GIF87a", b"GIF89a")):
        mime = "image/gif"
    elif len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        mime = "image/webp"
    elif head.startswith(b"BM"):
        mime = "image/bmp"
    name = str(file_name or "").lower()
    ext = os.path.splitext(name)[1]
    if not mime:
        raise O5Error(
            "KNOWLEDGE_IMAGE_TYPE_UNSUPPORTED",
            "仅支持 png/jpg/jpeg/gif/webp/bmp 图片（文件内容非受支持图片）",
            415,
        )
    if ext and ext not in _IMAGE_EXTENSIONS:
        raise O5Error("KNOWLEDGE_IMAGE_TYPE_UNSUPPORTED", "图片扩展名不受支持", 415)
    if not mime.startswith("image/"):
        raise O5Error("KNOWLEDGE_IMAGE_TYPE_UNSUPPORTED", "文件不是受支持的图片类型", 415)
    return mime


def _detect_dimensions(raw: bytes, mime: str) -> tuple[int, int]:
    if not raw:
        return 0, 0
    try:
        from PIL import Image  # type: ignore

        with Image.open(io.BytesIO(raw)) as img:
            width, height = img.size
            return int(width or 0), int(height or 0)
    except Exception:  # noqa: BLE001
        pass
    try:
        if mime == "image/png" and len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n":
            width, height = struct.unpack(">II", raw[16:24])
            return int(width), int(height)
        if mime == "image/gif" and len(raw) >= 10:
            width, height = struct.unpack("<HH", raw[6:10])
            return int(width), int(height)
        if mime == "image/bmp" and len(raw) >= 26:
            width, height = struct.unpack("<ii", raw[18:26])
            return abs(int(width)), abs(int(height))
        if mime == "image/jpeg":
            index = 2
            while index + 9 < len(raw):
                if raw[index] != 0xFF:
                    index += 1
                    continue
                marker = raw[index + 1]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    height, width = struct.unpack(">HH", raw[index + 5:index + 9])
                    return int(width), int(height)
                if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                    index += 2
                    continue
                seg_len = struct.unpack(">H", raw[index + 2:index + 4])[0]
                index += 2 + max(2, seg_len)
    except Exception:  # noqa: BLE001
        pass
    return 0, 0


def _image_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        iid, tenant_id, scene_id, knowledge_base_id, asset_id, storage_backend, blob_key, sha256, mime_type,
        file_size, width, height, file_name, title, description, image_type, stage, grade,
        subject, textbook_version, chapter_path, knowledge_points, tags, source_type,
        source_document_id, source_version_id, source_page, source_bbox, source_file_name,
        caption, extraction_method, extractor_version, ocr_text, description_source,
        license_type, source_note, status, review_status, metadata, created_by, updated_by,
        created_at, updated_at,
    ) = row
    return {
        "id": str(iid),
        "image_id": str(iid),
        "tenant_id": str(tenant_id),
        "scene_id": str(scene_id),
        "knowledge_base_id": str(knowledge_base_id or ""),
        "asset_id": str(asset_id or ""),
        "storage_backend": str(storage_backend or "local"),
        "blob_key": str(blob_key or ""),
        "sha256": str(sha256 or ""),
        "mime_type": str(mime_type or ""),
        "file_size": int(file_size or 0),
        "width": int(width or 0),
        "height": int(height or 0),
        "file_name": str(file_name or ""),
        "title": str(title or ""),
        "description": str(description or ""),
        "image_type": str(image_type or "unclassified"),
        "stage": str(stage or ""),
        "grade": str(grade or ""),
        "subject": str(subject or ""),
        "textbook_version": str(textbook_version or ""),
        "chapter_path": str(chapter_path or ""),
        "knowledge_points": loads(knowledge_points, []),
        "tags": loads(tags, []),
        "source_type": str(source_type or "manual_upload"),
        "source_document_id": str(source_document_id or ""),
        "source_version_id": str(source_version_id or ""),
        "source_page": int(source_page or 0),
        "source_bbox": loads(source_bbox, {}),
        "source_file_name": str(source_file_name or ""),
        "caption": str(caption or ""),
        "extraction_method": str(extraction_method or ""),
        "extractor_version": str(extractor_version or ""),
        "ocr_text": str(ocr_text or ""),
        "description_source": str(description_source or ""),
        "license_type": str(license_type or ""),
        "source_note": str(source_note or ""),
        "status": str(status or "draft"),
        "review_status": str(review_status or "none"),
        "metadata": loads(metadata, {}),
        "created_by": str(created_by or ""),
        "updated_by": str(updated_by or ""),
        "created_at": iso_value(created_at),
        "updated_at": iso_value(updated_at),
    }


def _image_public(item: dict[str, Any]) -> dict[str, Any]:
    out = dict(item)
    out.pop("tenant_id", None)
    return out


def _require_image(
    db: Any, tenant_id: str, scene_id: str, image_id: str,
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    sql = (
        f"SELECT {_IMAGE_COLUMNS} FROM knowledge_image_asset "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?"
    )
    params: tuple[Any, ...] = (image_id, tenant_id, scene_id)
    if knowledge_base_id is not None:
        sql += " AND knowledge_base_id = ?"
        params += (str(knowledge_base_id),)
    rows = db.query(sql, params)
    if not rows:
        raise O5Error("KNOWLEDGE_IMAGE_NOT_FOUND", "图片素材不存在", 404)
    return _image_dict(rows[0])


def _source_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        sid, _tid, _sid, asset_id, source_type, source_ref_type, source_ref_id,
        source_version_id, page_start, page_end, chapter_path, locator, bbox_json, quote,
        extractor, extractor_version, confidence, created_at,
    ) = row
    return {
        "id": str(sid),
        "asset_id": str(asset_id),
        "source_type": str(source_type or ""),
        "source_ref_type": str(source_ref_type or ""),
        "source_ref_id": str(source_ref_id or ""),
        "source_version_id": str(source_version_id or ""),
        "page_start": int(page_start or 0),
        "page_end": int(page_end or 0),
        "chapter_path": str(chapter_path or ""),
        "locator": str(locator or ""),
        "bbox": loads(bbox_json, {}),
        "quote": str(quote or ""),
        "extractor": str(extractor or ""),
        "extractor_version": str(extractor_version or ""),
        "confidence": float(confidence if confidence is not None else 1.0),
        "created_at": iso_value(created_at),
    }


def _review_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        rid, _tid, _sid, asset_id, asset_type, review_type, action, status, reviewer,
        reason, before_json, after_json, created_at,
    ) = row
    return {
        "id": str(rid),
        "asset_id": str(asset_id),
        "asset_type": str(asset_type or ""),
        "review_type": str(review_type or ""),
        "action": str(action or ""),
        "status": str(status or ""),
        "reviewer": str(reviewer or ""),
        "reason": str(reason or ""),
        "before": loads(before_json, {}),
        "after": loads(after_json, {}),
        "created_at": iso_value(created_at),
    }


def _append_source(
    db: Any, tenant_id: str, scene_id: str, asset_id: str, *,
    source_type: str, source_ref_type: str, source_ref_id: str = "",
    source_version_id: str = "", page_start: int = 0, page_end: int = 0,
    chapter_path: str = "", locator: str = "", bbox: dict[str, Any] | None = None,
    quote: str = "", extractor: str = "", extractor_version: str = "",
    confidence: float = 1.0,
) -> tuple[dict[str, Any] | None, bool]:
    """追加来源记录（同来源身份幂等），返回 (记录, 是否新增)。"""
    existing = db.query(
        f"SELECT {_SOURCE_COLUMNS} FROM knowledge_asset_source "
        "WHERE tenant_id = ? AND scene_id = ? AND asset_id = ? "
        "AND source_type = ? AND source_ref_type = ? AND source_ref_id = ? "
        "AND source_version_id = ? AND page_start = ? AND page_end = ? "
        "AND chapter_path = ? AND locator = ? ORDER BY created_at DESC LIMIT 1",
        (
            tenant_id, scene_id, asset_id, source_type, source_ref_type, source_ref_id,
            source_version_id, int(page_start or 0), int(page_end or 0),
            chapter_path[:500], locator[:500],
        ),
    )
    if existing:
        return _source_dict(existing[0]), False
    source_id = new_id()
    now = _now()
    db.execute(
        "INSERT INTO knowledge_asset_source "
        "(id, tenant_id, scene_id, asset_id, source_type, source_ref_type, source_ref_id, "
        "source_version_id, page_start, page_end, chapter_path, locator, bbox_json, quote, "
        "extractor, extractor_version, confidence, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            source_id, tenant_id, scene_id, asset_id, source_type[:64], source_ref_type[:64],
            source_ref_id[:128], source_version_id[:128], int(page_start or 0), int(page_end or 0),
            chapter_path[:500], locator[:500], dumps(bbox or {}), quote[:4000],
            extractor[:100], extractor_version[:64], max(0.0, min(float(confidence), 1.0)), now,
        ),
    )
    rows = db.query(
        f"SELECT {_SOURCE_COLUMNS} FROM knowledge_asset_source WHERE id = ? AND tenant_id = ?",
        (source_id, tenant_id),
    )
    return (_source_dict(rows[0]) if rows else None), True


def _enrich_image_summary(meta: dict[str, Any]) -> dict[str, Any]:
    return {
        "image_type": meta.get("image_type") or "unclassified",
        "stage": meta.get("stage") or "",
        "grade": meta.get("grade") or "",
        "subject": meta.get("subject") or "",
        "textbook_version": meta.get("textbook_version") or "",
        "sha256": meta.get("sha256") or "",
    }


def _resolve_image_base_id(
    db: Any, tenant_id: str, scene_id: str, knowledge_base_id: str = "",
    source_document_id: str = "",
) -> str:
    requested = str(knowledge_base_id or "").strip()
    if source_document_id:
        rows = db.query(
            "SELECT knowledge_base_id FROM knowledge_scene_document "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ? AND deleted_at IS NULL LIMIT 1",
            (source_document_id, tenant_id, scene_id),
        )
        if not rows:
            raise O5Error("KNOWLEDGE_IMAGE_SOURCE_DOCUMENT_NOT_FOUND", "图片来源文档不存在", 404)
        document_base = str(rows[0][0] or "")
        if requested and requested != document_base:
            raise O5Error(
                "KNOWLEDGE_IMAGE_SCOPE_MISMATCH",
                "图片必须归属其来源文档所在的知识库",
                409,
            )
        requested = document_base
    if not requested:
        raise O5Error(
            "KNOWLEDGE_IMAGE_BASE_REQUIRED",
            "新建图片必须归属一个知识库；历史未归属图片仅支持查看",
            422,
        )
    if requested:
        base_rows = db.query(
            "SELECT id FROM knowledge_base WHERE id = ? AND tenant_id = ? AND scene_id = ? LIMIT 1",
            (requested, tenant_id, scene_id),
        )
        if not base_rows:
            raise O5Error("KNOWLEDGE_BASE_NOT_FOUND", "知识库不存在或不属于当前场景", 404)
    return requested


def _create_image_asset(
    db: Any, tenant_id: str, scene_id: str, actor: str, image_id: str, asset_id: str,
    *, source_type: str, title: str, description: str, now: str,
    metadata: dict[str, Any], knowledge_base_id: str = "",
) -> None:
    db.execute(
        "INSERT INTO knowledge_asset "
        "(id, tenant_id, scene_id, knowledge_base_id, asset_type, source_type, source_ref_type, source_ref_id, "
        "title, description, status, review_status, version, metadata, created_by, updated_by, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,'draft','none',1,?,?,?,?,?)",
        (
            asset_id, tenant_id, scene_id, knowledge_base_id, "image", source_type, "image", image_id,
            title[:200] or "未命名图片", description[:2000],
            dumps(_enrich_image_summary(metadata)), actor[:128], actor[:128], now, now,
        ),
    )


def _maybe_enqueue_processing(db: Any, tenant_id: str, scene_id: str, image_id: str,
                              actor: str = "system", *, auto: bool = True) -> dict[str, Any] | None:
    settings = get_image_processing_settings(db)
    if not (settings.get("ocr_enabled") or settings.get("description_enabled") or settings.get("classify_enabled")):
        return None
    from cangqing_product import background_jobs as jobs

    biz_key = f"image-process:{image_id}:auto" if auto else f"image-process:{image_id}:{uuid.uuid4().hex[:12]}"
    if not auto:
        job = jobs.enqueue_job(
            tenant_id, _JOB_PROCESS, biz_key,
            {"tenant_id": tenant_id, "scene_id": scene_id, "image_id": image_id, "actor": actor},
            db=db,
        )
        return job
    existing = db.query(
        "SELECT job_id FROM background_job WHERE tenant_id = ? AND job_type = ? AND biz_key = ? LIMIT 1",
        (tenant_id, _JOB_PROCESS, biz_key),
    )
    if existing:
        return {"job_id": str(existing[0][0]), "replayed": True}
    job = jobs.enqueue_job(
        tenant_id, _JOB_PROCESS, biz_key,
        {"tenant_id": tenant_id, "scene_id": scene_id, "image_id": image_id, "actor": actor},
        db=db,
    )
    return job


def _register_new_image_row(
    db: Any, tenant_id: str, scene_id: str, actor: str, *, image_id: str, asset_id: str,
    storage_backend: str, blob_key: str, sha256: str, mime_type: str, file_size: int,
    width: int, height: int, file_name: str, title: str, description: str, image_type: str,
    stage: str, grade: str, subject: str, textbook_version: str, chapter_path: str,
    knowledge_points: list[str], tags: list[str], source_type: str,
    source_document_id: str, source_version_id: str, source_page: int,
    source_bbox: dict[str, Any], source_file_name: str, caption: str,
    extraction_method: str, extractor_version: str, ocr_text: str,
    description_source: str, license_type: str, source_note: str,
    metadata: dict[str, Any], now: str, knowledge_base_id: str = "",
) -> None:
    _create_image_asset(
        db, tenant_id, scene_id, actor, image_id, asset_id,
        source_type=source_type, title=title or file_name, description=description,
        now=now, metadata={
            "image_type": image_type, "stage": stage, "grade": grade, "subject": subject,
            "textbook_version": textbook_version, "sha256": sha256,
        }, knowledge_base_id=knowledge_base_id,
    )
    db.execute(
        "INSERT INTO knowledge_image_asset "
        "(id, tenant_id, scene_id, knowledge_base_id, asset_id, storage_backend, blob_key, sha256, mime_type, "
        "file_size, width, height, file_name, title, description, image_type, stage, grade, "
        "subject, textbook_version, chapter_path, knowledge_points, tags, source_type, "
        "source_document_id, source_version_id, source_page, source_bbox, source_file_name, "
        "caption, extraction_method, extractor_version, ocr_text, description_source, "
        "license_type, source_note, status, review_status, metadata, created_by, updated_by, "
        "created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,"
        "'draft','none',?,?,?,?,?)",
        (
            image_id, tenant_id, scene_id, knowledge_base_id, asset_id, storage_backend or "local", blob_key,
            sha256, mime_type, int(file_size or 0), int(width or 0), int(height or 0),
            file_name[:300], title[:200], description[:2000], image_type, stage[:100],
            grade[:100], subject[:100], textbook_version[:200], chapter_path[:500],
            dumps(knowledge_points), dumps(tags), source_type, source_document_id[:128],
            source_version_id[:128], int(source_page or 0), dumps(source_bbox or {}),
            source_file_name[:300], caption[:1000], extraction_method[:100],
            extractor_version[:64], ocr_text[:10000], description_source[:64],
            license_type[:100], source_note[:500], dumps(metadata),
            actor[:128], actor[:128], now, now,
        ),
    )


# ================================================================ 人工上传
def create_image_from_upload(
    db: Any, tenant_id: str, scene_id: str, actor: str, *,
    raw: bytes, file_name: str, body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    payload = body if isinstance(body, dict) else {}
    knowledge_base_id = _resolve_image_base_id(
        db, tenant_id, scene_id,
        str(payload.get("knowledge_base_id") or ""),
        str(payload.get("source_document_id") or ""),
    )
    clean_name = os.path.basename(str(file_name or "").replace("\\", "/")).strip()
    if not clean_name or len(clean_name) > 200:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "图片文件名不合法", 422)
    mime = _sniff_image_mime(clean_name, raw)
    sha256 = hashlib.sha256(raw).hexdigest()
    image_type = _validate_image_type(payload.get("image_type"), default="unclassified")
    title = _text(payload.get("title") or os.path.splitext(clean_name)[0], field="title", max_len=200)
    description = _text(payload.get("description"), field="description", max_len=2000)
    stage = _text(payload.get("stage"), field="stage", max_len=100)
    grade = _text(payload.get("grade"), field="grade", max_len=100)
    subject = _text(payload.get("subject"), field="subject", max_len=100)
    textbook_version = _text(payload.get("textbook_version"), field="textbook_version", max_len=200)
    chapter_path = _text(payload.get("chapter_path"), field="chapter_path", max_len=500)
    knowledge_points = _string_list(payload.get("knowledge_points"), field="knowledge_points")
    tags = _string_list(payload.get("tags"), field="tags")
    license_type = _text(payload.get("license_type"), field="license_type", max_len=100)
    source_note = _text(payload.get("source_note"), field="source_note", max_len=500)
    extra_meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    now = _now()
    existing_rows = db.query(
        f"SELECT {_IMAGE_COLUMNS} FROM knowledge_image_asset "
        "WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ? AND sha256 = ?",
        (tenant_id, scene_id, knowledge_base_id, sha256),
    )
    if existing_rows:
        existing = _image_dict(existing_rows[0])
        source, added = _append_source(
            db, tenant_id, scene_id, existing["asset_id"],
            source_type="manual_upload", source_ref_type="manual",
            source_ref_id="manual-upload", locator=clean_name,
            quote=source_note or description, extractor="manual_upload",
            extractor_version="v1",
        )
        detail = get_image_detail(db, tenant_id, scene_id, existing["id"], knowledge_base_id)
        detail["deduplicated"] = True
        detail["source_added"] = added
        return {
            "image": detail,
            "image_id": existing["id"],
            "asset_id": existing["asset_id"],
            "deduplicated": True,
            "source_added": added,
            "source": source,
        }
    image_id = new_id()
    asset_id = new_id()
    storage = get_knowledge_storage()
    key = storage.generate_object_key(
        tenant_id=tenant_id, scene_id=scene_id, knowledge_base_id=knowledge_base_id or "legacy-images",
        document_id=image_id, version_id="img",
    )
    try:
        ref = storage.put_object(
            io.BytesIO(raw),
            metadata={
                "tenant_id": tenant_id, "scene_id": scene_id, "kind": "image_asset",
                "file_name": clean_name, "mime_type": mime,
            },
            object_key=key,
        )
    except KnowledgeStorageError as exc:
        raise O5Error("KNOWLEDGE_FILE_STORAGE_FAILED", f"图片存储失败: {exc}", 503) from exc
    width, height = _detect_dimensions(raw, mime)
    with db.transaction():
        _register_new_image_row(
            db, tenant_id, scene_id, actor,
            image_id=image_id, asset_id=asset_id,
            storage_backend=ref.storage_backend, blob_key=ref.blob_key,
            sha256=sha256, mime_type=mime, file_size=len(raw), width=width, height=height,
            file_name=clean_name, title=title, description=description, image_type=image_type,
            stage=stage, grade=grade, subject=subject, textbook_version=textbook_version,
            chapter_path=chapter_path, knowledge_points=knowledge_points, tags=tags,
            source_type="manual_upload", source_document_id="", source_version_id="",
            source_page=0, source_bbox={}, source_file_name=clean_name, caption="",
            extraction_method="manual_upload", extractor_version="v1", ocr_text="",
            description_source="", license_type=license_type, source_note=source_note,
            metadata=extra_meta, now=now, knowledge_base_id=knowledge_base_id,
        )
        _append_source(
            db, tenant_id, scene_id, asset_id,
            source_type="manual_upload", source_ref_type="manual",
            source_ref_id="manual-upload", locator=clean_name,
            quote=source_note or description, extractor="manual_upload",
            extractor_version="v1",
        )
    _maybe_enqueue_processing(db, tenant_id, scene_id, image_id, actor, auto=True)
    return {
        "image": get_image_detail(db, tenant_id, scene_id, image_id, knowledge_base_id),
        "image_id": image_id,
        "asset_id": asset_id,
        "deduplicated": False,
        "source_added": True,
    }


# ================================================================ 解析产物图片登记
def register_extracted_image(
    db: Any, tenant_id: str, scene_id: str, actor: str, *,
    storage_backend: str, blob_key: str, sha256: str, mime_type: str,
    file_size: int = 0, width: int = 0, height: int = 0, file_name: str = "",
    title: str = "", caption: str = "", ocr_text: str = "",
    stage: str = "", grade: str = "", subject: str = "", textbook_version: str = "",
    chapter_path: str = "", source_type: str = "docx_extract",
    source_document_id: str = "", source_version_id: str = "", source_page: int = 0,
    source_bbox: dict[str, Any] | None = None, locator: str = "",
    extraction_method: str = "", extractor_version: str = "",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    source_type = _validate_source_type(source_type)
    knowledge_base_id = _resolve_image_base_id(
        db, tenant_id, scene_id, "", source_document_id,
    )
    sha = str(sha256 or "").strip().lower()
    if not sha:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "缺少图片 sha256", 422)
    now = _now()
    existing_rows = db.query(
        f"SELECT {_IMAGE_COLUMNS} FROM knowledge_image_asset "
        "WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ? AND sha256 = ?",
        (tenant_id, scene_id, knowledge_base_id, sha),
    )
    if existing_rows:
        existing = _image_dict(existing_rows[0])
        # 已有图片补齐缺失的教材元数据（不覆盖人工已填内容）
        patch_fields: dict[str, Any] = {}
        for key, value in (
            ("stage", stage), ("grade", grade), ("subject", subject),
            ("textbook_version", textbook_version),
        ):
            if value and not existing.get(key):
                patch_fields[key] = str(value)[:200]
        if patch_fields:
            sets = ", ".join(f"{key} = ?" for key in patch_fields)
            db.execute(
                f"UPDATE knowledge_image_asset SET {sets}, updated_at = ? "
                "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
                (*patch_fields.values(), now, existing["id"], tenant_id, scene_id),
            )
        source, added = _append_source(
            db, tenant_id, scene_id, existing["asset_id"],
            source_type=source_type, source_ref_type="document",
            source_ref_id=source_document_id, source_version_id=source_version_id,
            page_start=source_page, page_end=source_page, chapter_path=chapter_path,
            locator=locator or file_name, bbox=source_bbox or {},
            quote=caption or ocr_text[:1000], extractor=extraction_method or source_type,
            extractor_version=extractor_version,
        )
        return {
            "image_id": existing["id"],
            "asset_id": existing["asset_id"],
            "deduplicated": True,
            "source_added": added,
            "source": source,
        }
    raw = b""
    try:
        storage = get_knowledge_storage(storage_backend)
        if blob_key:
            raw = storage.get_object(ObjectRef(storage_backend=storage.backend, blob_key=blob_key))
    except Exception:  # noqa: BLE001
        logger.debug("读取抽取图片字节失败，尺寸使用缺省值", exc_info=True)
    mime = mime_type or _sniff_image_mime(file_name or "image.png", raw) if raw else (mime_type or "")
    if len(raw) > file_size:
        file_size = len(raw)
    if raw and (not width or not height):
        width, height = _detect_dimensions(raw, mime)
    image_id = new_id()
    asset_id = new_id()
    title_text = (caption or title or file_name or "未命名图片")[:200]
    with db.transaction():
        _register_new_image_row(
            db, tenant_id, scene_id, actor,
            image_id=image_id, asset_id=asset_id,
            storage_backend=storage_backend or "local", blob_key=blob_key,
            sha256=sha, mime_type=mime, file_size=int(file_size or 0), width=width, height=height,
            file_name=file_name or title_text, title=title_text, description="",
            image_type="unclassified", stage=stage, grade=grade, subject=subject,
            textbook_version=textbook_version, chapter_path=chapter_path,
            knowledge_points=[], tags=[], source_type=source_type,
            source_document_id=source_document_id, source_version_id=source_version_id,
            source_page=source_page, source_bbox=source_bbox or {},
            source_file_name=file_name, caption=caption, extraction_method=extraction_method or source_type,
            extractor_version=extractor_version, ocr_text=ocr_text,
            description_source="", license_type="", source_note="",
            metadata=metadata or {}, now=now, knowledge_base_id=knowledge_base_id,
        )
        _append_source(
            db, tenant_id, scene_id, asset_id,
            source_type=source_type, source_ref_type="document",
            source_ref_id=source_document_id, source_version_id=source_version_id,
            page_start=source_page, page_end=source_page, chapter_path=chapter_path,
            locator=locator or file_name, bbox=source_bbox or {},
            quote=caption or ocr_text[:1000], extractor=extraction_method or source_type,
            extractor_version=extractor_version,
        )
    _maybe_enqueue_processing(db, tenant_id, scene_id, image_id, actor, auto=True)
    return {
        "image_id": image_id,
        "asset_id": asset_id,
        "deduplicated": False,
        "source_added": True,
        "source": None,
    }


def _load_version_structured(source_info: dict[str, Any]) -> Any:
    try:
        from cangqing_product import knowledge_standards as standards_mod

        return standards_mod._load_structured_for_version(source_info)  # noqa: SLF001
    except Exception:  # noqa: BLE001
        return None


def extract_images_from_document(
    db: Any, tenant_id: str, scene_id: str, document_id: str, version_id: str = "",
    *, actor: str = "system",
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    doc_rows = db.query(
        "SELECT id, file_name, status, current_version_id, metadata, deleted_at "
        "FROM knowledge_scene_document WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (document_id, tenant_id, scene_id),
    )
    if not doc_rows:
        raise O5Error("KNOWLEDGE_DOCUMENT_NOT_FOUND", "文档不存在", 404)
    doc = {
        "id": str(doc_rows[0][0]),
        "file_name": str(doc_rows[0][1] or ""),
        "status": str(doc_rows[0][2] or ""),
        "current_version_id": str(doc_rows[0][3] or ""),
        "metadata": loads(doc_rows[0][4], {}),
        "deleted": bool(doc_rows[0][5]),
    }
    if doc["deleted"]:
        raise O5Error("KNOWLEDGE_DOCUMENT_NOT_FOUND", "文档不存在", 404)
    target_version = str(version_id or doc.get("current_version_id") or "")
    if not target_version:
        latest = db.query(
            "SELECT id FROM knowledge_document_version WHERE tenant_id = ? AND document_id = ? "
            "ORDER BY version_no DESC LIMIT 1",
            (tenant_id, document_id),
        )
        target_version = str(latest[0][0]) if latest else ""
    if not target_version:
        return {
            "document_id": document_id, "document_version_id": "",
            "images_found": 0, "created": 0, "deduplicated": 0, "reason": "no_version",
        }
    vrows = db.query(
        "SELECT source_info, parser_name, parser_version FROM knowledge_document_version "
        "WHERE id = ? AND tenant_id = ? AND document_id = ?",
        (target_version, tenant_id, document_id),
    )
    if not vrows:
        return {
            "document_id": document_id, "document_version_id": target_version,
            "images_found": 0, "created": 0, "deduplicated": 0, "reason": "no_version",
        }
    source_info = loads(vrows[0][0], {})
    parser_name = str(vrows[0][1] or source_info.get("parser") or "")
    parser_version = str(vrows[0][2] or source_info.get("parser_version") or "")
    structured = _load_version_structured(source_info)
    if structured is None:
        return {
            "document_id": document_id, "document_version_id": target_version,
            "images_found": 0, "created": 0, "deduplicated": 0, "reason": "no_structured",
        }
    blocks = list(getattr(structured, "blocks", []) or [])
    captions: dict[str, str] = {}
    for block in blocks:
        if str(getattr(block, "block_type", "")) == "caption" and getattr(block, "parent_block_id", ""):
            text = str(getattr(block, "content", "") or "").strip()
            if text:
                captions[str(block.parent_block_id)] = text[:1000]
    doc_meta = doc.get("metadata") if isinstance(doc.get("metadata"), dict) else {}
    assets = getattr(structured, "assets", {}) or {}
    source_type = "docx_extract" if "docx" in parser_name.lower() else "pdf_extract" if "pdf" in parser_name.lower() else "extracted"
    found = created = dedup = 0
    results: list[dict[str, Any]] = []
    for block in blocks:
        if str(getattr(block, "block_type", "")) != "figure":
            continue
        ref = str(getattr(block, "asset_reference", "") or "")
        asset_key = ref[8:] if ref.startswith("asset://") else ref
        record = assets.get(asset_key) if isinstance(assets, dict) else None
        if not isinstance(record, dict):
            continue
        blob_key = str(record.get("blob_key") or "")
        sha256 = str(record.get("sha256") or "")
        if not blob_key or not sha256:
            continue
        found += 1
        extra = getattr(block, "extra", {}) or {}
        ocr_text = str(extra.get("ocr_text") or "")
        if not ocr_text and str(getattr(block, "content", "") or "").strip() not in ("", "[图片]"):
            ocr_text = str(block.content).strip()
        caption = captions.get(str(getattr(block, "block_id", "")), "")
        file_name = str(record.get("file_name") or extra.get("image_name") or "")
        bbox: dict[str, Any] = {}
        block_bbox = getattr(block, "bbox", None)
        if isinstance(block_bbox, (list, tuple)) and len(block_bbox) == 4:
            bbox = {"bbox": [float(x) for x in block_bbox]}
        result = register_extracted_image(
            db, tenant_id, scene_id, actor,
            storage_backend=str(record.get("storage_backend") or "local"),
            blob_key=blob_key, sha256=sha256,
            mime_type=str(record.get("mime_type") or extra.get("mime_type") or ""),
            file_size=int(record.get("size") or 0), file_name=file_name,
            caption=caption, ocr_text=ocr_text[:10000],
            stage=str(doc_meta.get("stage") or ""),
            grade=str(doc_meta.get("grade") or ""),
            subject=str(doc_meta.get("subject") or ""),
            textbook_version=str(doc_meta.get("textbook_version") or ""),
            chapter_path=str(getattr(block, "chapter_path", "") or ""),
            source_type=source_type,
            source_document_id=document_id, source_version_id=target_version,
            source_page=int(getattr(block, "page_number", 0) or 0),
            source_bbox=bbox, locator=str(extra.get("locator") or file_name),
            extraction_method=parser_name or source_type,
            extractor_version=parser_version or "v1",
            metadata={"document_file_name": doc.get("file_name") or "", "block_id": str(getattr(block, "block_id", ""))},
        )
        if result.get("deduplicated"):
            dedup += 1
        else:
            created += 1
        results.append({"image_id": result["image_id"], "deduplicated": bool(result.get("deduplicated"))})
    return {
        "document_id": document_id,
        "document_version_id": target_version,
        "images_found": found,
        "created": created,
        "deduplicated": dedup,
        "results": results,
    }


def enqueue_image_extract(
    db: Any, tenant_id: str, scene_id: str, document_id: str, version_id: str = "",
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    key_suffix = version_id or "latest"
    from cangqing_product import background_jobs as jobs

    return jobs.enqueue_job(
        tenant_id, _JOB_EXTRACT, f"image-extract:{document_id}:{key_suffix}",
        {
            "tenant_id": tenant_id, "scene_id": scene_id,
            "document_id": document_id, "document_version_id": version_id,
        },
        db=db,
    )


# ================================================================ 图片处理（OCR/描述/分类）
def process_image(db: Any, tenant_id: str, image_id: str, actor: str = "system") -> dict[str, Any]:
    rows = db.query(
        f"SELECT {_IMAGE_COLUMNS} FROM knowledge_image_asset WHERE id = ? AND tenant_id = ?",
        (image_id, tenant_id),
    )
    if not rows:
        return {"status": "missing"}
    image = _image_dict(rows[0])
    scene_id = image["scene_id"]
    settings = get_image_processing_settings(db)
    metadata = dict(image.get("metadata") or {})
    processing = dict(metadata.get("processing") or {}) if isinstance(metadata.get("processing"), dict) else {}
    now = _now()
    new_ocr_text = image["ocr_text"]
    # OCR
    if not settings.get("ocr_enabled"):
        processing["ocr"] = {"status": "disabled", "checked_at": now}
    else:
        try:
            storage = get_knowledge_storage(image["storage_backend"])
            raw = storage.get_object(ObjectRef(storage_backend=storage.backend, blob_key=image["blob_key"]))
            from cangqing_product.runtime.kernel.knowledge.parsing import ocr as ocr_mod

            if not ocr_mod.ocr_available():
                processing["ocr"] = {"status": "unavailable", "checked_at": now}
            else:
                result = ocr_mod.recognize_image(raw, mime=image["mime_type"])
                text = str(getattr(result, "text", "") or "").strip()
                if text:
                    new_ocr_text = text[:10000]
                conf = getattr(result, "confidence", None)
                processing["ocr"] = {
                    "status": "done", "checked_at": now, "chars": len(text),
                    "confidence": float(conf) if isinstance(conf, (int, float)) else None,
                }
        except Exception as exc:  # noqa: BLE001
            processing["ocr"] = {
                "status": "failed", "checked_at": now, "error": type(exc).__name__,
            }
    # 外部 AI 描述/分类：能力未接入时明确状态，不伪造
    configured = bool(str(settings.get("provider") or "").strip() and str(settings.get("model") or "").strip())
    for key, flag, label in (
        ("description", "description_enabled", "图片描述"),
        ("classify", "classify_enabled", "图片分类"),
    ):
        if not settings.get(flag):
            processing[key] = {"status": "disabled", "checked_at": now}
        elif not configured:
            processing[key] = {
                "status": "not_configured", "checked_at": now,
                "note": f"外部{label}能力未配置 provider/model，未生成结果",
            }
        else:
            processing[key] = {
                "status": "not_integrated", "checked_at": now,
                "note": f"外部{label}适配器尚未接入，未生成结果",
            }
    metadata["processing"] = processing
    db.execute(
        "UPDATE knowledge_image_asset SET ocr_text = ?, metadata = ?, updated_by = ?, updated_at = ? "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (new_ocr_text, dumps(metadata), actor[:128], now, image_id, tenant_id, scene_id),
    )
    return get_image_detail(db, tenant_id, scene_id, image_id, image["knowledge_base_id"])


def enqueue_image_process(
    db: Any, tenant_id: str, scene_id: str, image_id: str, actor: str = "system",
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    _require_image(db, tenant_id, scene_id, image_id, knowledge_base_id)
    from cangqing_product import background_jobs as jobs

    biz_key = f"image-process:{image_id}:{uuid.uuid4().hex[:12]}"
    return jobs.enqueue_job(
        tenant_id, _JOB_PROCESS, biz_key,
        {"tenant_id": tenant_id, "scene_id": scene_id, "image_id": image_id, "actor": actor},
        db=db,
    )


# ================================================================ 查询/详情/元数据更新
def _image_relations(db: Any, tenant_id: str, scene_id: str, asset_id: str) -> list[dict[str, Any]]:
    rows = db.query(
        f"SELECT {_RELATION_COLUMNS} FROM knowledge_asset_relation "
        "WHERE tenant_id = ? AND scene_id = ? AND (from_asset_id = ? OR to_asset_id = ?) "
        "ORDER BY created_at DESC",
        (tenant_id, scene_id, asset_id, asset_id),
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        rid, _tid, _sid, from_id, to_id, rel_type, metadata, created_by, created_at = row
        other_id = str(to_id) if str(from_id) == asset_id else str(from_id)
        other_rows = db.query(
            "SELECT id, title, asset_type, status FROM knowledge_asset "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (other_id, tenant_id, scene_id),
        )
        out.append({
            "id": str(rid),
            "from_asset_id": str(from_id),
            "to_asset_id": str(to_id),
            "relation_type": str(rel_type),
            "direction": "out" if str(from_id) == asset_id else "in",
            "metadata": loads(metadata, {}),
            "created_by": str(created_by or ""),
            "created_at": iso_value(created_at),
            "related_asset": (
                {
                    "id": str(other_rows[0][0]), "title": str(other_rows[0][1] or ""),
                    "asset_type": str(other_rows[0][2] or ""), "status": str(other_rows[0][3] or ""),
                }
                if other_rows else None
            ),
        })
    return out


def get_image_detail(
    db: Any, tenant_id: str, scene_id: str, image_id: str,
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    image = _require_image(db, tenant_id, scene_id, image_id, knowledge_base_id)
    out = _image_public(image)
    sources = db.query(
        f"SELECT {_SOURCE_COLUMNS} FROM knowledge_asset_source "
        "WHERE tenant_id = ? AND scene_id = ? AND asset_id = ? ORDER BY created_at DESC",
        (tenant_id, scene_id, image["asset_id"]),
    )
    out["sources"] = [_source_dict(r) for r in sources]
    reviews = db.query(
        f"SELECT {_REVIEW_COLUMNS} FROM knowledge_asset_review "
        "WHERE tenant_id = ? AND scene_id = ? AND asset_id = ? ORDER BY created_at DESC",
        (tenant_id, scene_id, image["asset_id"]),
    )
    out["reviews"] = [_review_dict(r) for r in reviews]
    out["relations"] = _image_relations(db, tenant_id, scene_id, image["asset_id"])
    out["cited_by_count"] = sum(
        1 for rel in out["relations"] if rel["direction"] == "in"
    )
    return out


def list_images(
    db: Any, tenant_id: str, scene_id: str, *,
    q: str = "", image_type: str = "", stage: str = "", grade: str = "",
    subject: str = "", textbook_version: str = "", source_type: str = "",
    status: str = "", review_status: str = "", document_id: str = "",
    knowledge_base_id: str = "", published_only: bool = False,
    limit: Any = 20, offset: Any = 0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    require_scene(db, tenant_id, scene_id)
    try:
        size = max(1, min(int(limit or 20), 200))
    except (TypeError, ValueError):
        size = 20
    try:
        off = max(0, int(offset or 0))
    except (TypeError, ValueError):
        off = 0
    where = ["tenant_id = ?", "scene_id = ?"]
    params: list[Any] = [tenant_id, scene_id]
    if knowledge_base_id:
        where.append("knowledge_base_id = ?")
        params.append(knowledge_base_id)
    if image_type:
        where.append("image_type = ?")
        params.append(_validate_image_type(image_type))
    for key, value in (
        ("stage", stage), ("grade", grade), ("subject", subject),
        ("textbook_version", textbook_version),
    ):
        if value:
            where.append(f"{key} = ?")
            params.append(str(value))
    if source_type:
        where.append("source_type = ?")
        params.append(_validate_source_type(source_type))
    if status:
        if status not in IMAGE_STATUSES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知图片状态", 422)
        where.append("status = ?")
        params.append(status)
    if review_status:
        if review_status not in REVIEW_STATUSES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知审核状态", 422)
        where.append("review_status = ?")
        params.append(review_status)
    if document_id:
        where.append("source_document_id = ?")
        params.append(document_id)
    if published_only:
        where.append("status = 'published'")
    kw = str(q or "").strip().lower()
    if kw:
        like = f"%{kw}%"
        where.append(
            "(LOWER(title) LIKE ? OR LOWER(description) LIKE ? OR LOWER(file_name) LIKE ? "
            "OR LOWER(ocr_text) LIKE ? OR LOWER(caption) LIKE ? OR LOWER(chapter_path) LIKE ? "
            "OR LOWER(tags) LIKE ? OR LOWER(knowledge_points) LIKE ?)"
        )
        params.extend([like] * 8)
    clause = " AND ".join(where)
    total = int(db.query(
        f"SELECT COUNT(*) FROM knowledge_image_asset WHERE {clause}", tuple(params)
    )[0][0] or 0)
    rows = db.query(
        f"SELECT {_IMAGE_COLUMNS} FROM knowledge_image_asset WHERE {clause} "
        "ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
        tuple(params) + (size, off),
    )
    items = [_image_public(_image_dict(r)) for r in rows]
    return items, {
        "limit": size, "offset": off, "total": total,
        "has_more": off + len(items) < total, "next_cursor": None,
    }


def get_image_facets(
    db: Any, tenant_id: str, scene_id: str, knowledge_base_id: str = "",
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    base_clause = " AND knowledge_base_id = ?" if knowledge_base_id else ""
    base_params: tuple[Any, ...] = (tenant_id, scene_id, knowledge_base_id) if knowledge_base_id else (tenant_id, scene_id)
    rows = db.query(
        "SELECT stage, grade, subject, textbook_version, COUNT(*) FROM knowledge_image_asset "
        "WHERE tenant_id = ? AND scene_id = ?" + base_clause +
        " GROUP BY stage, grade, subject, textbook_version",
        base_params,
    )
    stage_order: list[str] = []
    stage_map: dict[str, dict[str, Any]] = {}
    for stage, grade, subject, textbook_version, count in rows:
        st = str(stage or "")
        if not st:
            continue
        if st not in stage_map:
            stage_map[st] = {"name": st, "count": 0, "children": {}}
            stage_order.append(st)
        node_stage = stage_map[st]
        node_stage["count"] += int(count or 0)
        gr = str(grade or "")
        if not gr:
            continue
        grades = node_stage["children"]
        if gr not in grades:
            grades[gr] = {"name": gr, "count": 0, "children": {}}
        node_grade = grades[gr]
        node_grade["count"] += int(count or 0)
        subj = str(subject or "")
        if not subj:
            continue
        subjects = node_grade["children"]
        if subj not in subjects:
            subjects[subj] = {"name": subj, "count": 0, "children": {}}
        node_subject = subjects[subj]
        node_subject["count"] += int(count or 0)
        tb = str(textbook_version or "")
        if not tb:
            continue
        textbooks = node_subject["children"]
        if tb not in textbooks:
            textbooks[tb] = {"name": tb, "count": 0}
        textbooks[tb]["count"] += int(count or 0)
    hierarchy: list[dict[str, Any]] = []
    for st in stage_order:
        node_stage = stage_map[st]
        stage_children = []
        for gr, node_grade in node_stage["children"].items():
            grade_children = []
            for subj, node_subject in node_grade["children"].items():
                textbook_children = [
                    {"name": tb, "count": info["count"]}
                    for tb, info in node_subject["children"].items()
                ]
                grade_children.append({
                    "name": subj, "count": node_subject["count"], "children": textbook_children,
                })
            stage_children.append({
                "name": gr, "count": node_grade["count"], "children": grade_children,
            })
        hierarchy.append({"name": st, "count": node_stage["count"], "children": stage_children})
    def _group(column: str) -> list[dict[str, Any]]:
        g_rows = db.query(
            f"SELECT {column}, COUNT(*) FROM knowledge_image_asset WHERE tenant_id = ? AND scene_id = ?"
            + base_clause + f" GROUP BY {column} ORDER BY COUNT(*) DESC",
            base_params,
        )
        return [{"name": str(r[0] or ""), "count": int(r[1] or 0)} for r in g_rows]

    totals_rows = db.query(
        "SELECT COUNT(*), COALESCE(SUM(file_size), 0), "
        "SUM(CASE WHEN source_type = 'manual_upload' THEN 1 ELSE 0 END), "
        "SUM(CASE WHEN source_type <> 'manual_upload' THEN 1 ELSE 0 END), "
        "SUM(CASE WHEN status = 'published' THEN 1 ELSE 0 END) "
        "FROM knowledge_image_asset WHERE tenant_id = ? AND scene_id = ?" + base_clause,
        base_params,
    )[0]
    return {
        "scene_id": scene_id,
        "hierarchy": hierarchy,
        "image_types": _group("image_type"),
        "source_types": _group("source_type"),
        "statuses": _group("status"),
        "review_statuses": _group("review_status"),
        "totals": {
            "images": int(totals_rows[0] or 0),
            "total_size": int(totals_rows[1] or 0),
            "manual_uploads": int(totals_rows[2] or 0),
            "extracted": int(totals_rows[3] or 0),
            "published": int(totals_rows[4] or 0),
        },
    }


def update_image(
    db: Any, tenant_id: str, scene_id: str, image_id: str, actor: str, body: dict[str, Any],
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    image = _require_image(db, tenant_id, scene_id, image_id, knowledge_base_id)
    allowed = {
        "title", "description", "image_type", "stage", "grade", "subject",
        "textbook_version", "chapter_path", "knowledge_points", "tags", "ocr_text",
        "license_type", "source_note", "metadata",
    }
    unknown = set(body) - allowed
    if unknown:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", f"不支持修改字段: {', '.join(sorted(unknown))}", 422)
    title = _text(body.get("title", image["title"]), field="title", max_len=200, required=True)
    description = _text(body.get("description", image["description"]), field="description", max_len=2000)
    image_type = _validate_image_type(body.get("image_type", image["image_type"]))
    stage = _text(body.get("stage", image["stage"]), field="stage", max_len=100)
    grade = _text(body.get("grade", image["grade"]), field="grade", max_len=100)
    subject = _text(body.get("subject", image["subject"]), field="subject", max_len=100)
    textbook_version = _text(body.get("textbook_version", image["textbook_version"]), field="textbook_version", max_len=200)
    chapter_path = _text(body.get("chapter_path", image["chapter_path"]), field="chapter_path", max_len=500)
    knowledge_points = _string_list(
        body.get("knowledge_points", image["knowledge_points"]), field="knowledge_points",
    )
    tags = _string_list(body.get("tags", image["tags"]), field="tags")
    ocr_text = _text(body.get("ocr_text", image["ocr_text"]), field="ocr_text", max_len=10000)
    license_type = _text(body.get("license_type", image["license_type"]), field="license_type", max_len=100)
    source_note = _text(body.get("source_note", image["source_note"]), field="source_note", max_len=500)
    metadata = dict(image.get("metadata") or {})
    if "metadata" in body:
        if not isinstance(body.get("metadata"), dict):
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "metadata 必须为对象", 422)
        metadata.update(body.get("metadata") or {})
    now = _now()
    with db.transaction():
        db.execute(
            "UPDATE knowledge_image_asset SET title = ?, description = ?, image_type = ?, "
            "stage = ?, grade = ?, subject = ?, textbook_version = ?, chapter_path = ?, "
            "knowledge_points = ?, tags = ?, ocr_text = ?, license_type = ?, source_note = ?, "
            "metadata = ?, updated_by = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (
                title, description, image_type, stage, grade, subject, textbook_version,
                chapter_path, dumps(knowledge_points), dumps(tags), ocr_text, license_type,
                source_note, dumps(metadata), actor[:128], now, image_id, tenant_id, scene_id,
            ),
        )
        db.execute(
            "UPDATE knowledge_asset SET title = ?, description = ?, metadata = ?, "
            "version = version + 1, updated_by = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (
                title, description,
                dumps({
                    "image_type": image_type, "stage": stage, "grade": grade, "subject": subject,
                    "textbook_version": textbook_version, "sha256": image["sha256"],
                }),
                actor[:128], now, image["asset_id"], tenant_id, scene_id,
            ),
        )
    return get_image_detail(db, tenant_id, scene_id, image_id, knowledge_base_id)


# ================================================================ 审核/生命周期
def _insert_image_review(
    db: Any, tenant_id: str, scene_id: str, image: dict[str, Any], actor: str,
    action: str, status: str, reason: str, before: dict[str, Any],
    after: dict[str, Any], now: str,
) -> None:
    db.execute(
        "INSERT INTO knowledge_asset_review "
        "(id, tenant_id, scene_id, asset_id, asset_type, review_type, action, status, reviewer, "
        "reason, before_json, after_json, ref_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            new_id(), tenant_id, scene_id, image["asset_id"], "image", "image_review", action,
            status, actor[:128], (reason or "")[:500], dumps(before), dumps(after),
            image["id"], now,
        ),
    )


def _apply_image_action(
    db: Any, tenant_id: str, scene_id: str, image: dict[str, Any], actor: str,
    action: str, reason: str, now: str,
) -> dict[str, Any]:
    before = {"status": image["status"], "review_status": image["review_status"]}
    new_status = image["status"]
    new_review = image["review_status"]
    if action == "submit_review":
        if image["status"] != "draft":
            raise O5Error("KNOWLEDGE_IMAGE_INVALID_STATE", "仅草稿图片可提交审核", 409)
        new_status = "pending_review"
        new_review = "pending"
    elif action == "approve":
        if image["status"] != "pending_review":
            raise O5Error("KNOWLEDGE_IMAGE_INVALID_STATE", "仅待审核图片可审核通过", 409)
        new_status = "ready"
        new_review = "approved"
    elif action == "reject":
        if image["status"] != "pending_review":
            raise O5Error("KNOWLEDGE_IMAGE_INVALID_STATE", "仅待审核图片可驳回", 409)
        new_status = "draft"
        new_review = "rejected"
    elif action == "publish":
        if image["review_status"] != "approved" or image["status"] in ("draft", "pending_review", "archived"):
            raise O5Error("KNOWLEDGE_IMAGE_REVIEW_REQUIRED", "需先审核通过后才能发布", 409)
        new_status = "published"
        new_review = "approved"
    elif action == "archive":
        if image["status"] == "archived":
            return image
        new_status = "archived"
    with db.transaction():
        db.execute(
            "UPDATE knowledge_image_asset SET status = ?, review_status = ?, updated_by = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (new_status, new_review, actor[:128], now, image["id"], tenant_id, scene_id),
        )
        db.execute(
            "UPDATE knowledge_asset SET status = ?, review_status = ?, updated_by = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (new_status, new_review, actor[:128], now, image["asset_id"], tenant_id, scene_id),
        )
        _insert_image_review(
            db, tenant_id, scene_id, image, actor, action, new_status, reason, before,
            {"status": new_status, "review_status": new_review}, now,
        )
    return _require_image(db, tenant_id, scene_id, image["id"], image["knowledge_base_id"])


def image_action(
    db: Any, tenant_id: str, scene_id: str, image_id: str, actor: str, body: dict[str, Any],
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    image = _require_image(db, tenant_id, scene_id, image_id, knowledge_base_id)
    action = str(body.get("action") or "").strip().lower()
    if action not in REVIEW_ACTIONS:
        raise O5Error(
            "KNOWLEDGE_INVALID_INPUT",
            f"action 仅支持 {'/'.join(REVIEW_ACTIONS)}",
            422,
        )
    reason = str(body.get("reason") or "").strip()[:500]
    updated = _apply_image_action(
        db, tenant_id, scene_id, image, actor, action, reason, _now(),
    )
    return get_image_detail(db, tenant_id, scene_id, updated["id"], knowledge_base_id)


def batch_image_action(
    db: Any, tenant_id: str, scene_id: str, image_ids: list[str], actor: str, body: dict[str, Any],
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    ids = [str(i).strip() for i in image_ids if str(i).strip()]
    if not ids:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "image_ids 不能为空", 422)
    if len(ids) > 200:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "单次批量操作不能超过 200 张图片", 422)
    action = str(body.get("action") or "").strip().lower()
    if action not in REVIEW_ACTIONS:
        raise O5Error(
            "KNOWLEDGE_INVALID_INPUT",
            f"action 仅支持 {'/'.join(REVIEW_ACTIONS)}",
            422,
        )
    reason = str(body.get("reason") or "").strip()[:500]
    results: list[dict[str, Any]] = []
    succeeded = failed = 0
    for image_id in ids:
        try:
            image = _require_image(db, tenant_id, scene_id, image_id, knowledge_base_id)
            updated = _apply_image_action(
                db, tenant_id, scene_id, image, actor, action, reason, _now(),
            )
            results.append({
                "image_id": image_id, "ok": True, "status": updated["status"],
                "review_status": updated["review_status"],
            })
            succeeded += 1
        except O5Error as exc:
            results.append({
                "image_id": image_id, "ok": False, "error_code": exc.code,
                "message": exc.message,
            })
            failed += 1
    return {
        "action": action,
        "total": len(ids),
        "succeeded": succeeded,
        "failed": failed,
        "results": results,
    }


def image_content_stream(
    db: Any, tenant_id: str, scene_id: str, image_id: str,
    knowledge_base_id: str | None = None,
) -> tuple[Any, str, str, int]:
    require_scene(db, tenant_id, scene_id)
    image = _require_image(db, tenant_id, scene_id, image_id, knowledge_base_id)
    storage = get_knowledge_storage(image["storage_backend"])
    ref = ObjectRef(storage_backend=image["storage_backend"] or storage.backend, blob_key=image["blob_key"])
    try:
        stream = storage.get_object_stream(ref)
    except KnowledgeStorageError as exc:
        raise O5Error("KNOWLEDGE_FILE_STORAGE_FAILED", f"读取图片失败: {exc}", 503) from exc
    return stream, image["file_name"] or f"{image_id}.bin", image["mime_type"] or "application/octet-stream", image["file_size"]


# ================================================================ 后台任务 handler
def _handle_image_extract(payload: dict[str, Any]) -> None:
    tenant_id = str(payload.get("tenant_id") or "default")
    scene_id = str(payload.get("scene_id") or "")
    document_id = str(payload.get("document_id") or "")
    version_id = str(payload.get("document_version_id") or "")
    if not scene_id or not document_id:
        return
    from cangqing_product.runtime.storage.db import Database

    db = Database(tenant_id=tenant_id)
    try:
        extract_images_from_document(db, tenant_id, scene_id, document_id, version_id)
    finally:
        try:
            db.close()
        except Exception:  # noqa: BLE001
            pass


def _handle_image_process(payload: dict[str, Any]) -> None:
    tenant_id = str(payload.get("tenant_id") or "default")
    image_id = str(payload.get("image_id") or "")
    if not image_id:
        return
    from cangqing_product.runtime.storage.db import Database

    db = Database(tenant_id=tenant_id)
    try:
        process_image(db, tenant_id, image_id, actor=str(payload.get("actor") or "system"))
    finally:
        try:
            db.close()
        except Exception:  # noqa: BLE001
            pass


HANDLERS = {
    _JOB_EXTRACT: _handle_image_extract,
    _JOB_PROCESS: _handle_image_process,
}


__all__ = [
    "HANDLERS",
    "IMAGE_SOURCE_TYPES",
    "IMAGE_STATUSES",
    "IMAGE_TYPES",
    "PROCESSING_DEFAULTS",
    "PROCESSING_SETTING_KEY",
    "REVIEW_ACTIONS",
    "batch_image_action",
    "create_image_from_upload",
    "enqueue_image_extract",
    "enqueue_image_process",
    "extract_images_from_document",
    "get_image_detail",
    "get_image_facets",
    "get_image_processing_settings",
    "image_action",
    "image_content_stream",
    "list_images",
    "max_image_bytes",
    "process_image",
    "register_extracted_image",
    "save_image_processing_settings",
    "update_image",
]
