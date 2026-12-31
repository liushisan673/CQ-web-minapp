"""O5 文档加工流水线（升级版 v2）、索引发布、outbox 补偿与安全重建。

WP01–WP06 升级要点（复用 background_job / KnowledgeStorage / Chroma / FTS5 / RRF）：
- 统一结构化解析：pypdf 原生文本 / 扫描页 OCR(RapidOCR 或独立 OCR 服务) / MinerU 适配器 / DOCX 图片 OCR；
- 结构化产物与图片资产写入 KnowledgeStorage，数据库仅保存引用/计数/摘要；
- 教育教材 Chunk：章节/公式/表格/图注/例题-习题角色元数据；
- 分阶段状态与页数/批进度实时更新：page_detect → parsing → ocr → structuring → chunking
  → embedding → vector_indexing → fts_indexing → publishing → completed；
- 断点恢复：解析产物/分片持久化后重试可跳过已完成阶段；
- Embedding profile 一致性校验，禁止不同模型/维度混入同一索引；重建使用临时 collection
  验证后切换并保留旧 collection 供回退。
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from cangqing_product.knowledge_scene_documents import PIPELINE_VERSION
from cangqing_product.knowledge_scenes import (
    INGEST_ACTIVE_STATUSES,
    O5Error,
    dumps,
    effective_configs,
    iso_value,
    loads,
    new_id,
    require_base,
    require_scene,
)
from cangqing_product.knowledge_storage import (
    KnowledgeStorageError,
    ObjectRef,
    get_knowledge_storage,
)

logger = logging.getLogger("cangqing_product.knowledge_ingestion")

EMBED_BATCH_SIZE = 32
UPSERT_BATCH_SIZE = 128


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _env_int(name: str, default: int, minimum: int = 1, maximum: int = 100000) -> int:
    raw = __import__("os").environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, min(int(raw), maximum))
    except ValueError:
        return default


def _db_for_tenant(tenant_id: str) -> Any:
    from cangqing_product.runtime.storage.db import Database

    return Database(tenant_id=tenant_id)


def _vector_collection(base: dict[str, Any]) -> str:
    return str(base.get("index_collection") or base["id"])


def _fts_collection(tenant_id: str, scene_id: str, base_id: str) -> str:
    return f"{tenant_id}:{scene_id}:{base_id}"


def _safe_part(value: Any) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]", "_", str(value or ""))[:80].strip("._-")
    return text or "x"


def _object_prefix(tenant_id: str, scene_id: str, base_id: str, document_id: str, version_id: str) -> str:
    return (
        f"t/{_safe_part(tenant_id)}/s/{_safe_part(scene_id)}/kb/{_safe_part(base_id)}"
        f"/d/{_safe_part(document_id)}/v/{_safe_part(version_id)}"
    )


def _chunk_id(version_id: str, chunk_no: int) -> str:
    return hashlib.sha256(f"{version_id}:{chunk_no}".encode("utf-8")).hexdigest()[:32]


def _update_run(db: Any, run_id: str, tenant_id: str, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = _now()
    sets = ", ".join(f"{key} = ?" for key in fields)
    db.execute(
        f"UPDATE knowledge_ingest_run SET {sets} WHERE id = ? AND tenant_id = ?",
        tuple(fields.values()) + (run_id, tenant_id),
    )


_RUN_KEYS = [
    "id", "tenant_id", "scene_id", "knowledge_base_id", "document_id",
    "document_version_id", "job_id", "status", "progress", "stage", "attempt",
    "idempotency_key", "pipeline_version", "parser_result", "chunk_count",
    "embedding_count", "vector_indexed_count", "fts_indexed_count",
    "retrieval_health", "error_code", "error_message", "started_at",
    "finished_at", "created_at", "updated_at", "total_pages", "processed_pages",
    "structured_ref", "embedding_profile",
]
_RUN_SELECT = (
    "SELECT id, tenant_id, scene_id, knowledge_base_id, document_id, document_version_id, "
    "job_id, status, progress, stage, attempt, idempotency_key, pipeline_version, "
    "parser_result, chunk_count, embedding_count, vector_indexed_count, fts_indexed_count, "
    "retrieval_health, error_code, error_message, started_at, finished_at, created_at, updated_at, "
    "total_pages, processed_pages, structured_ref, embedding_profile "
    "FROM knowledge_ingest_run"
)


def _get_run(db: Any, tenant_id: str, run_id: str) -> dict[str, Any] | None:
    rows = db.query(f"{_RUN_SELECT} WHERE id = ? AND tenant_id = ?", (run_id, tenant_id))
    if not rows:
        return None
    data = dict(zip(_RUN_KEYS, rows[0]))
    data["parser_result"] = loads(data.get("parser_result"), {})
    return data


def _load_doc(db: Any, tenant_id: str, document_id: str) -> dict[str, Any] | None:
    rows = db.query(
        "SELECT id, scene_id, knowledge_base_id, file_name, metadata, "
        "metadata_schema_version, current_version_id, status, deleted_at "
        "FROM knowledge_scene_document WHERE id = ? AND tenant_id = ?",
        (document_id, tenant_id),
    )
    if not rows:
        return None
    r = rows[0]
    return {
        "id": str(r[0]), "scene_id": str(r[1]), "knowledge_base_id": str(r[2]),
        "file_name": str(r[3]), "metadata": loads(r[4], {}),
        "metadata_schema_version": int(r[5] or 1),
        "current_version_id": str(r[6]) if r[6] else None,
        "status": str(r[7] or ""), "deleted_at": iso_value(r[8]),
    }


def _load_version(db: Any, tenant_id: str, version_id: str) -> dict[str, Any] | None:
    rows = db.query(
        "SELECT id, scene_id, knowledge_base_id, document_id, version_no, file_name, "
        "mime_type, file_size, content_sha256, storage_backend, blob_key, status, created_by, source_info "
        "FROM knowledge_document_version WHERE id = ? AND tenant_id = ?",
        (version_id, tenant_id),
    )
    if not rows:
        return None
    r = rows[0]
    return {
        "id": str(r[0]), "scene_id": str(r[1]), "knowledge_base_id": str(r[2]),
        "document_id": str(r[3]), "version_no": int(r[4] or 1), "file_name": str(r[5]),
        "mime_type": str(r[6] or ""), "file_size": int(r[7] or 0),
        "content_sha256": str(r[8] or ""), "storage_backend": str(r[9] or "local"),
        "blob_key": str(r[10] or ""), "status": str(r[11] or ""),
        "created_by": str(r[12] or ""), "source_info": loads(r[13], {}),
    }


def _cleanup_version_index(
    db: Any, tenant_id: str, scene_id: str, base: dict[str, Any], version_id: str,
    *, delete_chunks: bool = True,
) -> list[str]:
    rows = db.query(
        "SELECT id FROM knowledge_scene_chunk WHERE tenant_id = ? AND scene_id = ? "
        "AND knowledge_base_id = ? AND document_version_id = ?",
        (tenant_id, scene_id, base["id"], version_id),
    )
    chunk_ids = [str(r[0]) for r in rows]
    try:
        from cangqing_product.runtime.kernel.knowledge import keyword_index

        keyword_index.delete_document(db, _fts_collection(tenant_id, scene_id, base["id"]), version_id)
    except Exception:  # noqa: BLE001
        logger.warning("清理 O5 FTS 失败 version=%s", version_id, exc_info=True)
    if chunk_ids:
        try:
            from cangqing_product.runtime.storage.vector import get_vector_store

            store = get_vector_store(db=db, tenant_id=tenant_id)
            store.delete_ids(_vector_collection(base), chunk_ids)
        except Exception:  # noqa: BLE001
            logger.warning("清理 O5 向量失败 version=%s", version_id, exc_info=True)
    if delete_chunks:
        db.execute(
            "DELETE FROM knowledge_scene_chunk WHERE tenant_id = ? AND scene_id = ? "
            "AND knowledge_base_id = ? AND document_version_id = ?",
            (tenant_id, scene_id, base["id"], version_id),
        )
    return chunk_ids


def _mark_failed(
    db: Any, run: dict[str, Any], *, code: str, message: str, stage: str,
    base: dict[str, Any], cleanup: bool = True,
) -> None:
    tenant_id = run["tenant_id"]
    now = _now()
    try:
        if cleanup:
            # 保留结构化产物与分片，供重试跳过已完成阶段；仅清理半成品向量/FTS
            _cleanup_version_index(
                db, tenant_id, run["scene_id"], base, run["document_version_id"],
                delete_chunks=False,
            )
    except Exception:  # noqa: BLE001
        logger.warning("失败后清理版本索引异常 version=%s", run["document_version_id"], exc_info=True)
    db.execute(
        "UPDATE knowledge_ingest_run SET status = 'failed', stage = ?, "
        "error_code = ?, error_message = ?, retrieval_health = 'unavailable', "
        "finished_at = ?, updated_at = ? WHERE id = ? AND tenant_id = ?",
        (stage, code[:64], (message or "")[:800], now, now, run["id"], tenant_id),
    )
    db.execute(
        "UPDATE knowledge_document_version SET status = 'failed', error_code = ?, "
        "error_message = ? WHERE id = ? AND tenant_id = ?",
        (code[:64], (message or "")[:800], run["document_version_id"], tenant_id),
    )
    doc = _load_doc(db, tenant_id, run["document_id"])
    if doc is not None:
        current = doc.get("current_version_id")
        doc_status = "ready" if current and current != run["document_version_id"] else "failed"
        db.execute(
            "UPDATE knowledge_scene_document SET status = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ? AND deleted_at IS NULL",
            (doc_status, now, run["document_id"], tenant_id),
        )


def _upsert_outbox(
    db: Any, *, tenant_id: str, scene_id: str, base_id: str, document_id: str,
    version_id: str, operation: str, operation_key: str, status: str, payload: dict[str, Any],
    last_error: str = "",
) -> str:
    rows = db.query(
        "SELECT id FROM knowledge_index_outbox WHERE tenant_id = ? AND operation_key = ? LIMIT 1",
        (tenant_id, operation_key),
    )
    now = _now()
    if rows:
        outbox_id = str(rows[0][0])
        db.execute(
            "UPDATE knowledge_index_outbox SET status = ?, payload = ?, last_error = ?, "
            "updated_at = ? WHERE id = ? AND tenant_id = ?",
            (status, dumps(payload), (last_error or "")[:500], now, outbox_id, tenant_id),
        )
        return outbox_id
    outbox_id = new_id()
    db.execute(
        "INSERT INTO knowledge_index_outbox "
        "(id, tenant_id, scene_id, knowledge_base_id, document_id, document_version_id, "
        "operation, operation_key, status, payload, attempt, last_error, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,0,?,?,?)",
        (
            outbox_id, tenant_id, scene_id, base_id, document_id, version_id,
            operation, operation_key, status, dumps(payload), (last_error or "")[:500], now, now,
        ),
    )
    return outbox_id


def _enqueue_repair_if_needed(
    db: Any, *, tenant_id: str, scene_id: str, base_id: str, document_id: str,
    version_id: str, outbox_id: str,
) -> None:
    try:
        from cangqing_product import background_jobs as jobs

        jobs.enqueue_job(
            tenant_id, "knowledge_index_repair", outbox_id,
            {
                "tenant_id": tenant_id,
                "outbox_id": outbox_id,
                "scene_id": scene_id,
                "knowledge_base_id": base_id,
                "document_id": document_id,
                "document_version_id": version_id,
            },
            db=db,
        )
    except Exception:  # noqa: BLE001
        logger.warning("入队 FTS 修复任务失败 outbox=%s", outbox_id, exc_info=True)


def _update_version_source_info(db: Any, tenant_id: str, version_id: str, patch: dict[str, Any]) -> None:
    version = _load_version(db, tenant_id, version_id)
    if version is None:
        return
    info = dict(version.get("source_info") or {})
    info.update(patch)
    db.execute(
        "UPDATE knowledge_document_version SET source_info = ? WHERE id = ? AND tenant_id = ?",
        (dumps(info), version_id, tenant_id),
    )


def _load_structured_from_storage(
    storage_backend: str, structured_ref: str,
) -> dict[str, Any] | None:
    if not structured_ref:
        return None
    try:
        storage = get_knowledge_storage(storage_backend or None)
        raw = storage.get_object(ObjectRef(storage_backend=storage.backend, blob_key=structured_ref))
        return json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _save_structured_to_storage(
    storage: Any, tenant_id: str, scene_id: str, base_id: str,
    document_id: str, version_id: str, doc_dict: dict[str, Any],
) -> tuple[str, str]:
    """保存结构化产物到 KnowledgeStorage，返回 (backend, blob_key)。"""
    prefix = _object_prefix(tenant_id, scene_id, base_id, document_id, version_id)
    key = f"{prefix}/artifacts/structured-{PIPELINE_VERSION}.json"
    payload = json.dumps(doc_dict, ensure_ascii=False, default=str).encode("utf-8")
    ref = storage.put_object(io.BytesIO(payload), metadata={"kind": "structured"}, object_key=key)
    return ref.storage_backend, ref.blob_key


def _asset_saver_factory(
    storage: Any, tenant_id: str, scene_id: str, base_id: str, document_id: str, version_id: str,
):
    prefix = _object_prefix(tenant_id, scene_id, base_id, document_id, version_id)

    def save_asset(data: bytes, file_name: str, mime: str) -> dict[str, Any]:
        sha = hashlib.sha256(data).hexdigest()
        asset_id = sha[:16]
        safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", str(file_name or "image"))[-80:] or "image"
        if "." not in safe_name:
            safe_name += ".png"
        key = f"{prefix}/assets/{asset_id}-{safe_name}"
        ref = storage.put_object(
            io.BytesIO(data),
            metadata={"kind": "asset", "file_name": file_name, "mime_type": mime},
            object_key=key,
        )
        return {
            "asset_id": asset_id,
            "storage_backend": ref.storage_backend,
            "blob_key": ref.blob_key,
            "file_name": str(file_name or safe_name),
            "mime_type": str(mime or ""),
            "size": len(data),
            "sha256": sha,
        }

    return save_asset


def _public_asset_summary(assets: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for asset_id, record in (assets or {}).items():
        if not isinstance(record, dict):
            continue
        out.append({
            "asset_id": str(record.get("asset_id") or asset_id),
            "file_name": str(record.get("file_name") or ""),
            "mime_type": str(record.get("mime_type") or ""),
            "size": int(record.get("size") or 0),
            "sha256": str(record.get("sha256") or ""),
        })
    return out


class _ProgressReporter:
    """节流更新 ingest_run 的 stage/progress/pages/counts（避免每段落写库过频）。"""

    def __init__(self, db: Any, run_id: str, tenant_id: str) -> None:
        self.db = db
        self.run_id = run_id
        self.tenant_id = tenant_id
        self.last_flush = 0.0
        self.pending: dict[str, Any] = {}
        self.pending_stage = ""
        self.total_pages = 0
        self.processed_pages = 0

    def stage(self, status: str, stage: str, progress: int, *, force: bool = False, **extra: Any) -> None:
        payload: dict[str, Any] = {"status": status, "stage": stage, "progress": max(0, min(int(progress), 100))}
        payload.update(extra)
        self.pending = payload
        self.pending_stage = stage
        now = time.monotonic()
        if force or now - self.last_flush >= 0.5:
            self.flush()

    def progress_cb(self, stage: str, processed: int, total: int) -> None:
        # 页面检测/解析/OCR/结构化 回调
        if total > 0:
            self.total_pages = max(self.total_pages, int(total))
            self.processed_pages = max(self.processed_pages, min(int(processed), int(total)))
            if self.total_pages > 0:
                self.processed_pages = min(self.processed_pages, self.total_pages)
        progress = {
            "page_detect": 5,
            "parsing": 12,
            "ocr": 20 + (int(35 * (self.processed_pages / self.total_pages)) if self.total_pages else 15),
            "structuring": 42,
            "parsing_docx": 10 + (int(30 * (processed / total)) if total else 10),
        }.get(stage, 10)
        extra: dict[str, Any] = {}
        if stage in ("page_detect", "parsing", "ocr", "structuring") and self.total_pages:
            extra["total_pages"] = self.total_pages
            extra["processed_pages"] = self.processed_pages
        elif stage == "parsing_docx":
            extra["total_pages"] = 0
            extra["processed_pages"] = int(processed)
        self.stage("parsing", stage, int(progress), **extra)

    def flush(self, *, force: bool = False) -> None:
        if not self.pending:
            return
        now = time.monotonic()
        if not force and now - self.last_flush < 0.5:
            return
        fields = dict(self.pending)
        # parser_result 特殊处理在调用方；这里只更新列
        try:
            _update_run(self.db, self.run_id, self.tenant_id, **fields)
        except Exception:  # noqa: BLE001
            logger.debug("更新 ingest 进度失败", exc_info=True)
        self.last_flush = now


def _finalize_agent_pack_import(db: Any, tenant_id: str, scene_id: str, base_id: str) -> None:
    """所有场景包文档完成 O5 加工后，切换 Agent 从 legacy/hybrid 到 O5 scene 检索。"""
    from cangqing_product import knowledge_runtime

    bindings = db.query(
        "SELECT id, employee_id, retrieval_profile FROM knowledge_scene_agent_binding "
        "WHERE tenant_id = ? AND scene_id = ? AND status = 'active'",
        (tenant_id, scene_id),
    )
    for binding_id, employee_id, raw_profile in bindings:
        profile = loads(raw_profile, {})
        if (
            not isinstance(profile, dict)
            or not profile.get("pack_import_pending")
            or profile.get("pack_import_document_failed")
        ):
            continue
        allowed = profile.get("knowledge_base_ids")
        if isinstance(allowed, list) and allowed and base_id not in [str(value) for value in allowed]:
            continue
        document_ids = profile.get("pack_import_document_ids")
        if not isinstance(document_ids, list) or not document_ids:
            continue
        ids = list(dict.fromkeys(str(value) for value in document_ids if str(value)))
        if not ids:
            continue
        placeholders = ",".join("?" for _ in ids)
        rows = db.query(
            "SELECT id, status FROM knowledge_scene_document "
            f"WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ? AND id IN ({placeholders})",
            (tenant_id, scene_id, base_id, *ids),
        )
        if len(rows) != len(ids) or any(str(row[1]) != "ready" for row in rows):
            continue
        try:
            knowledge_runtime.set_employee_access_mode(db, tenant_id, str(employee_id), "scene")
            profile["pack_import_complete"] = True
            profile["pack_import_pending"] = False
            db.execute(
                "UPDATE knowledge_scene_agent_binding SET retrieval_profile = ? WHERE id = ? AND tenant_id = ?",
                (dumps(profile), str(binding_id), tenant_id),
            )
        except Exception:  # noqa: BLE001 - 切换失败保留 hybrid，旧知识仍可用
            logger.warning(
                "Agent O5 pack import finalize failed employee=%s scene=%s base=%s",
                employee_id, scene_id, base_id, exc_info=True,
            )


def process_ingest_run(db: Any, tenant_id: str, run_id: str) -> dict[str, Any]:
    """执行一个 O5 加工 run（幂等，支持断点恢复，可按 run_id 重入）。"""
    run = _get_run(db, tenant_id, run_id)
    if run is None:
        return {"status": "missing"}
    if run["status"] == "succeeded":
        return {"status": "succeeded", "skipped": True}
    scene_id = run["scene_id"]
    base_id = run["knowledge_base_id"]
    doc = _load_doc(db, tenant_id, run["document_id"])
    version = _load_version(db, tenant_id, run["document_version_id"])
    if doc is None or version is None:
        _update_run(db, run_id, tenant_id, status="failed", error_code="KNOWLEDGE_DOCUMENT_NOT_FOUND",
                    error_message="文档或版本不存在", finished_at=_now(), stage="failed")
        return {"status": "failed", "error_code": "KNOWLEDGE_DOCUMENT_NOT_FOUND"}
    if doc["status"] == "deleted" or doc["deleted_at"]:
        _update_run(db, run_id, tenant_id, status="cancelled", stage="cancelled",
                    finished_at=_now(), updated_at=_now())
        return {"status": "cancelled"}
    try:
        scene = require_scene(db, tenant_id, scene_id)
        base = require_base(db, tenant_id, scene_id, base_id)
    except O5Error as exc:
        _mark_failed(db, run, code=exc.code, message=exc.message, stage="scope", base={"id": base_id}, cleanup=False)
        return {"status": "failed", "error_code": exc.code}
    if scene["status"] == "archived" or base["status"] == "archived":
        _mark_failed(db, run, code="KNOWLEDGE_SCENE_INACTIVE", message="场景或知识库已归档",
                     stage="scope", base=base, cleanup=False)
        return {"status": "failed", "error_code": "KNOWLEDGE_SCENE_INACTIVE"}

    parser_state: dict[str, Any] = dict(run.get("parser_result") or {})
    stages_done: list[str] = [str(x) for x in (parser_state.get("stages_done") or [])]
    version_info: dict[str, Any] = dict(version.get("source_info") or {})
    now = _now()
    attempt = int(run.get("attempt") or 0) + 1
    # 清理本版本半成品向量/FTS（保留 DB 分片与结构化产物以支持断点恢复）
    _cleanup_version_index(db, tenant_id, scene_id, base, version["id"], delete_chunks=False)
    db.execute(
        "UPDATE knowledge_document_version SET status = 'processing', error_code = NULL, error_message = NULL "
        "WHERE id = ? AND tenant_id = ?",
        (version["id"], tenant_id),
    )
    db.execute(
        "UPDATE knowledge_scene_document SET status = 'processing', updated_at = ? "
        "WHERE id = ? AND tenant_id = ? AND deleted_at IS NULL",
        (now, doc["id"], tenant_id),
    )
    reporter = _ProgressReporter(db, run_id, tenant_id)

    def save_parser_state(extra: dict[str, Any] | None = None) -> None:
        nonlocal parser_state
        if extra:
            parser_state.update(extra)
        parser_state["stages_done"] = list(dict.fromkeys(stages_done))
        _update_run(db, run_id, tenant_id, parser_result=dumps(parser_state))

    reporter.stage("parsing", "page_detect", 3, force=True, error_code=None, error_message=None,
                   finished_at=None, attempt=attempt, started_at=run.get("started_at") or now)

    storage = get_knowledge_storage()
    structured_doc = None
    structured_ref = str(run.get("structured_ref") or version_info.get("structured_ref") or "")
    structured_backend = str(version_info.get("structured_backend") or "")
    reuse_structured = bool(structured_ref) and (
        "structured" in stages_done
        or str(version_info.get("structured_pipeline") or "") == PIPELINE_VERSION
    )
    if reuse_structured:
        loaded = _load_structured_from_storage(structured_backend, structured_ref)
        if loaded:
            from cangqing_product.runtime.kernel.knowledge.parsing.structured import StructuredDocument

            structured_doc = StructuredDocument.from_dict(loaded)
            if "structured" not in stages_done:
                stages_done.append("structured")
            parser_state.setdefault("parser", version_info.get("parser") or structured_doc.parser_name)
            parser_state.setdefault("parser_version", version_info.get("parser_version") or structured_doc.parser_version)
            parser_state.setdefault("page_count", int(version_info.get("page_count") or structured_doc.page_count or 0))
            if version_info.get("warnings"):
                parser_state["warnings"] = list(dict.fromkeys([
                    *(parser_state.get("warnings") or []), *list(version_info.get("warnings") or []),
                ]))
            _update_run(
                db, run_id, tenant_id,
                structured_ref=structured_ref,
                total_pages=int(version_info.get("page_count") or structured_doc.page_count or 0),
            )
            reporter.stage("parsing", "structuring", 45, force=True)

    asset_saver = _asset_saver_factory(storage, tenant_id, scene_id, base_id, doc["id"], version["id"])
    if structured_doc is None:
        # ---------------- 解析（原生 PDF / OCR / MinerU / DOCX 图片 / Excel / 文本）
        try:
            raw = storage.get_object(
                ObjectRef(storage_backend=version["storage_backend"], blob_key=version["blob_key"])
            ) if version["blob_key"] else b""
            if not raw:
                raise KnowledgeStorageError("缺少原始文件对象")
        except Exception as exc:  # noqa: BLE001
            reporter.flush(force=True)
            _mark_failed(db, run, code="KNOWLEDGE_FILE_STORAGE_FAILED",
                         message=str(exc), stage="page_detect", base=base)
            raise RuntimeError(f"知识文件读取失败: {exc}") from exc
        try:
            from cangqing_product.runtime.kernel.knowledge.parsing.engine import (
                StructuredParseError,
                parse_structured,
            )
            from cangqing_product.runtime.kernel.knowledge.parsing.resource_guard import (
                ParseResourceBusy,
                parse_slot,
            )

            try:
                with parse_slot(db=db) as slot:
                    parser_state["resource_guard"] = dict(slot.metrics or {})
                    structured_doc = parse_structured(
                        version["file_name"], raw,
                        asset_saver=asset_saver,
                        progress_cb=reporter.progress_cb,
                    )
                    parser_state["resource_guard"] = dict(slot.metrics or {})
            except ParseResourceBusy as exc:
                reporter.flush(force=True)
                _mark_failed(db, run, code="KNOWLEDGE_RESOURCE_BUSY", message=exc.message,
                             stage="page_detect", base=base)
                return {"status": "failed", "error_code": "KNOWLEDGE_RESOURCE_BUSY"}
        except Exception as exc:  # noqa: BLE001
            code = str(getattr(exc, "code", "") or "KNOWLEDGE_PARSE_FAILED")
            message = str(getattr(exc, "message", "") or str(exc))
            reporter.flush(force=True)
            if code in ("KNOWLEDGE_EMPTY_TEXT", "KNOWLEDGE_PARSE_FAILED", "KNOWLEDGE_MINERU_UNAVAILABLE"):
                _mark_failed(db, run, code=code, message=message, stage="parsing", base=base)
                return {"status": "failed", "error_code": code}
            _mark_failed(db, run, code=code, message=message, stage="parsing", base=base)
            raise RuntimeError(f"知识解析失败: {message}") from exc
        reporter.stage("parsing", "structuring", 45, force=True)
        # 保存结构化产物（资源引用保存在产物 JSON；DB 只存引用与摘要）
        try:
            structured_backend, structured_ref = _save_structured_to_storage(
                storage, tenant_id, scene_id, base_id, doc["id"], version["id"], structured_doc.to_dict(),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("结构化产物保存失败，继续使用内存结果: %s", exc)
            structured_backend, structured_ref = "", ""
        stages_done.append("structured")
        parser_state["structured"] = {
            "ref": structured_ref,
            "backend": structured_backend,
            "parser_name": structured_doc.parser_name,
            "parser_version": structured_doc.parser_version,
            "page_count": structured_doc.page_count,
            "warnings": structured_doc.warnings,
            "assets": _public_asset_summary(structured_doc.assets),
        }
        parser_state["parser"] = structured_doc.parser_name
        parser_state["parser_version"] = structured_doc.parser_version
        parser_state["warnings"] = list(dict.fromkeys([*(parser_state.get("warnings") or []), *structured_doc.warnings]))
        parser_state["page_count"] = int(structured_doc.page_count or 0)
        save_parser_state()
        _update_version_source_info(db, tenant_id, version["id"], {
            "structured_ref": structured_ref,
            "structured_backend": structured_backend,
            "structured_pipeline": PIPELINE_VERSION,
            "parser": structured_doc.parser_name,
            "parser_version": structured_doc.parser_version,
            "page_count": structured_doc.page_count,
            "warnings": structured_doc.warnings,
            "assets": _public_asset_summary(structured_doc.assets),
            "image_count": int((structured_doc.metadata or {}).get("image_count") or 0),
        })
        _update_run(
            db, run_id, tenant_id,
            total_pages=int(structured_doc.page_count or reporter.total_pages or 0),
            processed_pages=int(structured_doc.page_count or reporter.total_pages or 0),
            structured_ref=structured_ref,
        )

    # ---------------- Embedding profile / 模型准备（决定切片长度与是否可继续）
    try:
        from cangqing_product.runtime.kernel.llm.embeddings import (
            EmbeddingError,
            embedding_profile,
            get_embedding_model,
        )

        profile = embedding_profile(db)
    except Exception as exc:  # noqa: BLE001
        reporter.flush(force=True)
        _mark_failed(db, run, code="KNOWLEDGE_EMBEDDING_FAILED", message=str(exc), stage="embedding", base=base)
        raise RuntimeError(f"读取 embedding 配置失败: {exc}") from exc
    kb_profile = str(base.get("index_embedding_profile") or "")
    if kb_profile and kb_profile != profile["profile_id"]:
        reporter.flush(force=True)
        message = (
            f"知识库当前索引使用的 Embedding 模型为 {kb_profile}，与当前配置 {profile['profile_id']} 不一致；"
            "请先在知识库中重建索引以完成模型/维度迁移"
        )
        _mark_failed(db, run, code="KNOWLEDGE_EMBEDDING_MISMATCH", message=message, stage="embedding", base=base)
        return {"status": "failed", "error_code": "KNOWLEDGE_EMBEDDING_MISMATCH"}

    # ---------------- Chunking（复用已完成分片）
    chunks: list[Any] = []
    existing_chunks: list[tuple[Any, ...]] = []
    reuse_chunks = str(version_info.get("chunks_pipeline") or "") == PIPELINE_VERSION
    if reuse_chunks:
        existing_chunks = db.query(
            "SELECT id, chunk_no, kind, heading_path, locator, text, embedding_text, "
            "char_start, char_end, content_sha256, metadata FROM knowledge_scene_chunk "
            "WHERE tenant_id = ? AND document_version_id = ? ORDER BY chunk_no ASC",
            (tenant_id, version["id"]),
        )
        if not existing_chunks or len(existing_chunks) != int(run.get("chunk_count") or 0):
            reuse_chunks = False
            existing_chunks = []
    if not reuse_chunks:
        from cangqing_product.runtime.kernel.knowledge.chunker import (
            ChunkLimitError,
            chunk_structured_blocks,
            embed_text_for_chunk,
        )

        reporter.stage("chunking", "chunking", 48, force=True)
        try:
            chunks, truncated = chunk_structured_blocks(
                structured_doc, max_tokens=int(profile.get("max_tokens") or 256),
            )
        except ChunkLimitError as exc:
            reporter.flush(force=True)
            _mark_failed(db, run, code="KNOWLEDGE_CHUNK_LIMIT_EXCEEDED", message=str(exc),
                         stage="chunking", base=base)
            return {"status": "failed", "error_code": "KNOWLEDGE_CHUNK_LIMIT_EXCEEDED"}
        except Exception as exc:  # noqa: BLE001
            reporter.flush(force=True)
            _mark_failed(db, run, code="KNOWLEDGE_CHUNK_FAILED", message=str(exc), stage="chunking", base=base)
            return {"status": "failed", "error_code": "KNOWLEDGE_CHUNK_FAILED"}
        if not chunks:
            reporter.flush(force=True)
            _mark_failed(db, run, code="KNOWLEDGE_EMPTY_TEXT", message="未生成有效切片", stage="chunking", base=base)
            return {"status": "failed", "error_code": "KNOWLEDGE_EMPTY_TEXT"}
        if truncated:
            parser_state.setdefault("warnings", []).append("chunk_truncated")
        chunk_rows: list[tuple[Any, ...]] = []
        doc_meta = doc.get("metadata") or {}
        if not isinstance(doc_meta, dict):
            doc_meta = {}
        for chunk in chunks:
            cid = _chunk_id(version["id"], int(chunk.ordinal))
            meta = dict(doc_meta)
            meta.update(chunk.metadata or {})
            embed_text = chunk.embedding_text or embed_text_for_chunk(version["file_name"], chunk)
            chunk_rows.append((
                cid, tenant_id, scene_id, base_id, doc["id"], version["id"],
                int(chunk.ordinal), str(chunk.kind or "text"), str(chunk.heading_path or ""),
                str(chunk.locator or ""), str(chunk.text or ""), embed_text,
                int(chunk.char_start or 0), int(chunk.char_end or 0),
                hashlib.sha256(str(chunk.text or "").encode("utf-8")).hexdigest(),
                dumps(meta), _now(),
            ))
        with db.transaction():
            db.execute(
                "DELETE FROM knowledge_scene_chunk WHERE tenant_id = ? AND document_version_id = ?",
                (tenant_id, version["id"]),
            )
            db.executemany(
                "INSERT INTO knowledge_scene_chunk "
                "(id, tenant_id, scene_id, knowledge_base_id, document_id, document_version_id, "
                "chunk_no, kind, heading_path, locator, text, embedding_text, char_start, char_end, "
                "content_sha256, metadata, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                chunk_rows,
            )
        existing_chunks = db.query(
            "SELECT id, chunk_no, kind, heading_path, locator, text, embedding_text, "
            "char_start, char_end, content_sha256, metadata FROM knowledge_scene_chunk "
            "WHERE tenant_id = ? AND document_version_id = ? ORDER BY chunk_no ASC",
            (tenant_id, version["id"]),
        )
        stages_done.append("chunked")
        parser_state["chunk_count"] = len(chunk_rows)
        save_parser_state()
        _update_run(db, run_id, tenant_id, chunk_count=len(chunk_rows), progress=50)
        _update_version_source_info(db, tenant_id, version["id"], {
            "chunks_pipeline": PIPELINE_VERSION,
            "chunk_count": len(chunk_rows),
        })
    else:
        reporter.stage("chunking", "chunking", 50, force=True)

    total_chunks = len(existing_chunks)
    if total_chunks <= 0:
        reporter.flush(force=True)
        _mark_failed(db, run, code="KNOWLEDGE_EMPTY_TEXT", message="切片为空", stage="chunking", base=base)
        return {"status": "failed", "error_code": "KNOWLEDGE_EMPTY_TEXT"}

    # ---------------- Embedding + 向量索引（分批，实时进度）
    reporter.stage("embedding", "embedding", 55, force=True,
                   embedding_profile=profile["profile_id"])
    _update_run(db, run_id, tenant_id, embedding_profile=profile["profile_id"])
    collection = _vector_collection(base)
    try:
        model = get_embedding_model(db)
        from cangqing_product.runtime.storage.vector import get_vector_store

        store = get_vector_store(db=db, tenant_id=tenant_id)
        if not store.healthy():
            raise RuntimeError("向量库不可用")
        all_chunk_ids = [str(r[0]) for r in existing_chunks]
        try:
            store.delete_ids(collection, all_chunk_ids)
        except Exception:  # noqa: BLE001
            pass
    except Exception as exc:  # noqa: BLE001
        reporter.flush(force=True)
        _mark_failed(db, run, code="KNOWLEDGE_INDEX_UNAVAILABLE", message=str(exc), stage="embedding", base=base)
        raise RuntimeError(f"O5 向量索引准备失败: {exc}") from exc

    batch_size = _env_int("CQ_KB_EMBED_BATCH_SIZE", EMBED_BATCH_SIZE, 1, 512)
    embedding_count = 0
    vector_count = 0
    dimension = int(profile.get("dimension") or 0)
    profile_id = str(profile["profile_id"])
    try:
        for start in range(0, total_chunks, batch_size):
            batch_rows = existing_chunks[start:start + batch_size]
            texts = [str(r[6] or r[5] or "") for r in batch_rows]
            vectors = model.embed_documents(texts) if hasattr(model, "embed_documents") else model.embed(texts)
            if len(vectors) != len(batch_rows):
                raise RuntimeError(f"embedding 数量不一致（{len(vectors)} != {len(batch_rows)}）")
            if vectors and vectors[0] is not None:
                actual_dim = len(vectors[0])
                if not dimension:
                    dimension = actual_dim
                elif actual_dim != dimension:
                    raise RuntimeError(f"embedding 维度不一致（{actual_dim} != {dimension}）")
            ids = [str(r[0]) for r in batch_rows]
            payloads = []
            for i, row in enumerate(batch_rows):
                ids_i = ids[i]
                payloads.append({
                    "file": version["file_name"],
                    "doc_id": doc["id"],
                    "chunk": int(row[1] or 0),
                    "kind": str(row[2] or "text"),
                    "heading_path": str(row[3] or ""),
                    "locator": str(row[4] or ""),
                    "tenant_id": tenant_id,
                    "scene_id": scene_id,
                    "knowledge_base_id": base_id,
                    "document_id": doc["id"],
                    "document_version_id": version["id"],
                    "chunk_id": ids_i,
                    "chunk_no": int(row[1] or 0),
                    "content_sha256": str(row[9] or ""),
                    "embedding_profile_id": profile_id,
                })
            written = int(store.upsert(collection, ids, vectors, payloads) or 0)
            embedding_count += len(vectors)
            vector_count += written
            done = min(total_chunks, start + len(batch_rows))
            pct_embed = 55 + int(20 * done / max(1, total_chunks))
            pct_vec = 75 + int(10 * done / max(1, total_chunks))
            reporter.stage(
                "embedding", "embedding" if done < total_chunks else "vector_indexing",
                pct_embed, force=True,
                embedding_count=embedding_count, vector_indexed_count=vector_count,
            )
            if done >= total_chunks:
                reporter.stage("embedding", "vector_indexing", pct_vec, force=True,
                               embedding_count=embedding_count, vector_indexed_count=vector_count)
        if embedding_count != total_chunks:
            raise RuntimeError(f"embedding 数量不一致（{embedding_count} != {total_chunks}）")
        if vector_count != total_chunks:
            raise RuntimeError(f"向量写入数量不一致（{vector_count} != {total_chunks}）")
    except Exception as exc:  # noqa: BLE001
        message = str(exc)
        code = "KNOWLEDGE_EMBEDDING_MISMATCH" if "维度" in message or "模型" in message else "KNOWLEDGE_INDEX_UNAVAILABLE"
        if "EmbeddingError" in type(exc).__name__:
            code = "KNOWLEDGE_EMBEDDING_FAILED"
        reporter.flush(force=True)
        _mark_failed(db, run, code=code, message=message, stage="embedding", base=base)
        raise RuntimeError(f"O5 embedding/向量失败: {message}") from exc
    _update_run(db, run_id, tenant_id, embedding_count=embedding_count,
                vector_indexed_count=vector_count, embedding_profile=profile_id)

    # ---------------- FTS 关键词索引（失败可降级 vector_only）
    reporter.stage("indexing", "fts_indexing", 88, force=True)
    fts_ok = False
    fts_error = ""
    fts_count = 0
    try:
        from cangqing_product.runtime.kernel.knowledge import keyword_index

        entries = [
            {
                "entry_id": str(row[0]),
                "doc_id": version["id"],
                "chunk_index": int(row[1] or 0),
                "filename": version["file_name"],
                "kind": str(row[2] or "text"),
                "heading_path": str(row[3] or ""),
                "locator": str(row[4] or ""),
                "content": str(row[5] or ""),
            }
            for row in existing_chunks
        ]
        fts_ok = bool(keyword_index.index_document(
            db, _fts_collection(tenant_id, scene_id, base_id), version["id"], entries,
        ))
        fts_count = len(entries) if fts_ok else 0
        if not fts_ok:
            fts_error = "fts_index_write_failed"
    except Exception as exc:  # noqa: BLE001
        fts_ok = False
        fts_error = str(exc)
    try:
        configs = effective_configs(
            db, tenant_id,
            require_scene(db, tenant_id, scene_id),
            require_base(db, tenant_id, scene_id, base_id),
        )
        mode = str(configs["retrieval_config"].get("mode") or "hybrid")
        config_versions = {
            "metadata_schema_version": doc["metadata_schema_version"],
            "scene_retrieval_config_version": int(require_scene(db, tenant_id, scene_id)["retrieval_config_version"]),
            "knowledge_base_retrieval_config_version": int(require_base(db, tenant_id, scene_id, base_id)["retrieval_config_version"]),
            "embedding_profile_id": profile_id,
            "embedding_model": profile["model"],
            "embedding_dimension": dimension,
            "retrieval_mode": "hybrid" if fts_ok else "vector_only",
        }
    except Exception:  # noqa: BLE001
        mode = "hybrid"
        config_versions = {"embedding_profile_id": profile_id}
    if not fts_ok and mode == "keyword":
        reporter.flush(force=True)
        _mark_failed(db, run, code="KNOWLEDGE_INDEX_UNAVAILABLE",
                     message=f"FTS 关键词索引失败: {fts_error}", stage="fts_indexing", base=base)
        raise RuntimeError(f"FTS 关键词索引失败: {fts_error}")
    # 索引任务成功不等于知识库已经可检索：只有审核发布的资产计入运行时就绪内容。
    # 统一复用运行时健康计算，避免把 FTS 单路成功误报成整个知识库 healthy。
    from cangqing_product.knowledge_runtime import compute_base_health

    base_health = compute_base_health(db, tenant_id, scene_id, base_id)
    retrieval_health = str(base_health.get("retrieval_health") or "unavailable")
    retrieval_mode = str(base_health.get("retrieval_mode") or "unavailable")
    config_versions["retrieval_mode"] = retrieval_mode

    # ---------------- 发布校验与原子切换
    reporter.stage("indexing", "publishing", 96, force=True)
    parser_state.update({
        "stages_done": list(dict.fromkeys([*stages_done, "embedded", "indexed"])),
        "chunk_count": total_chunks,
        "embedding_count": embedding_count,
        "vector_indexed_count": vector_count,
        "fts_indexed_count": fts_count,
        "embedding_profile": profile,
        "config_versions": config_versions,
        "retrieval_health": retrieval_health,
        "retrieval_mode": retrieval_mode,
        "pipeline_version": PIPELINE_VERSION,
        "finished_by_stage": True,
    })
    if retrieval_health == "degraded":
        parser_state.setdefault("warnings", []).append("KNOWLEDGE_RETRIEVAL_DEGRADED")
    if not fts_ok:
        parser_state["fts_error"] = fts_error[:300]
    now = _now()
    outbox_id = ""
    try:
        with db.transaction():
            cur = db.execute(
                "UPDATE knowledge_ingest_run SET status = 'succeeded', stage = 'completed', "
                "progress = 100, chunk_count = ?, embedding_count = ?, vector_indexed_count = ?, "
                "fts_indexed_count = ?, retrieval_health = ?, parser_result = ?, "
                "embedding_profile = ?, error_code = NULL, error_message = NULL, "
                "finished_at = ?, updated_at = ? "
                "WHERE id = ? AND tenant_id = ? AND status IN "
                "('parsing','chunking','embedding','indexing','failed')",
                (
                    total_chunks, embedding_count, vector_count, fts_count,
                    retrieval_health, dumps(parser_state), profile_id, now, now, run_id, tenant_id,
                ),
            )
            if getattr(cur, "rowcount", 0) != 1:
                raise RuntimeError("ingest_run 状态已被其他 worker 更新，放弃本次发布")
            latest_doc = _load_doc(db, tenant_id, doc["id"])
            old_version_id = latest_doc.get("current_version_id") if latest_doc else None
            if old_version_id and old_version_id != version["id"]:
                db.execute(
                    "UPDATE knowledge_document_version SET status = 'superseded' "
                    "WHERE id = ? AND tenant_id = ? AND document_id = ?",
                    (old_version_id, tenant_id, doc["id"]),
                )
            sha_text = hashlib.sha256(
                (structured_doc.full_text() if structured_doc is not None else "").encode("utf-8")
            ).hexdigest() if structured_doc is not None else ""
            db.execute(
                "UPDATE knowledge_document_version SET status = 'ready', error_code = NULL, "
                "error_message = NULL, extracted_text_sha256 = ?, parser_name = ?, parser_version = ? "
                "WHERE id = ? AND tenant_id = ?",
                (sha_text, str(parser_state.get("parser") or ""),
                 str(parser_state.get("parser_version") or ""), version["id"], tenant_id),
            )
            db.execute(
                "UPDATE knowledge_scene_document SET current_version_id = ?, status = 'ready', "
                "updated_at = ?, updated_by = ? WHERE id = ? AND tenant_id = ? AND deleted_at IS NULL",
                (version["id"], now, version["created_by"] or "system", doc["id"], tenant_id),
            )
            if not kb_profile:
                db.execute(
                    "UPDATE knowledge_base SET index_embedding_profile = ?, updated_at = ? "
                    "WHERE id = ? AND tenant_id = ? AND scene_id = ? AND index_embedding_profile = ''",
                    (profile_id, now, base_id, tenant_id, scene_id),
                )
            outbox_id = _upsert_outbox(
                db, tenant_id=tenant_id, scene_id=scene_id, base_id=base_id,
                document_id=doc["id"], version_id=version["id"], operation="upsert",
                operation_key=f"upsert:{version['id']}:{PIPELINE_VERSION}",
                status="succeeded" if fts_ok else "pending",
                payload={
                    "document_id": doc["id"], "document_version_id": version["id"],
                    "chunk_count": total_chunks, "fts_ok": fts_ok,
                    "pipeline_version": PIPELINE_VERSION,
                    "target": "all" if fts_ok else "fts",
                },
                last_error="" if fts_ok else fts_error[:300],
            )
        if not fts_ok:
            _enqueue_repair_if_needed(
                db, tenant_id=tenant_id, scene_id=scene_id, base_id=base_id,
                document_id=doc["id"], version_id=version["id"], outbox_id=outbox_id,
            )
    except Exception as exc:  # noqa: BLE001
        logger.exception("O5 发布失败 run=%s", run_id)
        _mark_failed(db, run, code="KNOWLEDGE_INDEX_UNAVAILABLE", message=str(exc),
                     stage="publishing", base=base)
        raise
    # WP13：版本发布后物化章节树与教材目录自动归类（失败不阻断入库结果）
    try:
        from cangqing_product import knowledge_standards as standards_mod

        standards_mod.rebuild_document_chapters(
            db, tenant_id, scene_id, doc["id"], version["id"],
            structured_doc=structured_doc, actor="system",
        )
    except Exception:  # noqa: BLE001
        logger.warning("章节树物化失败 doc=%s version=%s", doc["id"], version["id"], exc_info=True)
    if str(scene.get("scene_type") or "education") == "education":
        try:
            from cangqing_product import knowledge_standards as standards_mod

            standards_mod.classify_document(
                db, tenant_id, scene_id, doc["id"], actor="system", mode="auto",
            )
        except Exception:  # noqa: BLE001
            logger.warning("文档教材目录自动归类失败 doc=%s", doc["id"], exc_info=True)
    # 加工完成后同步统一资产状态；文档仍是 ready（待审核），不因加工成功直接发布。
    try:
        from cangqing_product import knowledge_assets as assets_mod

        document_asset = assets_mod.sync_document_asset(
            db, tenant_id, scene_id, doc["id"], actor="system:knowledge_ingestion",
        )
    except Exception:  # noqa: BLE001
        document_asset = None
        logger.warning("文档统一资产状态同步失败 doc=%s", doc["id"], exc_info=True)

    # WP14：抽取教材文档内嵌图片登记为图片素材（复用统一 background_job 异步执行）
    try:
        from cangqing_product import knowledge_images as images_mod

        images_mod.enqueue_image_extract(db, tenant_id, scene_id, doc["id"], version["id"])
    except Exception:  # noqa: BLE001
        logger.warning("文档图片抽取任务入队失败 doc=%s", doc["id"], exc_info=True)

    # 图谱自动抽取可选开启；复用模型管理默认模型，任务失败不阻断文档入库。
    graph_extract_job_id = ""
    try:
        from cangqing_product import knowledge_graph as graph_mod

        graph_config = graph_mod.get_graph_config(db)
        if graph_config.get("enabled") and document_asset and document_asset.get("status") != "archived":
            graph_job = graph_mod.enqueue_graph_extract(
                db, tenant_id, scene_id, "system:knowledge_ingestion",
                {
                    "idempotency_key": f"ingest:{doc['id']}:{version['id']}",
                    "knowledge_base_id": document_asset["knowledge_base_id"],
                    "source_asset_ids": [document_asset["id"]],
                },
            )
            graph_extract_job_id = str(graph_job.get("job_id") or "")
            parser_state["graph_extract_job_id"] = graph_extract_job_id
            db.execute(
                "UPDATE knowledge_ingest_run SET parser_result = ?, updated_at = ? "
                "WHERE id = ? AND tenant_id = ?",
                (dumps(parser_state), _now(), run_id, tenant_id),
            )
    except Exception as exc:  # noqa: BLE001 - 图谱任务不应回滚已经成功的文档加工
        parser_state["graph_extract_error"] = str(exc)[:400]
        try:
            db.execute(
                "UPDATE knowledge_ingest_run SET parser_result = ?, updated_at = ? "
                "WHERE id = ? AND tenant_id = ?",
                (dumps(parser_state), _now(), run_id, tenant_id),
            )
        except Exception:  # noqa: BLE001
            logger.debug("记录图谱抽取入队错误失败 run=%s", run_id, exc_info=True)
        logger.warning("知识图谱自动抽取任务入队失败 doc=%s", doc["id"], exc_info=True)
    reporter.stage("indexing", "completed", 100, force=True,
                   retrieval_health=retrieval_health, embedding_count=embedding_count,
                   vector_indexed_count=vector_count, fts_indexed_count=fts_count)
    try:
        _finalize_agent_pack_import(db, tenant_id, scene_id, base_id)
    except Exception:  # noqa: BLE001 - 迁移状态切换失败不影响已完成的文档加工
        logger.warning("Agent O5 pack import finalize failed run=%s", run_id, exc_info=True)
    return {
        "status": "succeeded",
        "retrieval_health": retrieval_health,
        "chunk_count": total_chunks,
        "embedding_count": embedding_count,
        "vector_indexed_count": vector_count,
        "fts_indexed_count": fts_count,
    }


# ---------------------------------------------------------------- outbox 清理/修复
def _get_outbox(db: Any, tenant_id: str, outbox_id: str) -> dict[str, Any] | None:
    rows = db.query(
        "SELECT id, tenant_id, scene_id, knowledge_base_id, document_id, document_version_id, "
        "operation, operation_key, status, payload, attempt, last_error, created_at, updated_at "
        "FROM knowledge_index_outbox WHERE id = ? AND tenant_id = ?",
        (outbox_id, tenant_id),
    )
    if not rows:
        return None
    r = rows[0]
    return {
        "id": str(r[0]), "tenant_id": str(r[1]), "scene_id": str(r[2]),
        "knowledge_base_id": str(r[3]), "document_id": str(r[4]),
        "document_version_id": str(r[5]), "operation": str(r[6]),
        "operation_key": str(r[7]), "status": str(r[8]),
        "payload": loads(r[9], {}), "attempt": int(r[10] or 0),
        "last_error": str(r[11] or ""), "created_at": iso_value(r[12]),
        "updated_at": iso_value(r[13]),
    }


def _outbox_update(
    db: Any, tenant_id: str, outbox_id: str, *, status: str, attempt: int,
    last_error: str = "", next_retry_at: str | None = None,
) -> None:
    db.execute(
        "UPDATE knowledge_index_outbox SET status = ?, attempt = ?, last_error = ?, "
        "next_retry_at = ?, updated_at = ? WHERE id = ? AND tenant_id = ?",
        (status, attempt, (last_error or "")[:500], next_retry_at, _now(), outbox_id, tenant_id),
    )


def process_outbox(db: Any, tenant_id: str, outbox_id: str) -> dict[str, Any]:
    outbox = _get_outbox(db, tenant_id, outbox_id)
    if outbox is None:
        return {"status": "missing"}
    if outbox["status"] == "succeeded":
        return {"status": "succeeded", "skipped": True}
    attempt = int(outbox["attempt"] or 0) + 1
    _outbox_update(db, tenant_id, outbox_id, status="processing", attempt=attempt)
    scene_id = outbox["scene_id"]
    base_id = outbox["knowledge_base_id"]
    payload = outbox["payload"]
    operation = outbox["operation"]
    try:
        base_rows = db.query(
            "SELECT id, index_collection, index_embedding_profile, previous_index_collection, "
            "previous_embedding_profile FROM knowledge_base WHERE id = ? AND tenant_id = ?",
            (base_id, tenant_id),
        )
        base = {
            "id": str(base_rows[0][0]) if base_rows else base_id,
            "index_collection": str(base_rows[0][1] or "") if base_rows else "",
        }
        collection = _vector_collection(base)
        fts_collection = _fts_collection(tenant_id, scene_id, base_id)
        if payload.get("orphan") and payload.get("blob_key"):
            storage = get_knowledge_storage(payload.get("storage_backend") or "local")
            storage.delete_object(ObjectRef(
                storage_backend=payload.get("storage_backend") or storage.backend,
                blob_key=str(payload["blob_key"]),
            ))
        elif operation == "delete":
            document_id = outbox["document_id"] or str(payload.get("document_id") or "")
            version_rows = db.query(
                "SELECT id, storage_backend, blob_key, source_info FROM knowledge_document_version "
                "WHERE tenant_id = ? AND document_id = ?",
                (tenant_id, document_id),
            )
            chunk_rows = db.query(
                "SELECT id, document_version_id FROM knowledge_scene_chunk "
                "WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ? "
                "AND document_id = ?",
                (tenant_id, scene_id, base_id, document_id),
            )
            chunk_ids = [str(r[0]) for r in chunk_rows]
            if chunk_ids:
                try:
                    from cangqing_product.runtime.storage.vector import get_vector_store

                    store = get_vector_store(db=db, tenant_id=tenant_id)
                    store.delete_ids(collection, chunk_ids)
                except Exception as exc:  # noqa: BLE001
                    raise RuntimeError(f"向量清理失败: {exc}") from exc
            try:
                from cangqing_product.runtime.kernel.knowledge import keyword_index

                for vr in version_rows:
                    keyword_index.delete_document(db, fts_collection, str(vr[0]))
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"FTS 清理失败: {exc}") from exc
            # 清理图片资产与结构化产物（尽力而为，避免删除失败阻断文档清理）
            for vr in version_rows:
                info = loads(vr[3], {})
                structured_ref = str(info.get("structured_ref") or "")
                structured_backend = str(info.get("structured_backend") or "")
                if structured_ref:
                    try:
                        raw = get_knowledge_storage(structured_backend or None).get_object(
                            ObjectRef(storage_backend=structured_backend or "local", blob_key=structured_ref)
                        )
                        doc_dict = json.loads(raw.decode("utf-8"))
                        for record in (doc_dict.get("assets") or {}).values():
                            if not isinstance(record, dict):
                                continue
                            backend = str(record.get("storage_backend") or "local")
                            blob_key = str(record.get("blob_key") or "")
                            if blob_key:
                                try:
                                    get_knowledge_storage(backend).delete_object(
                                        ObjectRef(storage_backend=backend, blob_key=blob_key)
                                    )
                                except Exception:  # noqa: BLE001
                                    logger.warning("清理图片资产失败 asset=%s", record.get("asset_id"))
                        get_knowledge_storage(structured_backend or None).delete_object(
                            ObjectRef(storage_backend=structured_backend or "local", blob_key=structured_ref)
                        )
                    except Exception:  # noqa: BLE001
                        logger.warning("清理结构化产物失败 version=%s", vr[0], exc_info=True)
            for vr in version_rows:
                backend = str(vr[1] or "local")
                blob_key = str(vr[2] or "")
                if blob_key:
                    try:
                        storage = get_knowledge_storage(backend)
                        storage.delete_object(ObjectRef(storage_backend=backend, blob_key=blob_key))
                    except Exception as exc:  # noqa: BLE001
                        raise RuntimeError(f"文件对象清理失败: {exc}") from exc
            db.execute(
                "DELETE FROM knowledge_scene_chunk WHERE tenant_id = ? AND scene_id = ? "
                "AND knowledge_base_id = ? AND document_id = ?",
                (tenant_id, scene_id, base_id, document_id),
            )
        elif operation == "upsert":
            # 修复 FTS（版本级重建）
            version_id = outbox["document_version_id"] or str(payload.get("document_version_id") or "")
            if version_id:
                rows = db.query(
                    "SELECT c.id, c.chunk_no, c.kind, c.heading_path, c.locator, c.text, d.file_name "
                    "FROM knowledge_scene_chunk c JOIN knowledge_scene_document d "
                    "ON d.id = c.document_id AND d.tenant_id = c.tenant_id "
                    "WHERE c.tenant_id = ? AND c.scene_id = ? AND c.knowledge_base_id = ? "
                    "AND c.document_version_id = ? AND d.deleted_at IS NULL "
                    "ORDER BY c.chunk_no ASC",
                    (tenant_id, scene_id, base_id, version_id),
                )
                if rows:
                    from cangqing_product.runtime.kernel.knowledge import keyword_index

                    entries = [
                        {
                            "entry_id": str(r[0]),
                            "doc_id": version_id,
                            "chunk_index": int(r[1] or 0),
                            "filename": str(r[6] or ""),
                            "kind": str(r[2] or "text"),
                            "heading_path": str(r[3] or ""),
                            "locator": str(r[4] or ""),
                            "content": str(r[5] or ""),
                        }
                        for r in rows
                    ]
                    ok = bool(keyword_index.index_document(db, fts_collection, version_id, entries))
                    if not ok:
                        raise RuntimeError("FTS 修复写入失败")
                    db.execute(
                        "UPDATE knowledge_ingest_run SET fts_indexed_count = ?, retrieval_health = 'healthy', "
                        "updated_at = ? WHERE tenant_id = ? AND document_version_id = ? "
                        "AND status = 'succeeded'",
                        (len(entries), _now(), tenant_id, version_id),
                    )
        elif operation == "rebuild":
            pass
        _outbox_update(db, tenant_id, outbox_id, status="succeeded", attempt=attempt)
        return {"status": "succeeded", "attempt": attempt}
    except Exception as exc:  # noqa: BLE001
        retry_at = (datetime.now(timezone.utc) + timedelta(seconds=min(300, 10 * attempt))).isoformat()
        _outbox_update(
            db, tenant_id, outbox_id, status="pending", attempt=attempt,
            last_error=str(exc), next_retry_at=retry_at,
        )
        raise


# ---------------------------------------------------------------- 重建与回退（新索引验证后切换，保留旧索引）
def rebuild_base_index(db: Any, tenant_id: str, scene_id: str, base_id: str, *,
                       outbox_id: str = "") -> dict[str, Any]:
    """安全重建：按当前 BGE profile 构建并校验临时索引，切换后立即清理旧索引。"""
    started = time.perf_counter()
    scene = require_scene(db, tenant_id, scene_id)
    base = require_base(db, tenant_id, scene_id, base_id)
    old_collection = _vector_collection(base)
    old_profile = str(base.get("index_embedding_profile") or "")
    temp_collection = f"{base_id}:r:{uuid.uuid4().hex[:8]}"
    docs = db.query(
        "SELECT d.id, d.current_version_id, v.file_name "
        "FROM knowledge_scene_document d JOIN knowledge_document_version v "
        "ON v.id = d.current_version_id AND v.tenant_id = d.tenant_id "
        "WHERE d.tenant_id = ? AND d.scene_id = ? AND d.knowledge_base_id = ? "
        "AND d.deleted_at IS NULL AND v.status = 'ready'",
        (tenant_id, scene_id, base_id),
    )
    from cangqing_product.runtime.kernel.llm.embeddings import embedding_profile, get_embedding_model
    from cangqing_product.runtime.storage.vector import get_vector_store

    profile = embedding_profile(db)
    model = get_embedding_model(db)
    store = get_vector_store(db=db, tenant_id=tenant_id)
    if not store.healthy():
        raise O5Error("KNOWLEDGE_INDEX_UNAVAILABLE", "向量库不可用", 503)
    total_chunks = 0
    all_entries: list[dict[str, Any]] = []
    dimension = 0
    validation_vector: list[float] | None = None
    batch_size = _env_int("CQ_KB_EMBED_BATCH_SIZE", EMBED_BATCH_SIZE, 1, 512)
    for doc_id, version_id, file_name in docs:
        rows = db.query(
            "SELECT id, chunk_no, kind, heading_path, locator, text, embedding_text, content_sha256 "
            "FROM knowledge_scene_chunk WHERE tenant_id = ? AND scene_id = ? "
            "AND knowledge_base_id = ? AND document_version_id = ? ORDER BY chunk_no ASC",
            (tenant_id, scene_id, base_id, str(version_id)),
        )
        if not rows:
            continue
        ids_all = [str(r[0]) for r in rows]
        try:
            store.delete_ids(temp_collection, ids_all)
        except Exception:  # noqa: BLE001
            pass
        for start in range(0, len(rows), batch_size):
            batch = rows[start:start + batch_size]
            texts = [str(r[6] or r[5] or "") for r in batch]
            vectors = model.embed_documents(texts) if hasattr(model, "embed_documents") else model.embed(texts)
            if not vectors:
                continue
            batch_dim = len(vectors[0])
            if validation_vector is None:
                validation_vector = [float(value) for value in vectors[0]]
            if dimension and batch_dim != dimension:
                raise O5Error("KNOWLEDGE_EMBEDDING_MISMATCH", "embedding 向量维度不一致，重建终止", 409)
            dimension = batch_dim
            ids = [str(r[0]) for r in batch]
            payloads = [
                {
                    "file": str(file_name or ""),
                    "doc_id": str(doc_id),
                    "chunk": int(batch[i][1] or 0),
                    "kind": str(batch[i][2] or "text"),
                    "heading_path": str(batch[i][3] or ""),
                    "locator": str(batch[i][4] or ""),
                    "tenant_id": tenant_id,
                    "scene_id": scene_id,
                    "knowledge_base_id": base_id,
                    "document_id": str(doc_id),
                    "document_version_id": str(version_id),
                    "chunk_id": ids[i],
                    "chunk_no": int(batch[i][1] or 0),
                    "content_sha256": str(batch[i][7] or ""),
                    "embedding_profile_id": profile["profile_id"],
                }
                for i in range(len(batch))
            ]
            store.upsert(temp_collection, ids, vectors, payloads)
        total_chunks += len(rows)
        for r in rows:
            all_entries.append({
                "entry_id": str(r[0]),
                "doc_id": str(version_id),
                "chunk_index": int(r[1] or 0),
                "filename": str(file_name or ""),
                "kind": str(r[2] or "text"),
                "heading_path": str(r[3] or ""),
                "locator": str(r[4] or ""),
                "content": str(r[5] or ""),
            })
    profile_id = str(profile["profile_id"])
    # 在切换前验证临时向量集合可读，并确认命中来自本知识库与当前 BGE profile。
    # search 端口对不存在/不可读集合可能返回空列表，因此必须显式失败，保留旧索引。
    if total_chunks > 0:
        if validation_vector is None:
            try:
                store.delete_collection(temp_collection)
            except Exception:  # noqa: BLE001
                logger.warning("清理未通过验证的临时索引失败 collection=%s", temp_collection, exc_info=True)
            raise O5Error("KNOWLEDGE_INDEX_VALIDATION_FAILED", "新向量索引没有可验证的向量", 503)
        validation_hits = store.search(temp_collection, validation_vector, top_k=min(5, total_chunks))
        if not any(
            str(hit.get("payload", {}).get("knowledge_base_id") or "") == base_id
            and str(hit.get("payload", {}).get("embedding_profile_id") or "") == profile_id
            for hit in validation_hits
        ):
            try:
                store.delete_collection(temp_collection)
            except Exception:  # noqa: BLE001
                logger.warning("清理未通过验证的临时索引失败 collection=%s", temp_collection, exc_info=True)
            raise O5Error(
                "KNOWLEDGE_INDEX_VALIDATION_FAILED",
                "新向量索引写入后读取验证失败，保留旧索引不切换",
                503,
            )
    # FTS 重建（整体替换该 KB collection）
    from cangqing_product.runtime.kernel.knowledge import keyword_index

    fts_ok = keyword_index.index_collection(db, _fts_collection(tenant_id, scene_id, base_id), all_entries)
    new_collection = temp_collection if total_chunks > 0 else ""
    # WP11：新索引校验通过并切换后立即清理旧索引，不保留旧 MiniLM/旧 collection（用户确认：
    # 不保留两个向量模型，旧向量必须在切换后重新建立/清理）。切换前失败仍保持旧索引不动。
    db.execute(
        "UPDATE knowledge_base SET previous_index_collection = '', previous_embedding_profile = '', "
        "index_collection = ?, index_embedding_profile = ?, updated_at = ? "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (
            new_collection,
            profile_id,
            _now(), base_id, tenant_id, scene_id,
        ),
    )
    old_index_cleaned = False
    old_index_cleanup_error = ""
    if old_collection and old_collection != new_collection:
        try:
            store.delete_collection(old_collection)
            old_index_cleaned = True
        except Exception as exc:  # noqa: BLE001 - 清理失败记录告警，不否定切换结果
            old_index_cleanup_error = f"{type(exc).__name__}: {exc}"
            logger.warning("旧索引清理失败 base=%s collection=%s: %s", base_id, old_collection, exc)
    from cangqing_product.knowledge_runtime import compute_base_health

    base_health = compute_base_health(db, tenant_id, scene_id, base_id)
    if not fts_ok:
        # 全量重建时 FTS 暂不可用，向量索引仍可切换为 vector_only；
        # 为每个已就绪版本登记可重试的 FTS 修复任务，恢复后自动补齐混合检索。
        for doc_id, version_id, _file_name in docs:
            repair_outbox_id = _upsert_outbox(
                db, tenant_id=tenant_id, scene_id=scene_id, base_id=base_id,
                document_id=str(doc_id), version_id=str(version_id), operation="upsert",
                operation_key=f"rebuild-fts:{version_id}:{profile_id}",
                status="pending",
                payload={
                    "document_id": str(doc_id), "document_version_id": str(version_id),
                    "pipeline_version": PIPELINE_VERSION, "target": "fts",
                },
                last_error="FTS 索引重建暂不可用，等待后台修复",
            )
            _enqueue_repair_if_needed(
                db, tenant_id=tenant_id, scene_id=scene_id, base_id=base_id,
                document_id=str(doc_id), version_id=str(version_id), outbox_id=repair_outbox_id,
            )
    if outbox_id:
        _outbox_update(db, tenant_id, outbox_id, status="succeeded", attempt=1)
    return {
        "base_id": base_id,
        "documents": len(docs),
        "chunk_count": total_chunks,
        "collection": new_collection,
        "embedding_profile": profile_id,
        "fts_ok": fts_ok,
        "retrieval_health": base_health["retrieval_health"],
        "retrieval_mode": base_health["retrieval_mode"],
        "old_index_cleaned": old_index_cleaned,
        "old_collection": old_collection,
        "old_index_cleanup_error": old_index_cleanup_error,
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }


def rollback_base_index(db: Any, tenant_id: str, scene_id: str, base_id: str) -> dict[str, Any]:
    """WP11：新索引切换成功后旧索引已清理，不再支持回退旧索引。"""
    require_base(db, tenant_id, scene_id, base_id)
    raise O5Error(
        "KNOWLEDGE_INDEX_ROLLBACK_UNAVAILABLE",
        "新索引验证切换成功后旧索引已清理，不再保留回退能力；请重新重建索引",
        409,
    )


# ---------------------------------------------------------------- 后台任务 handler
def _handle_ingest(payload: dict[str, Any]) -> None:
    tenant_id = str(payload.get("tenant_id") or "default")
    run_id = str(payload.get("ingest_run_id") or "")
    if not run_id:
        return
    db = _db_for_tenant(tenant_id)
    try:
        process_ingest_run(db, tenant_id, run_id)
    finally:
        try:
            db.close()
        except Exception:  # noqa: BLE001
            pass


def _handle_cleanup(payload: dict[str, Any]) -> None:
    tenant_id = str(payload.get("tenant_id") or "default")
    outbox_id = str(payload.get("outbox_id") or "")
    if not outbox_id:
        return
    db = _db_for_tenant(tenant_id)
    try:
        process_outbox(db, tenant_id, outbox_id)
    finally:
        try:
            db.close()
        except Exception:  # noqa: BLE001
            pass


def _handle_repair(payload: dict[str, Any]) -> None:
    _handle_cleanup(payload)


def _handle_rebuild(payload: dict[str, Any]) -> None:
    tenant_id = str(payload.get("tenant_id") or "default")
    scene_id = str(payload.get("scene_id") or "")
    base_id = str(payload.get("knowledge_base_id") or "")
    outbox_id = str(payload.get("outbox_id") or "")
    db = _db_for_tenant(tenant_id)
    try:
        rebuild_base_index(db, tenant_id, scene_id, base_id, outbox_id=outbox_id)
    finally:
        try:
            db.close()
        except Exception:  # noqa: BLE001
            pass


HANDLERS = {
    "knowledge_ingest": _handle_ingest,
    "knowledge_index_cleanup": _handle_cleanup,
    "knowledge_index_repair": _handle_repair,
    "knowledge_index_rebuild": _handle_rebuild,
}


def start_rebuild(
    db: Any, tenant_id: str, scene_id: str, base_id: str, *,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    require_base(db, tenant_id, scene_id, base_id)
    key = str(idempotency_key or "").strip()
    op_suffix = key or uuid.uuid4().hex
    operation_key = f"rebuild:{base_id}:{op_suffix}"
    rows = db.query(
        "SELECT id, status FROM knowledge_index_outbox WHERE tenant_id = ? AND operation_key = ?",
        (tenant_id, operation_key),
    )
    if rows:
        outbox_id = str(rows[0][0])
        status = str(rows[0][1])
    else:
        outbox_id = new_id()
        now = _now()
        status = "pending"
        with db.transaction():
            db.execute(
                "INSERT INTO knowledge_index_outbox "
                "(id, tenant_id, scene_id, knowledge_base_id, document_id, document_version_id, "
                "operation, operation_key, status, payload, attempt, created_at, updated_at) "
                "VALUES (?,?,?,?, '', '', 'rebuild', ?, 'pending', '{}', 0, ?, ?)",
                (outbox_id, tenant_id, scene_id, base_id, operation_key, now, now),
            )
    from cangqing_product import background_jobs as jobs

    job = jobs.enqueue_job(
        tenant_id, "knowledge_index_rebuild", outbox_id,
        {
            "tenant_id": tenant_id,
            "scene_id": scene_id,
            "knowledge_base_id": base_id,
            "outbox_id": outbox_id,
        },
        db=db,
    )
    return {"outbox_id": outbox_id, "job_id": job.get("job_id", ""), "status": status}


__all__ = [
    "HANDLERS",
    "process_ingest_run",
    "process_outbox",
    "rebuild_base_index",
    "rollback_base_index",
    "start_rebuild",
]
