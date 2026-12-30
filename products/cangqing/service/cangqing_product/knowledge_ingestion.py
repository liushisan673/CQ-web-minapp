"""O5 文档加工流水线、索引发布、outbox 补偿与重建（复用 background_job）。

状态机：uploaded -> queued -> parsing -> chunking -> embedding -> indexing -> ready
失败 -> failed；重试 -> 新 ingest_run -> queued；发布原子切换 current_version_id，
旧版本 superseded 且保留索引引用；新版本失败不影响旧版本可检索。
"""

from __future__ import annotations

import hashlib
import json
import logging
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


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _db_for_tenant(tenant_id: str) -> Any:
    from cangqing_product.runtime.storage.db import Database

    return Database(tenant_id=tenant_id)


def _vector_collection(base: dict[str, Any]) -> str:
    return str(base.get("index_collection") or base["id"])


def _fts_collection(tenant_id: str, scene_id: str, base_id: str) -> str:
    return f"{tenant_id}:{scene_id}:{base_id}"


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


def _get_run(db: Any, tenant_id: str, run_id: str) -> dict[str, Any] | None:
    rows = db.query(
        "SELECT id, tenant_id, scene_id, knowledge_base_id, document_id, document_version_id, "
        "job_id, status, progress, stage, attempt, idempotency_key, pipeline_version, "
        "parser_result, chunk_count, embedding_count, vector_indexed_count, fts_indexed_count, "
        "retrieval_health, error_code, error_message, started_at, finished_at, created_at, updated_at "
        "FROM knowledge_ingest_run WHERE id = ? AND tenant_id = ?",
        (run_id, tenant_id),
    )
    if not rows:
        return None
    keys = [
        "id", "tenant_id", "scene_id", "knowledge_base_id", "document_id",
        "document_version_id", "job_id", "status", "progress", "stage", "attempt",
        "idempotency_key", "pipeline_version", "parser_result", "chunk_count",
        "embedding_count", "vector_indexed_count", "fts_indexed_count",
        "retrieval_health", "error_code", "error_message", "started_at",
        "finished_at", "created_at", "updated_at",
    ]
    data = dict(zip(keys, rows[0]))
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
        "mime_type, file_size, content_sha256, storage_backend, blob_key, status, created_by "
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
        "created_by": str(r[12] or ""),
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
            _cleanup_version_index(
                db, tenant_id, run["scene_id"], base, run["document_version_id"],
            )
    except Exception:  # noqa: BLE001
        logger.warning("失败后清理版本索引异常 version=%s", run["document_version_id"], exc_info=True)
    db.execute(
        "UPDATE knowledge_ingest_run SET status = 'failed', stage = ?, progress = 100, "
        "error_code = ?, error_message = ?, retrieval_health = 'unavailable', "
        "finished_at = ?, updated_at = ? WHERE id = ? AND tenant_id = ?",
        (stage, code[:64], (message or "")[:500], now, now, run["id"], tenant_id),
    )
    db.execute(
        "UPDATE knowledge_document_version SET status = 'failed', error_code = ?, "
        "error_message = ? WHERE id = ? AND tenant_id = ?",
        (code[:64], (message or "")[:500], run["document_version_id"], tenant_id),
    )
    doc = _load_doc(db, tenant_id, run["document_id"])
    if doc is not None:
        current = doc.get("current_version_id")
        # 新版本失败时若仍有旧 current version，文档保持 ready 可检索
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


def process_ingest_run(db: Any, tenant_id: str, run_id: str) -> dict[str, Any]:
    """执行一个 O5 加工 run（幂等，可按 run_id 重入）。"""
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

    now = _now()
    attempt = int(run.get("attempt") or 0) + 1
    # 清空该版本旧切片/索引，保证重跑不产生重复 chunk（幂等）
    _cleanup_version_index(db, tenant_id, scene_id, base, version["id"])
    db.execute(
        "UPDATE knowledge_document_version SET status = 'processing' "
        "WHERE id = ? AND tenant_id = ?",
        (version["id"], tenant_id),
    )
    db.execute(
        "UPDATE knowledge_scene_document SET status = 'processing', updated_at = ? "
        "WHERE id = ? AND tenant_id = ? AND deleted_at IS NULL",
        (now, doc["id"], tenant_id),
    )
    db.execute(
        "UPDATE knowledge_ingest_run SET status = 'parsing', stage = 'parsing', progress = 10, "
        "attempt = ?, started_at = COALESCE(started_at, ?), error_code = NULL, error_message = NULL, "
        "finished_at = NULL, updated_at = ? WHERE id = ? AND tenant_id = ?",
        (attempt, now, now, run_id, tenant_id),
    )

    # ---------------- Stage A/B 读取与解析
    try:
        from cangqing_product.knowledge_storage import KnowledgeStorageError, ObjectRef, get_knowledge_storage

        storage = get_knowledge_storage(version["storage_backend"])
        ref = ObjectRef(storage_backend=version["storage_backend"], blob_key=version["blob_key"])
        if not version["blob_key"]:
            raise KnowledgeStorageError("缺少原始文件对象")
        raw = storage.get_object(ref)
    except KnowledgeStorageError as exc:
        _mark_failed(db, run, code="KNOWLEDGE_FILE_STORAGE_FAILED", message=str(exc), stage="parsing", base=base)
        raise RuntimeError(f"知识文件读取失败: {exc}") from exc
    except Exception as exc:  # noqa: BLE001
        _mark_failed(db, run, code="KNOWLEDGE_FILE_STORAGE_FAILED", message=str(exc), stage="parsing", base=base)
        raise RuntimeError(f"知识文件读取失败: {exc}") from exc

    try:
        from cangqing_product.runtime.kernel.knowledge.parsing import Block, parse_file

        parsed = parse_file(version["file_name"], raw)
    except Exception as exc:  # noqa: BLE001
        _mark_failed(db, run, code="KNOWLEDGE_PARSE_FAILED", message=str(exc), stage="parsing", base=base)
        return {"status": "failed", "error_code": "KNOWLEDGE_PARSE_FAILED"}
    full_text = str(parsed.full_text or "").strip()
    if not parsed.has_content() or not full_text:
        _mark_failed(
            db, run, code="KNOWLEDGE_EMPTY_TEXT",
            message="未抽取到有效文本（可能为扫描件或空白文档），不支持 OCR",
            stage="parsing", base=base,
        )
        return {"status": "failed", "error_code": "KNOWLEDGE_EMPTY_TEXT"}
    parser_meta: dict[str, Any] = {
        "parser": version["file_name"].rsplit(".", 1)[-1].lower() if "." in version["file_name"] else "text",
        "parser_version": "1",
        "warnings": [],
        "truncated": bool(getattr(parsed, "truncated", False)),
    }
    # ---------------- Stage C 元数据（已在写入时按 schema 版本校验；此处校验必填仍成立）
    metadata = doc.get("metadata") or {}
    if not isinstance(metadata, dict):
        metadata = {}
    metadata_json = dumps(metadata)

    # ---------------- Stage D 切片
    try:
        from cangqing_product.runtime.kernel.knowledge.chunker import (
            chunk_blocks,
            chunk_blocks_ex,
            embed_text_for_chunk,
        )

        chunk_list, chunk_truncated = chunk_blocks_ex(parsed.blocks)
        if not chunk_list and full_text:
            chunk_list = chunk_blocks([Block(kind="text", text=full_text)])
    except Exception as exc:  # noqa: BLE001
        _mark_failed(db, run, code="KNOWLEDGE_CHUNK_FAILED", message=str(exc), stage="chunking", base=base)
        return {"status": "failed", "error_code": "KNOWLEDGE_CHUNK_FAILED"}
    if not chunk_list:
        _mark_failed(db, run, code="KNOWLEDGE_EMPTY_TEXT", message="未生成有效切片", stage="chunking", base=base)
        return {"status": "failed", "error_code": "KNOWLEDGE_EMPTY_TEXT"}
    if chunk_truncated:
        parser_meta["warnings"].append("chunk_truncated")
    _update_run(db, run_id, tenant_id, status="chunking", stage="chunking", progress=30)
    chunk_rows: list[tuple[Any, ...]] = []
    chunk_ids: list[str] = []
    embedding_texts: list[str] = []
    for chunk in chunk_list:
        cid = _chunk_id(version["id"], int(chunk.ordinal))
        chunk_ids.append(cid)
        embedding_text = embed_text_for_chunk(
            version["file_name"],
            {"heading_path": chunk.heading_path, "text": chunk.text},
        )
        embedding_texts.append(embedding_text)
        chunk_rows.append((
            cid, tenant_id, scene_id, base_id, doc["id"], version["id"],
            int(chunk.ordinal), str(chunk.kind or "text"), str(chunk.heading_path or ""),
            str(chunk.locator or ""), str(chunk.text or ""), embedding_text,
            int(chunk.char_start or 0), int(chunk.char_end or 0),
            hashlib.sha256(str(chunk.text or "").encode("utf-8")).hexdigest(),
            metadata_json, _now(),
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
        db.execute(
            "UPDATE knowledge_ingest_run SET chunk_count = ?, progress = 45, updated_at = ? "
            "WHERE id = ? AND tenant_id = ?",
            (len(chunk_rows), _now(), run_id, tenant_id),
        )

    # ---------------- Stage E Embedding
    _update_run(db, run_id, tenant_id, status="embedding", stage="embedding", progress=55)
    try:
        from cangqing_product.runtime.kernel.knowledge.retrieval import RetrievalSettingsStore
        from cangqing_product.runtime.kernel.llm.embeddings import embed_texts

        emb_cfg = RetrievalSettingsStore(db.for_tenant(tenant_id)).embedding()
        embedding_profile_id = f"{emb_cfg.get('provider')}:{emb_cfg.get('model')}"
        vectors: list[list[float]] = []
        for start in range(0, len(embedding_texts), EMBED_BATCH_SIZE):
            vectors.extend(embed_texts(embedding_texts[start:start + EMBED_BATCH_SIZE], db=db))
    except Exception as exc:  # noqa: BLE001
        _mark_failed(db, run, code="KNOWLEDGE_EMBEDDING_FAILED", message=str(exc), stage="embedding", base=base)
        raise RuntimeError(f"O5 embedding 失败: {exc}") from exc
    if len(vectors) != len(chunk_rows):
        _mark_failed(
            db, run, code="KNOWLEDGE_EMBEDDING_FAILED",
            message=f"embedding 数量不一致（{len(vectors)} != {len(chunk_rows)}）",
            stage="embedding", base=base,
        )
        raise RuntimeError("O5 embedding 数量不一致")
    dimension = len(vectors[0]) if vectors and vectors[0] is not None else 0
    parser_meta["embedding_profile"] = {
        "provider": emb_cfg.get("provider"),
        "model": emb_cfg.get("model"),
        "dimension": dimension,
        "profile_id": embedding_profile_id,
    }
    parser_meta["truncated"] = bool(parser_meta.get("truncated") or chunk_truncated)
    _update_run(db, run_id, tenant_id, embedding_count=len(vectors), progress=65,
                parser_result=dumps(parser_meta))

    # ---------------- Stage F 向量索引
    _update_run(db, run_id, tenant_id, status="indexing", stage="indexing", progress=75)
    collection = _vector_collection(base)
    payloads = []
    for index, chunk in enumerate(chunk_list):
        payloads.append({
            "file": version["file_name"],
            "doc_id": doc["id"],
            "chunk": int(chunk.ordinal),
            "kind": str(chunk.kind or "text"),
            "heading_path": str(chunk.heading_path or ""),
            "locator": str(chunk.locator or ""),
            "tenant_id": tenant_id,
            "scene_id": scene_id,
            "knowledge_base_id": base_id,
            "document_id": doc["id"],
            "document_version_id": version["id"],
            "chunk_id": chunk_ids[index],
            "chunk_no": int(chunk.ordinal),
            "content_sha256": chunk_rows[index][14],
            "embedding_profile_id": embedding_profile_id,
        })
    try:
        from cangqing_product.runtime.storage.vector import get_vector_store

        store = get_vector_store(db=db, tenant_id=tenant_id)
        if not store.healthy():
            raise RuntimeError("向量库不可用")
        try:
            store.delete_ids(collection, chunk_ids)
        except Exception:  # noqa: BLE001
            pass
        vector_indexed = 0
        for start in range(0, len(chunk_ids), 128):
            end = start + 128
            vector_indexed += int(store.upsert(
                collection, chunk_ids[start:end], vectors[start:end], payloads[start:end],
            ) or 0)
        if vector_indexed != len(chunk_rows):
            raise RuntimeError(f"向量写入数量不一致（{vector_indexed} != {len(chunk_rows)}）")
    except Exception as exc:  # noqa: BLE001
        _mark_failed(db, run, code="KNOWLEDGE_INDEX_UNAVAILABLE", message=str(exc), stage="indexing", base=base)
        raise RuntimeError(f"O5 向量索引失败: {exc}") from exc
    _update_run(db, run_id, tenant_id, vector_indexed_count=vector_indexed, progress=85)

    # ---------------- Stage F FTS 关键词索引（失败可降级 vector_only）
    fts_ok = False
    fts_error = ""
    fts_count = 0
    try:
        from cangqing_product.runtime.kernel.knowledge import keyword_index

        entries = []
        for index, chunk in enumerate(chunk_list):
            entries.append({
                "entry_id": chunk_ids[index],
                "doc_id": version["id"],  # 版本级隔离：doc_id=version_id 避免多版本互相覆盖
                "chunk_index": int(chunk.ordinal),
                "filename": version["file_name"],
                "kind": str(chunk.kind or "text"),
                "heading_path": str(chunk.heading_path or ""),
                "locator": str(chunk.locator or ""),
                "content": str(chunk.text or ""),
            })
        fts_ok = bool(keyword_index.index_document(db, _fts_collection(tenant_id, scene_id, base_id), version["id"], entries))
        fts_count = len(entries) if fts_ok else 0
        if not fts_ok:
            fts_error = "fts_index_write_failed"
    except Exception as exc:  # noqa: BLE001
        fts_ok = False
        fts_error = str(exc)
    try:
        _configs = effective_configs(
            db, tenant_id,
            require_scene(db, tenant_id, scene_id),
            require_base(db, tenant_id, scene_id, base_id),
        )
        mode = str(_configs["retrieval_config"].get("mode") or "hybrid")
    except Exception:  # noqa: BLE001
        mode = "hybrid"
    if not fts_ok and mode == "keyword":
        _mark_failed(db, run, code="KNOWLEDGE_INDEX_UNAVAILABLE",
                     message=f"FTS 关键词索引失败: {fts_error}", stage="indexing", base=base)
        raise RuntimeError(f"FTS 关键词索引失败: {fts_error}")
    retrieval_health = "healthy" if fts_ok else "degraded"

    # ---------------- Stage G 发布校验与原子切换
    # 重新计算版本/配置版本记录
    try:
        from cangqing_product.runtime.kernel.knowledge.retrieval import RetrievalSettingsStore
        emb_cfg2 = RetrievalSettingsStore(db.for_tenant(tenant_id)).embedding()
        parser_meta["parser_result_summary"] = {
            "chunk_count": len(chunk_rows),
            "embedding_count": len(vectors),
            "vector_indexed_count": vector_indexed,
            "fts_indexed_count": fts_count,
        }
        parser_meta["config_versions"] = {
            "metadata_schema_version": doc["metadata_schema_version"],
            "scene_retrieval_config_version": int(require_scene(db, tenant_id, scene_id)["retrieval_config_version"]),
            "knowledge_base_retrieval_config_version": int(base["retrieval_config_version"]),
            "embedding_profile_id": embedding_profile_id,
            "embedding_model": emb_cfg2.get("model"),
            "retrieval_mode": "hybrid" if fts_ok else ("vector_only" if mode != "keyword" else "unavailable"),
        }
    except Exception:  # noqa: BLE001
        parser_meta["config_versions"] = {}
    if not fts_ok:
        parser_meta["warnings"].append("KNOWLEDGE_RETRIEVAL_DEGRADED")
        parser_meta["fts_error"] = fts_error[:300]
    now = _now()
    outbox_id = ""
    try:
        with db.transaction():
            cur = db.execute(
                "UPDATE knowledge_ingest_run SET status = 'succeeded', stage = 'published', "
                "progress = 100, chunk_count = ?, embedding_count = ?, vector_indexed_count = ?, "
                "fts_indexed_count = ?, retrieval_health = ?, parser_result = ?, "
                "error_code = NULL, error_message = NULL, finished_at = ?, updated_at = ? "
                "WHERE id = ? AND tenant_id = ? AND status IN "
                "('parsing','chunking','embedding','indexing','failed')",
                (
                    len(chunk_rows), len(vectors), vector_indexed, fts_count,
                    retrieval_health, dumps(parser_meta), now, now, run_id, tenant_id,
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
            db.execute(
                "UPDATE knowledge_document_version SET status = 'ready', error_code = NULL, "
                "error_message = NULL, extracted_text_sha256 = ?, parser_name = ?, parser_version = ? "
                "WHERE id = ? AND tenant_id = ?",
                (
                    hashlib.sha256(full_text.encode("utf-8")).hexdigest(),
                    str(parser_meta.get("parser") or ""), str(parser_meta.get("parser_version") or "1"),
                    version["id"], tenant_id,
                ),
            )
            db.execute(
                "UPDATE knowledge_scene_document SET current_version_id = ?, status = 'ready', "
                "updated_at = ?, updated_by = ? WHERE id = ? AND tenant_id = ? AND deleted_at IS NULL",
                (version["id"], now, version["created_by"] or "system", doc["id"], tenant_id),
            )
            outbox_id = _upsert_outbox(
                db, tenant_id=tenant_id, scene_id=scene_id, base_id=base_id,
                document_id=doc["id"], version_id=version["id"], operation="upsert",
                operation_key=f"upsert:{version['id']}:{run['pipeline_version']}",
                status="succeeded" if fts_ok else "pending",
                payload={
                    "document_id": doc["id"], "document_version_id": version["id"],
                    "chunk_count": len(chunk_rows), "fts_ok": fts_ok,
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
        _mark_failed(db, run, code="KNOWLEDGE_INDEX_UNAVAILABLE", message=str(exc), stage="publishing", base=base)
        raise
    return {
        "status": "succeeded",
        "retrieval_health": retrieval_health,
        "chunk_count": len(chunk_rows),
        "vector_indexed_count": vector_indexed,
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
            "SELECT id, index_collection FROM knowledge_base WHERE id = ? AND tenant_id = ?",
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
                "SELECT id, storage_backend, blob_key FROM knowledge_document_version "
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
                    "SELECT id, chunk_no, kind, heading_path, locator, text, file_name "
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
                    db.execute(
                        "UPDATE knowledge_index_outbox SET status = 'succeeded', last_error = '', updated_at = ? "
                        "WHERE tenant_id = ? AND operation_key = ?",
                        (_now(), tenant_id, f"upsert:{version_id}:v1"),
                    )
        elif operation == "rebuild":
            # 重建由 rebuild 任务执行；此处作为补偿兜底不做重复重建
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


# ---------------------------------------------------------------- 重建索引
def rebuild_base_index(db: Any, tenant_id: str, scene_id: str, base_id: str, *,
                       outbox_id: str = "") -> dict[str, Any]:
    """安全重建：先构建临时 collection → 校验 → 切换 KB index_collection → 清理旧 collection。"""
    scene = require_scene(db, tenant_id, scene_id)
    base = require_base(db, tenant_id, scene_id, base_id)
    old_collection = _vector_collection(base)
    temp_collection = f"{base_id}:r:{uuid.uuid4().hex[:8]}"
    docs = db.query(
        "SELECT d.id, d.current_version_id, v.file_name "
        "FROM knowledge_scene_document d JOIN knowledge_document_version v "
        "ON v.id = d.current_version_id AND v.tenant_id = d.tenant_id "
        "WHERE d.tenant_id = ? AND d.scene_id = ? AND d.knowledge_base_id = ? "
        "AND d.deleted_at IS NULL AND v.status = 'ready'",
        (tenant_id, scene_id, base_id),
    )
    from cangqing_product.runtime.kernel.llm.embeddings import embed_texts
    from cangqing_product.runtime.storage.vector import get_vector_store

    store = get_vector_store(db=db, tenant_id=tenant_id)
    if not store.healthy():
        raise O5Error("KNOWLEDGE_INDEX_UNAVAILABLE", "向量库不可用", 503)
    total_chunks = 0
    all_entries: list[dict[str, Any]] = []
    for doc_id, version_id, file_name in docs:
        rows = db.query(
            "SELECT id, chunk_no, kind, heading_path, locator, text, embedding_text, content_sha256 "
            "FROM knowledge_scene_chunk WHERE tenant_id = ? AND scene_id = ? "
            "AND knowledge_base_id = ? AND document_version_id = ? ORDER BY chunk_no ASC",
            (tenant_id, scene_id, base_id, str(version_id)),
        )
        if not rows:
            continue
        texts = [str(r[6] or r[5] or "") for r in rows]
        vectors: list[list[float]] = []
        for start in range(0, len(texts), EMBED_BATCH_SIZE):
            vectors.extend(embed_texts(texts[start:start + EMBED_BATCH_SIZE], db=db))
        ids = [str(r[0]) for r in rows]
        payloads = [
            {
                "file": str(file_name or ""),
                "doc_id": str(doc_id),
                "chunk": int(rows[i][1] or 0),
                "kind": str(rows[i][2] or "text"),
                "heading_path": str(rows[i][3] or ""),
                "locator": str(rows[i][4] or ""),
                "tenant_id": tenant_id,
                "scene_id": scene_id,
                "knowledge_base_id": base_id,
                "document_id": str(doc_id),
                "document_version_id": str(version_id),
                "chunk_id": ids[i],
                "chunk_no": int(rows[i][1] or 0),
                "content_sha256": str(rows[i][7] or ""),
            }
            for i in range(len(rows))
        ]
        for start in range(0, len(ids), 128):
            end = start + 128
            store.upsert(temp_collection, ids[start:end], vectors[start:end], payloads[start:end])
        total_chunks += len(ids)
        for i, r in enumerate(rows):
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
    # FTS 重建（整体替换该 KB collection）
    from cangqing_product.runtime.kernel.knowledge import keyword_index

    fts_ok = keyword_index.index_collection(db, _fts_collection(tenant_id, scene_id, base_id), all_entries)
    # 原子切换索引指针
    db.execute(
        "UPDATE knowledge_base SET index_collection = ?, updated_at = ? "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (temp_collection if total_chunks > 0 else "", _now(), base_id, tenant_id, scene_id),
    )
    try:
        if old_collection and old_collection != temp_collection:
            store.delete_collection(old_collection)
    except Exception:  # noqa: BLE001
        logger.warning("清理旧 collection 失败 collection=%s", old_collection, exc_info=True)
    if outbox_id:
        _outbox_update(db, tenant_id, outbox_id, status="succeeded", attempt=1)
    return {
        "base_id": base_id,
        "documents": len(docs),
        "chunk_count": total_chunks,
        "collection": temp_collection if total_chunks > 0 else "",
        "fts_ok": fts_ok,
        "retrieval_health": "healthy" if fts_ok else "degraded",
        "elapsed_ms": 0,
    }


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
    "start_rebuild",
]
