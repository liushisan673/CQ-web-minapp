"""O5 文档、版本与上传下载（独立 knowledge_scene_* 表 + KnowledgeStorage）。

约束（V1.1 01/02/03）：
- 不写入旧 knowledge_document / knowledge_chunk；
- 上传原始字节经 KnowledgeStorage 保存，DB 只存 storage_backend + opaque blob_key；
- 版本不可变；同名上传默认新版本；失败文档可见可重试；软删除立即不可检索并写 outbox 补偿。
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import mimetypes
import os
import re
import uuid
import zipfile
from pathlib import Path
from typing import Any, Iterator

from cangqing_product.knowledge_scenes import (
    DOCUMENT_SOURCES,
    DOCUMENT_STATUSES,
    INGEST_ACTIVE_STATUSES,
    O5Error,
    decode_cursor,
    dumps,
    encode_cursor,
    iso_value,
    loads,
    new_id,
    page_limit,
    require_base,
    require_scene,
    require_writable_scope,
    validate_content_type,
    validate_document_metadata,
    validate_source,
)
from cangqing_product.knowledge_storage import (
    KnowledgeStorageError,
    ObjectRef,
    get_knowledge_storage,
)

logger = logging.getLogger("cangqing_product.knowledge_scene_documents")

_ALLOWED_EXTENSIONS = (
    ".txt", ".md", ".markdown", ".csv", ".json", ".yaml", ".yml", ".log",
    ".pdf", ".docx", ".xlsx",
)
_TEXT_EXTENSIONS = (".txt", ".md", ".markdown", ".csv", ".json", ".yaml", ".yml", ".log")
_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_IDEM_RE = re.compile(r"^[\x21-\x7e]{8,128}$")
PIPELINE_VERSION = "v2"


def _env_int(name: str, default: int, minimum: int = 1, maximum: int = 10000) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, min(int(raw), maximum))
    except ValueError:
        return default


def max_upload_bytes() -> int:
    return _env_int("CQ_O5_KNOWLEDGE_MAX_UPLOAD_MB", 200, 1, 2048) * 1024 * 1024


def max_pdf_pages() -> int:
    from cangqing_product.runtime.kernel.knowledge.parsing import settings as parsing_settings

    legacy = os.environ.get("CQ_KB_MAX_PDF_PAGES", "").strip()
    if legacy and not os.environ.get("CQ_O5_KNOWLEDGE_MAX_PDF_PAGES", "").strip():
        try:
            return max(1, min(int(legacy), 10000))
        except ValueError:
            pass
    return parsing_settings.max_pdf_pages()


def max_zip_uncompressed_bytes() -> int:
    return _env_int("CQ_O5_KNOWLEDGE_MAX_UNCOMPRESSED_MB", 500, 1, 4096) * 1024 * 1024


def max_zip_entries() -> int:
    return _env_int("CQ_O5_KNOWLEDGE_MAX_ZIP_ENTRIES", 10000, 1, 50000)


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------- 文件校验
def validate_filename(filename: str) -> str:
    name = Path(str(filename or "").replace("\\", "/")).name.strip()
    if not name or name in (".", ".."):
        raise O5Error("KNOWLEDGE_FILE_TYPE_UNSUPPORTED", "文件名不合法或不支持的类型", 415)
    if len(name) > 200 or any(ord(ch) < 32 for ch in name):
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "文件名过长或包含非法字符", 422)
    suffix = Path(name).suffix.lower()
    if suffix not in _ALLOWED_EXTENSIONS:
        raise O5Error(
            "KNOWLEDGE_FILE_TYPE_UNSUPPORTED",
            f"不支持的文件类型: {suffix or '无后缀'}",
            415,
            {"allowed_extensions": list(_ALLOWED_EXTENSIONS)},
        )
    return name


def _decode_text(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise O5Error("KNOWLEDGE_FILE_TYPE_UNSUPPORTED", "文本编码无法识别（仅支持 UTF-8 / GB18030）", 415)


def _validate_zip(raw: bytes, filename: str) -> None:
    suffix = Path(filename).suffix.lower()
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            infos = zf.infolist()
            if len(infos) > max_zip_entries():
                raise O5Error("KNOWLEDGE_FILE_TOO_LARGE", "压缩包条目数量超限", 413)
            total = 0
            names: set[str] = set()
            for info in infos:
                name = str(info.filename or "")
                if name.startswith("/") or ".." in name.split("/") or "\\" in name:
                    raise O5Error("KNOWLEDGE_FILE_TYPE_UNSUPPORTED", "压缩包包含非法路径", 415)
                if info.flag_bits & 0x1:
                    raise O5Error("KNOWLEDGE_FILE_TYPE_UNSUPPORTED", "不支持加密压缩包", 415)
                names.add(name)
                total += int(info.file_size or 0)
                if total > max_zip_uncompressed_bytes():
                    raise O5Error("KNOWLEDGE_FILE_TOO_LARGE", "压缩包解压后大小超限", 413)
                if info.file_size and info.compress_size and info.file_size > max(1, info.compress_size) * 200:
                    raise O5Error("KNOWLEDGE_FILE_TYPE_UNSUPPORTED", "疑似压缩炸弹，已拒绝", 415)
            if suffix == ".docx" and "word/document.xml" not in names:
                raise O5Error("KNOWLEDGE_FILE_TYPE_UNSUPPORTED", "DOCX 文件结构不合法", 415)
            if suffix == ".xlsx" and "xl/workbook.xml" not in names:
                raise O5Error("KNOWLEDGE_FILE_TYPE_UNSUPPORTED", "XLSX 文件结构不合法", 415)
    except zipfile.BadZipFile as exc:
        raise O5Error("KNOWLEDGE_FILE_TYPE_UNSUPPORTED", "文件损坏或不是合法的 Office 文档", 415) from exc


def _validate_pdf(raw: bytes) -> None:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw))
        if getattr(reader, "is_encrypted", False):
            raise O5Error("KNOWLEDGE_FILE_TYPE_UNSUPPORTED", "不支持加密 PDF", 415)
        pages = len(reader.pages)
    except O5Error:
        raise
    except Exception as exc:  # noqa: BLE001
        raise O5Error("KNOWLEDGE_FILE_TYPE_UNSUPPORTED", "PDF 文件损坏或无法解析", 415) from exc
    if pages <= 0:
        raise O5Error("KNOWLEDGE_FILE_TYPE_UNSUPPORTED", "PDF 无有效页面", 415)
    if pages > max_pdf_pages():
        raise O5Error(
            "KNOWLEDGE_FILE_TOO_LARGE",
            f"PDF 页数超过上限（{pages} > {max_pdf_pages()}）",
            413,
        )


def inspect_upload(filename: str, raw: bytes) -> tuple[str, str, str]:
    """Stage A 文件校验：返回 (clean_filename, mime_type, content_sha256)。"""
    if not raw:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "文件不能为空", 422)
    clean_name = validate_filename(filename)
    if len(raw) > max_upload_bytes():
        raise O5Error(
            "KNOWLEDGE_FILE_TOO_LARGE",
            f"文件大小超过上限（{max_upload_bytes() // (1024 * 1024)}MB）",
            413,
        )
    suffix = Path(clean_name).suffix.lower()
    stripped = raw.lstrip()
    if stripped.startswith(b"%PDF-"):
        if suffix != ".pdf":
            raise O5Error("KNOWLEDGE_FILE_TYPE_UNSUPPORTED", "文件内容与扩展名不匹配", 415)
        mime = "application/pdf"
        _validate_pdf(raw)
    elif raw.startswith(b"PK\x03\x04"):
        if suffix not in (".docx", ".xlsx"):
            raise O5Error("KNOWLEDGE_FILE_TYPE_UNSUPPORTED", "文件内容与扩展名不匹配", 415)
        _validate_zip(raw, clean_name)
        mime = _DOCX_MIME if suffix == ".docx" else _XLSX_MIME
    else:
        if suffix not in _TEXT_EXTENSIONS:
            raise O5Error("KNOWLEDGE_FILE_TYPE_UNSUPPORTED", "文件内容与扩展名不匹配", 415)
        if b"\x00" in raw[:4096]:
            raise O5Error("KNOWLEDGE_FILE_TYPE_UNSUPPORTED", "文本文件包含二进制内容", 415)
        text = _decode_text(raw)
        if not text.strip():
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "文件内容不能为空", 422)
        mime = {
            ".md": "text/markdown",
            ".markdown": "text/markdown",
            ".csv": "text/csv",
            ".json": "application/json",
            ".yaml": "application/yaml",
            ".yml": "application/yaml",
            ".log": "text/plain",
        }.get(suffix, "text/plain")
    sha = hashlib.sha256(raw).hexdigest()
    return clean_name, mime, sha


# ---------------------------------------------------------------- 行映射
_DOC_COLUMNS = (
    "id, tenant_id, scene_id, knowledge_base_id, document_key, file_name, source, "
    "content_type, mime_type, metadata, metadata_schema_version, current_version_id, "
    "status, deleted_at, created_by, updated_by, created_at, updated_at"
)
_VERSION_COLUMNS = (
    "id, tenant_id, scene_id, knowledge_base_id, document_id, version_no, file_name, "
    "mime_type, file_size, content_sha256, storage_backend, blob_key, "
    "extracted_text_sha256, parser_name, parser_version, status, source_info, "
    "created_by, created_at, error_code, error_message"
)
_RUN_COLUMNS = (
    "id, tenant_id, scene_id, knowledge_base_id, document_id, document_version_id, "
    "job_id, status, progress, stage, attempt, idempotency_key, pipeline_version, "
    "parser_result, chunk_count, embedding_count, vector_indexed_count, fts_indexed_count, "
    "retrieval_health, error_code, error_message, started_at, finished_at, created_at, updated_at, "
    "total_pages, processed_pages, structured_ref, embedding_profile"
)


def _doc_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        did, tenant_id, scene_id, base_id, doc_key, file_name, source, content_type,
        mime_type, metadata, schema_version, current_version_id, status, deleted_at,
        created_by, updated_by, created_at, updated_at,
    ) = row
    return {
        "id": str(did),
        "tenant_id": str(tenant_id),
        "scene_id": str(scene_id),
        "knowledge_base_id": str(base_id),
        "document_key": str(doc_key),
        "file_name": str(file_name),
        "source": str(source or "upload"),
        "content_type": str(content_type or ""),
        "mime_type": str(mime_type or ""),
        "metadata": loads(metadata, {}),
        "metadata_schema_version": int(schema_version or 1),
        "current_version_id": str(current_version_id) if current_version_id else None,
        "status": str(status or "uploaded"),
        "deleted_at": iso_value(deleted_at),
        "created_by": str(created_by or ""),
        "updated_by": str(updated_by or ""),
        "created_at": iso_value(created_at),
        "updated_at": iso_value(updated_at),
    }


def _version_dict(row: tuple[Any, ...], *, include_storage: bool = False) -> dict[str, Any]:
    (
        vid, tenant_id, scene_id, base_id, document_id, version_no, file_name,
        mime_type, file_size, content_sha256, storage_backend, blob_key,
        extracted_text_sha256, parser_name, parser_version, status, source_info,
        created_by, created_at, error_code, error_message,
    ) = row
    item: dict[str, Any] = {
        "id": str(vid),
        "tenant_id": str(tenant_id),
        "scene_id": str(scene_id),
        "knowledge_base_id": str(base_id),
        "document_id": str(document_id),
        "version_no": int(version_no or 1),
        "file_name": str(file_name),
        "mime_type": str(mime_type or ""),
        "file_size": int(file_size or 0),
        "content_sha256": str(content_sha256 or ""),
        "extracted_text_sha256": str(extracted_text_sha256) if extracted_text_sha256 else None,
        "parser_name": str(parser_name) if parser_name else None,
        "parser_version": str(parser_version) if parser_version else None,
        "status": str(status or "uploaded"),
        "source_info": loads(source_info, {}),
        "created_by": str(created_by or ""),
        "created_at": iso_value(created_at),
        "error_code": str(error_code) if error_code else None,
        "error_message": str(error_message) if error_message else None,
    }
    if include_storage:
        item["storage_backend"] = str(storage_backend or "local")
        item["blob_key"] = str(blob_key or "")
    return item


def _version_public(row: tuple[Any, ...]) -> dict[str, Any]:
    item = _version_dict(row, include_storage=False)
    item.pop("tenant_id", None)
    return item


def _run_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    values = [iso_value(v) if i in (21, 22, 23, 24) else v for i, v in enumerate(row)]
    keys = [k.strip() for k in _RUN_COLUMNS.split(",")]
    data = dict(zip(keys, values))
    data["progress"] = int(data.get("progress") or 0)
    data["attempt"] = int(data.get("attempt") or 0)
    for key in (
        "chunk_count", "embedding_count", "vector_indexed_count", "fts_indexed_count",
        "total_pages", "processed_pages",
    ):
        data[key] = int(data.get(key) or 0)
    data["parser_result"] = loads(data.get("parser_result"), {})
    data.pop("tenant_id", None)
    return data


def require_document(
    db: Any, tenant_id: str, scene_id: str, base_id: str, document_id: str,
    *, allow_deleted: bool = False,
) -> dict[str, Any]:
    rows = db.query(
        f"SELECT {_DOC_COLUMNS} FROM knowledge_scene_document "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ? AND knowledge_base_id = ?",
        (document_id, tenant_id, scene_id, base_id),
    )
    if not rows:
        raise O5Error("KNOWLEDGE_DOCUMENT_NOT_FOUND", "文档不存在", 404)
    doc = _doc_dict(rows[0])
    if not allow_deleted and doc["status"] == "deleted":
        raise O5Error("KNOWLEDGE_DOCUMENT_NOT_FOUND", "文档不存在", 404)
    return doc


def _require_version(
    db: Any, tenant_id: str, scene_id: str, base_id: str, document_id: str, version_id: str
) -> dict[str, Any]:
    rows = db.query(
        f"SELECT {_VERSION_COLUMNS} FROM knowledge_document_version "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ? AND knowledge_base_id = ? "
        "AND document_id = ?",
        (version_id, tenant_id, scene_id, base_id, document_id),
    )
    if not rows:
        raise O5Error("KNOWLEDGE_DOCUMENT_NOT_FOUND", "文档版本不存在", 404)
    return _version_dict(rows[0], include_storage=True)


def get_ingest_run(db: Any, tenant_id: str, run_id: str) -> dict[str, Any] | None:
    rows = db.query(
        f"SELECT {_RUN_COLUMNS} FROM knowledge_ingest_run WHERE id = ? AND tenant_id = ?",
        (run_id, tenant_id),
    )
    return _run_dict(rows[0]) if rows else None


def _find_run_by_key(db: Any, tenant_id: str, idem_key: str) -> dict[str, Any] | None:
    rows = db.query(
        f"SELECT {_RUN_COLUMNS} FROM knowledge_ingest_run "
        "WHERE tenant_id = ? AND idempotency_key = ?",
        (tenant_id, idem_key),
    )
    return _run_dict(rows[0]) if rows else None


def _normalize_document_key(file_name: str) -> str:
    key = Path(file_name).name.strip().lower()
    key = re.sub(r"\s+", " ", key)[:200]
    return key or "document"


def _unique_document_key(db: Any, tenant_id: str, base_id: str, base_key: str) -> str:
    candidate = base_key
    for _ in range(5):
        rows = db.query(
            "SELECT 1 FROM knowledge_scene_document "
            "WHERE tenant_id = ? AND knowledge_base_id = ? AND document_key = ? "
            "AND deleted_at IS NULL LIMIT 1",
            (tenant_id, base_id, candidate),
        )
        if not rows:
            return candidate
        candidate = f"{base_key[:180]}-{uuid.uuid4().hex[:8]}"
    return f"{base_key[:160]}-{uuid.uuid4().hex}"


def _validate_idem_key(value: str | None, *, required: bool = False) -> str:
    key = str(value or "").strip()
    if not key:
        if required:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "缺少 Idempotency-Key", 422)
        return ""
    if not _IDEM_RE.fullmatch(key):
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "Idempotency-Key 长度需为 8-128 且仅 ASCII 字符", 422)
    return key


# ---------------------------------------------------------------- 上传
def upload_document(
    db: Any,
    tenant_id: str,
    actor: str,
    scene_id: str,
    base_id: str,
    *,
    file_name: str,
    raw: bytes,
    source: str = "upload",
    content_type: str = "",
    metadata: Any = None,
    duplicate_mode: str = "new_version",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    scene, base = require_writable_scope(db, tenant_id, scene_id, base_id)
    source_value = validate_source(source, default="upload")
    content_type_value = validate_content_type(content_type)
    mode = str(duplicate_mode or "new_version").strip()
    if mode not in ("new_version", "new_document"):
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "duplicate_mode 仅支持 new_version/new_document", 422)
    idem = _validate_idem_key(idempotency_key, required=False)
    if metadata is not None and isinstance(metadata, str):
        metadata = loads(metadata, {})
    clean_metadata = validate_document_metadata(metadata, scene["metadata_schema"])
    schema_version = int(scene["metadata_schema_version"])
    clean_name, mime, sha = inspect_upload(file_name, raw)

    run_idem_key = f"upload:{idem}" if idem else f"upload:{uuid.uuid4().hex}"
    if idem:
        existing_run = _find_run_by_key(db, tenant_id, run_idem_key)
        if existing_run is not None:
            if (
                existing_run["scene_id"] != scene_id
                or existing_run["knowledge_base_id"] != base_id
            ):
                raise O5Error(
                    "KNOWLEDGE_IDEMPOTENCY_CONFLICT",
                    "Idempotency-Key 已用于其他资源",
                    409,
                )
            return {
                "document_id": existing_run["document_id"],
                "version_id": existing_run["document_version_id"],
                "ingest_run_id": existing_run["id"],
                "status": "queued" if existing_run["status"] in ("queued",) else existing_run["status"],
                "replayed": True,
            }

    now = _now()
    # 定位或创建逻辑文档
    document_id = ""
    if mode == "new_version":
        key = _normalize_document_key(clean_name)
        rows = db.query(
            "SELECT id FROM knowledge_scene_document "
            "WHERE tenant_id = ? AND knowledge_base_id = ? AND document_key = ? "
            "AND deleted_at IS NULL LIMIT 1",
            (tenant_id, base_id, key),
        )
        if rows:
            document_id = str(rows[0][0])
        else:
            document_id = new_id()
    else:
        key = _unique_document_key(db, tenant_id, base_id, _normalize_document_key(clean_name))
        document_id = new_id()
    version_id = new_id()
    run_id = new_id()
    storage = get_knowledge_storage()
    object_key = storage.generate_object_key(
        tenant_id=tenant_id,
        scene_id=scene_id,
        knowledge_base_id=base_id,
        document_id=document_id,
        version_id=version_id,
    )
    try:
        ref = storage.put_object(
            io.BytesIO(raw),
            metadata={
                "tenant_id": tenant_id,
                "scene_id": scene_id,
                "knowledge_base_id": base_id,
                "document_id": document_id,
                "version_id": version_id,
                "file_name": clean_name,
                "mime_type": mime,
            },
            object_key=object_key,
        )
    except KnowledgeStorageError as exc:
        raise O5Error("KNOWLEDGE_FILE_STORAGE_FAILED", f"文件存储失败: {exc}", 503) from exc

    from cangqing_product import background_jobs as jobs

    job_payload = {
        "tenant_id": tenant_id,
        "scene_id": scene_id,
        "knowledge_base_id": base_id,
        "document_id": document_id,
        "document_version_id": version_id,
        "ingest_run_id": run_id,
        "pipeline_version": PIPELINE_VERSION,
    }
    try:
        with db.transaction():
            existing_doc = db.query(
                "SELECT id FROM knowledge_scene_document WHERE id = ? AND tenant_id = ?",
                (document_id, tenant_id),
            )
            if existing_doc:
                db.execute(
                    "UPDATE knowledge_scene_document SET file_name = ?, source = ?, content_type = ?, "
                    "mime_type = ?, metadata = ?, metadata_schema_version = ?, updated_by = ?, "
                    "updated_at = ? WHERE id = ? AND tenant_id = ?",
                    (
                        clean_name, source_value, content_type_value, mime, dumps(clean_metadata),
                        schema_version, actor[:128], now, document_id, tenant_id,
                    ),
                )
                version_no_row = db.query(
                    "SELECT COALESCE(MAX(version_no), 0) FROM knowledge_document_version "
                    "WHERE tenant_id = ? AND document_id = ?",
                    (tenant_id, document_id),
                )
                version_no = int(version_no_row[0][0] or 0) + 1
                db.execute(
                    "UPDATE knowledge_scene_document SET status = 'queued', updated_by = ?, updated_at = ? "
                    "WHERE id = ? AND tenant_id = ?",
                    (actor[:128], now, document_id, tenant_id),
                )
            else:
                version_no = 1
                db.execute(
                    "INSERT INTO knowledge_scene_document "
                    "(id, tenant_id, scene_id, knowledge_base_id, document_key, file_name, source, "
                    "content_type, mime_type, metadata, metadata_schema_version, current_version_id, "
                    "status, created_by, updated_by, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?, NULL, 'queued', ?, ?, ?, ?)",
                    (
                        document_id, tenant_id, scene_id, base_id, key, clean_name, source_value,
                        content_type_value, mime, dumps(clean_metadata), schema_version,
                        actor[:128], actor[:128], now, now,
                    ),
                )
            db.execute(
                "INSERT INTO knowledge_document_version "
                "(id, tenant_id, scene_id, knowledge_base_id, document_id, version_no, file_name, "
                "mime_type, file_size, content_sha256, storage_backend, blob_key, status, "
                "source_info, created_by, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?, 'uploaded', '{}', ?, ?)",
                (
                    version_id, tenant_id, scene_id, base_id, document_id, version_no,
                    clean_name, mime, len(raw), sha, ref.storage_backend, ref.blob_key,
                    actor[:128], now,
                ),
            )
            job = jobs.enqueue_job(
                tenant_id, "knowledge_ingest", run_id, job_payload, db=db,
            )
            db.execute(
                "INSERT INTO knowledge_ingest_run "
                "(id, tenant_id, scene_id, knowledge_base_id, document_id, document_version_id, "
                "job_id, status, progress, stage, attempt, idempotency_key, pipeline_version, "
                "created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?, 'queued', 0, 'queued', 0, ?, ?, ?, ?)",
                (
                    run_id, tenant_id, scene_id, base_id, document_id, version_id,
                    job.get("job_id", ""), run_idem_key, PIPELINE_VERSION, now, now,
                ),
            )
    except Exception:
        # 事务失败：清理孤儿对象；清理失败写补偿 outbox 并入队
        _compensate_orphan_blob(
            db, tenant_id, scene_id, base_id, document_id, version_id, ref,
        )
        raise
    # WP12：为文档创建/同步统一资产映射（失败不阻断上传，后续列表/回填会自愈）
    try:
        from cangqing_product import knowledge_assets as asset_mod

        asset_mod.sync_document_asset(db, tenant_id, scene_id, document_id, actor=actor[:128])
    except Exception:  # noqa: BLE001
        pass
    # WP13：按文档 metadata 约定字段自动归类教材目录（失败不阻断上传）
    try:
        from cangqing_product import knowledge_standards as standards_mod

        standards_mod.classify_document(
            db, tenant_id, scene_id, document_id, actor=actor[:128], mode="auto",
        )
    except Exception:  # noqa: BLE001
        pass
    return {
        "document_id": document_id,
        "version_id": version_id,
        "ingest_run_id": run_id,
        "status": "queued",
    }


def _compensate_orphan_blob(
    db: Any, tenant_id: str, scene_id: str, base_id: str,
    document_id: str, version_id: str, ref: ObjectRef,
) -> None:
    try:
        storage = get_knowledge_storage(ref.storage_backend)
        storage.delete_object(ref)
        return
    except Exception:  # noqa: BLE001
        logger.warning("上传事务失败后清理孤儿对象失败，写入补偿任务 blob=%s", ref.blob_key)
    try:
        from cangqing_product import background_jobs as jobs

        outbox_id = new_id()
        now = _now()
        op_key = f"orphan-blob:{ref.blob_key}"
        payload = {
            "tenant_id": tenant_id,
            "scene_id": scene_id,
            "knowledge_base_id": base_id,
            "document_id": document_id,
            "document_version_id": version_id,
            "storage_backend": ref.storage_backend,
            "blob_key": ref.blob_key,
            "orphan": True,
        }
        db.execute(
            "INSERT INTO knowledge_index_outbox "
            "(id, tenant_id, scene_id, knowledge_base_id, document_id, document_version_id, "
            "operation, operation_key, status, payload, attempt, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?, 'delete', ?, 'pending', ?, 0, ?, ?)",
            (
                outbox_id, tenant_id, scene_id, base_id, document_id, version_id,
                op_key, dumps(payload), now, now,
            ),
        )
        jobs.enqueue_job(
            tenant_id, "knowledge_index_cleanup", outbox_id,
            {
                "tenant_id": tenant_id, "scope": {
                    "scene_id": scene_id, "knowledge_base_id": base_id,
                }, "outbox_id": outbox_id,
            },
            db=db,
        )
    except Exception:  # noqa: BLE001
        logger.exception("写入孤儿对象补偿任务失败 blob=%s", ref.blob_key)


# ---------------------------------------------------------------- 查询
def _current_version_brief(db: Any, tenant_id: str, version_id: str | None) -> dict[str, Any] | None:
    if not version_id:
        return None
    rows = db.query(
        f"SELECT {_VERSION_COLUMNS} FROM knowledge_document_version "
        "WHERE id = ? AND tenant_id = ? LIMIT 1",
        (version_id, tenant_id),
    )
    if not rows:
        return None
    item = _version_public(rows[0])
    item.pop("tenant_id", None)
    return item


def _latest_run_for_doc(db: Any, tenant_id: str, document_id: str) -> dict[str, Any] | None:
    rows = db.query(
        f"SELECT {_RUN_COLUMNS} FROM knowledge_ingest_run "
        "WHERE tenant_id = ? AND document_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
        (tenant_id, document_id),
    )
    return _run_dict(rows[0]) if rows else None


def list_documents(
    db: Any, tenant_id: str, scene_id: str, base_id: str, *,
    q: str = "", status: str = "", source: str = "", content_type: str = "",
    limit: Any = 20, cursor: str | None = None, sort: str = "updated_at",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    require_scene(db, tenant_id, scene_id)
    require_base(db, tenant_id, scene_id, base_id)
    sort_map = {
        "updated_at": "updated_at DESC",
        "created_at": "created_at DESC",
        "file_name": "file_name ASC",
    }
    sort_key = str(sort or "updated_at").strip()
    if sort_key not in sort_map:
        raise O5Error("KNOWLEDGE_INVALID_SORT", "不支持的排序字段", 422)
    size = page_limit(limit)
    offset = decode_cursor(cursor)
    where = ["tenant_id = ?", "scene_id = ?", "knowledge_base_id = ?"]
    params: list[Any] = [tenant_id, scene_id, base_id]
    if status:
        if status not in DOCUMENT_STATUSES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知文档状态", 422)
        where.append("status = ?")
        params.append(status)
    else:
        where.append("deleted_at IS NULL")
    if source:
        if source not in DOCUMENT_SOURCES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知 source", 422)
        where.append("source = ?")
        params.append(source)
    if content_type:
        where.append("content_type = ?")
        params.append(content_type)
    kw = str(q or "").strip().lower()
    if kw:
        where.append("LOWER(file_name) LIKE ?")
        params.append(f"%{kw}%")
    clause = " AND ".join(where)
    total = int(db.query(
        f"SELECT COUNT(*) FROM knowledge_scene_document WHERE {clause}", tuple(params)
    )[0][0] or 0)
    rows = db.query(
        f"SELECT {_DOC_COLUMNS} FROM knowledge_scene_document WHERE {clause} "
        f"ORDER BY {sort_map[sort_key]}, id ASC LIMIT ? OFFSET ?",
        tuple(params) + (size, offset),
    )
    items: list[dict[str, Any]] = []
    for row in rows:
        doc = _doc_dict(row)
        doc.pop("tenant_id", None)
        current = _current_version_brief(db, tenant_id, doc.get("current_version_id"))
        doc["current_version"] = current
        latest = _latest_run_for_doc(db, tenant_id, doc["id"])
        doc["latest_ingest_status"] = latest["status"] if latest else ""
        doc["latest_ingest_run_id"] = latest["id"] if latest else ""
        items.append(doc)
    next_offset = offset + len(items)
    return items, {
        "limit": size,
        "next_cursor": encode_cursor(next_offset) if next_offset < total else None,
        "has_more": next_offset < total,
        "total": total,
    }


def get_document_detail(
    db: Any, tenant_id: str, scene_id: str, base_id: str, document_id: str
) -> dict[str, Any]:
    doc = require_document(db, tenant_id, scene_id, base_id, document_id)
    public = {k: v for k, v in doc.items() if k != "tenant_id"}
    public["current_version"] = _current_version_brief(db, tenant_id, doc.get("current_version_id"))
    public["versions_count"] = int(db.query(
        "SELECT COUNT(*) FROM knowledge_document_version "
        "WHERE tenant_id = ? AND document_id = ?",
        (tenant_id, document_id),
    )[0][0] or 0)
    latest = _latest_run_for_doc(db, tenant_id, document_id)
    public["latest_ingest_run"] = latest
    public["retrieval_health"] = latest.get("retrieval_health") if latest else "pending"
    return public


def list_versions(
    db: Any, tenant_id: str, scene_id: str, base_id: str, document_id: str
) -> list[dict[str, Any]]:
    require_document(db, tenant_id, scene_id, base_id, document_id, allow_deleted=True)
    rows = db.query(
        f"SELECT {_VERSION_COLUMNS} FROM knowledge_document_version "
        "WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ? AND document_id = ? "
        "ORDER BY version_no DESC",
        (tenant_id, scene_id, base_id, document_id),
    )
    return [_version_public(r) for r in rows]


def list_document_chunks(
    db: Any, tenant_id: str, scene_id: str, base_id: str,
    document_id: str, version_id: str, *, limit: Any = 20, cursor: str | None = None
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    require_document(db, tenant_id, scene_id, base_id, document_id, allow_deleted=True)
    _require_version(db, tenant_id, scene_id, base_id, document_id, version_id)
    size = page_limit(limit)
    offset = decode_cursor(cursor)
    total = int(db.query(
        "SELECT COUNT(*) FROM knowledge_scene_chunk "
        "WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ? "
        "AND document_version_id = ?",
        (tenant_id, scene_id, base_id, version_id),
    )[0][0] or 0)
    rows = db.query(
        "SELECT id, chunk_no, kind, heading_path, locator, text, char_start, char_end, metadata "
        "FROM knowledge_scene_chunk "
        "WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ? "
        "AND document_version_id = ? ORDER BY chunk_no ASC LIMIT ? OFFSET ?",
        (tenant_id, scene_id, base_id, version_id, size, offset),
    )
    items = [
        {
            "chunk_id": str(r[0]),
            "chunk_no": int(r[1] or 0),
            "kind": str(r[2] or "text"),
            "heading_path": str(r[3] or ""),
            "locator": str(r[4] or ""),
            "text": str(r[5] or ""),
            "char_start": int(r[6] or 0),
            "char_end": int(r[7] or 0),
            "metadata": loads(r[8], {}),
        }
        for r in rows
    ]
    next_offset = offset + len(items)
    return items, {
        "limit": size,
        "next_cursor": encode_cursor(next_offset) if next_offset < total else None,
        "has_more": next_offset < total,
        "total": total,
    }


def download_version(
    db: Any, tenant_id: str, scene_id: str, base_id: str,
    document_id: str, version_id: str,
) -> tuple[Iterator[bytes], str, str, int]:
    require_document(db, tenant_id, scene_id, base_id, document_id, allow_deleted=True)
    version = _require_version(db, tenant_id, scene_id, base_id, document_id, version_id)
    storage = get_knowledge_storage(version.get("storage_backend") or "local")
    ref = ObjectRef(
        storage_backend=version.get("storage_backend") or storage.backend,
        blob_key=version["blob_key"],
    )
    try:
        stream = storage.get_object_stream(ref)
    except KnowledgeStorageError as exc:
        raise O5Error("KNOWLEDGE_FILE_STORAGE_FAILED", f"读取文件失败: {exc}", 503) from exc
    return stream, version["file_name"], version.get("mime_type") or "application/octet-stream", int(version.get("file_size") or 0)


# ---------------------------------------------------------------- 软删除 / 重试
def soft_delete_document(
    db: Any, tenant_id: str, actor: str, scene_id: str, base_id: str, document_id: str,
    *, reason: str = "",
) -> dict[str, Any]:
    doc = require_document(db, tenant_id, scene_id, base_id, document_id)
    now = _now()
    outbox_id = new_id()
    job_payload = {
        "outbox_id": outbox_id,
        "tenant_id": tenant_id,
        "scene_id": scene_id,
        "knowledge_base_id": base_id,
        "document_id": document_id,
        "operation": "delete",
    }
    from cangqing_product import background_jobs as jobs

    with db.transaction():
        db.execute(
            "UPDATE knowledge_scene_document SET status = 'deleted', deleted_at = ?, "
            "updated_by = ?, updated_at = ? WHERE id = ? AND tenant_id = ? AND deleted_at IS NULL",
            (now, actor[:128], now, document_id, tenant_id),
        )
        db.execute(
            "INSERT INTO knowledge_index_outbox "
            "(id, tenant_id, scene_id, knowledge_base_id, document_id, document_version_id, "
            "operation, operation_key, status, payload, attempt, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?, 'delete', ?, 'pending', ?, 0, ?, ?)",
            (
                outbox_id, tenant_id, scene_id, base_id, document_id,
                doc.get("current_version_id") or "",
                f"doc-delete:{document_id}:{outbox_id}",
                dumps({"document_id": document_id, "reason": reason[:200], "all_versions": True}),
                now, now,
            ),
        )
        job = jobs.enqueue_job(
            tenant_id, "knowledge_index_cleanup", outbox_id, job_payload, db=db,
        )
    affected_agents = int(db.query(
        "SELECT COUNT(*) FROM knowledge_scene_agent_binding "
        "WHERE tenant_id = ? AND scene_id = ? AND status = 'active'",
        (tenant_id, scene_id),
    )[0][0] or 0)
    return {
        "document_id": document_id,
        "status": "deleted",
        "affected_agent_count": affected_agents,
        "cleanup": {
            "outbox_id": outbox_id,
            "job_id": job.get("job_id", ""),
            "status": "pending",
        },
    }


def retry_document(
    db: Any, tenant_id: str, actor: str, scene_id: str, base_id: str, document_id: str,
    *, idempotency_key: str | None = None,
) -> dict[str, Any]:
    require_writable_scope(db, tenant_id, scene_id, base_id)
    doc = require_document(db, tenant_id, scene_id, base_id, document_id)
    idem = _validate_idem_key(idempotency_key, required=True)
    run_idem_key = f"retry:{document_id}:{idem}"
    existing = _find_run_by_key(db, tenant_id, run_idem_key)
    if existing is not None:
        return {
            "document_id": existing["document_id"],
            "version_id": existing["document_version_id"],
            "ingest_run_id": existing["id"],
            "status": "queued" if existing["status"] == "queued" else existing["status"],
            "replayed": True,
        }
    # 选择失败版本：优先 current version（若 failed），否则最新版本
    version_id = doc.get("current_version_id") or ""
    if version_id:
        rows = db.query(
            "SELECT status FROM knowledge_document_version WHERE id = ? AND tenant_id = ?",
            (version_id, tenant_id),
        )
        if not rows or str(rows[0][0]) != "failed":
            latest_rows = db.query(
                "SELECT id, status FROM knowledge_document_version "
                "WHERE tenant_id = ? AND document_id = ? ORDER BY version_no DESC LIMIT 1",
                (tenant_id, document_id),
            )
            if latest_rows and str(latest_rows[0][1]) == "failed":
                version_id = str(latest_rows[0][0])
            else:
                raise O5Error("KNOWLEDGE_DOCUMENT_PROCESSING", "仅失败文档版本可重试", 409)
    else:
        latest_rows = db.query(
            "SELECT id, status FROM knowledge_document_version "
            "WHERE tenant_id = ? AND document_id = ? ORDER BY version_no DESC LIMIT 1",
            (tenant_id, document_id),
        )
        if not latest_rows or str(latest_rows[0][1]) != "failed":
            raise O5Error("KNOWLEDGE_DOCUMENT_PROCESSING", "仅失败文档版本可重试", 409)
        version_id = str(latest_rows[0][0])
    now = _now()
    run_id = new_id()
    attempt_row = db.query(
        "SELECT COALESCE(MAX(attempt), 0) FROM knowledge_ingest_run "
        "WHERE tenant_id = ? AND document_version_id = ?",
        (tenant_id, version_id),
    )
    attempt = int(attempt_row[0][0] or 0) + 1
    job_payload = {
        "tenant_id": tenant_id,
        "scene_id": scene_id,
        "knowledge_base_id": base_id,
        "document_id": document_id,
        "document_version_id": version_id,
        "ingest_run_id": run_id,
        "pipeline_version": PIPELINE_VERSION,
    }
    from cangqing_product import background_jobs as jobs

    with db.transaction():
        db.execute(
            "UPDATE knowledge_document_version SET status = 'uploaded', error_code = NULL, "
            "error_message = NULL WHERE id = ? AND tenant_id = ?",
            (version_id, tenant_id),
        )
        db.execute(
            "UPDATE knowledge_scene_document SET status = 'queued', updated_by = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ?",
            (actor[:128], now, document_id, tenant_id),
        )
        job = jobs.enqueue_job(tenant_id, "knowledge_ingest", run_id, job_payload, db=db)
        db.execute(
            "INSERT INTO knowledge_ingest_run "
            "(id, tenant_id, scene_id, knowledge_base_id, document_id, document_version_id, "
            "job_id, status, progress, stage, attempt, idempotency_key, pipeline_version, "
            "created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?, 'queued', 0, 'queued', ?, ?, ?, ?, ?)",
            (
                run_id, tenant_id, scene_id, base_id, document_id, version_id,
                job.get("job_id", ""), attempt, run_idem_key, PIPELINE_VERSION, now, now,
            ),
        )
    return {
        "document_id": document_id,
        "version_id": version_id,
        "ingest_run_id": run_id,
        "status": "queued",
    }


def list_ingest_runs(
    db: Any, tenant_id: str, scene_id: str, *, status: str = "", base_id: str = "",
    limit: Any = 20, cursor: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    require_scene(db, tenant_id, scene_id)
    size = page_limit(limit)
    offset = decode_cursor(cursor)
    where = ["tenant_id = ?", "scene_id = ?"]
    params: list[Any] = [tenant_id, scene_id]
    if base_id:
        where.append("knowledge_base_id = ?")
        params.append(base_id)
    if status:
        where.append("status = ?")
        params.append(status)
    clause = " AND ".join(where)
    total = int(db.query(
        f"SELECT COUNT(*) FROM knowledge_ingest_run WHERE {clause}", tuple(params)
    )[0][0] or 0)
    rows = db.query(
        f"SELECT {_RUN_COLUMNS} FROM knowledge_ingest_run WHERE {clause} "
        "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        tuple(params) + (size, offset),
    )
    items = [_run_dict(r) for r in rows]
    next_offset = offset + len(items)
    return items, {
        "limit": size,
        "next_cursor": encode_cursor(next_offset) if next_offset < total else None,
        "has_more": next_offset < total,
        "total": total,
    }


__all__ = [
    "PIPELINE_VERSION",
    "download_version",
    "get_document_detail",
    "get_ingest_run",
    "inspect_upload",
    "list_document_chunks",
    "list_documents",
    "list_ingest_runs",
    "list_versions",
    "require_document",
    "retry_document",
    "soft_delete_document",
    "upload_document",
]
