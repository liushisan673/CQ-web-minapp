"""知识库旧数据迁移/重建到 Chroma + FTS（docs/86 §4.6）。

- 事实源仍是 ``knowledge_document`` / ``knowledge_chunk``；旧 ``knowledge_vector``
  不读取、不迁移、不删除；
- 每个租户/员工逻辑 collection 的状态记录在 ``knowledge_reindex_state``；
- ``migrate_to_chroma`` 只补齐未 ready（或 ``force=True``）的 collection，单个
  collection 失败标记 ``failed`` + error，不阻断其他 collection 与服务启动。
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from cangqing_product.runtime.storage.tenant import normalize_tenant_id, tenant_collection

logger = logging.getLogger("cangqing_product.runtime.kernel.knowledge.migrate")

STATE_BACKEND = "chroma"
DEFAULT_EMBEDDING_MODEL = "BAAI/bge-small-zh-v1.5"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _embedding_model_for(db: Any) -> str:
    try:
        from cangqing_product.runtime.kernel.knowledge.retrieval import RetrievalSettingsStore

        model = str(RetrievalSettingsStore(db).embedding().get("model") or "").strip()
        return model or DEFAULT_EMBEDDING_MODEL
    except Exception:  # noqa: BLE001 - 配置不可读时按默认模型记录
        return DEFAULT_EMBEDDING_MODEL


def set_reindex_state(
    db: Any,
    *,
    tenant_id: str,
    collection: str,
    status: str,
    embedding_model: str | None = None,
    indexed_docs: int = 0,
    indexed_chunks: int = 0,
    error: str = "",
) -> None:
    """写入/覆盖某 collection 的迁移状态（幂等 upsert）。"""
    tenant = normalize_tenant_id(tenant_id)
    model = embedding_model or _embedding_model_for(db.for_tenant(tenant))
    try:
        db.execute(
            "INSERT INTO knowledge_reindex_state "
            "(tenant_id, collection, backend, embedding_model, status, "
            "indexed_docs, indexed_chunks, error, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(tenant_id, collection) DO UPDATE SET "
            "backend=excluded.backend, embedding_model=excluded.embedding_model, "
            "status=excluded.status, indexed_docs=excluded.indexed_docs, "
            "indexed_chunks=excluded.indexed_chunks, error=excluded.error, "
            "updated_at=excluded.updated_at",
            (
                tenant,
                collection,
                STATE_BACKEND,
                model,
                status,
                int(indexed_docs),
                int(indexed_chunks),
                str(error or "")[:500],
                _now(),
            ),
        )
    except Exception:  # noqa: BLE001 - 状态表不可用不阻断重建主流程
        logger.warning(
            "写入知识库重建状态失败 tenant=%s collection=%s", tenant, collection, exc_info=True
        )


def mark_collection_ready(
    db: Any,
    *,
    tenant_id: str,
    employee_id: str,
    documents: int,
    chunks: int,
) -> None:
    """单 collection 重建成功后标记 ready（控制台单员工重建入口用）。"""
    tenant = normalize_tenant_id(tenant_id)
    tdb = db.for_tenant(tenant)
    set_reindex_state(
        tdb,
        tenant_id=tenant,
        collection=tenant_collection(tenant, employee_id),
        status="ready",
        embedding_model=_embedding_model_for(tdb),
        indexed_docs=documents,
        indexed_chunks=chunks,
    )


def get_reindex_state(
    db: Any,
    *,
    tenant_id: str | None = None,
    collection: str | None = None,
) -> list[dict[str, Any]]:
    """读取迁移/重建状态（控制台可观测）。"""
    clauses: list[str] = []
    params: list[Any] = []
    if tenant_id:
        clauses.append("tenant_id = ?")
        params.append(normalize_tenant_id(tenant_id))
    if collection:
        clauses.append("collection = ?")
        params.append(str(collection))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    try:
        rows = db.query(
            "SELECT tenant_id, collection, backend, embedding_model, status, "
            "indexed_docs, indexed_chunks, error, updated_at "
            "FROM knowledge_reindex_state" + where + " ORDER BY tenant_id, collection",
            tuple(params),
        )
    except Exception:  # noqa: BLE001 - 未迁移旧库时按空状态
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        out.append(
            {
                "tenant_id": str(row[0]),
                "collection": str(row[1]),
                "backend": str(row[2]),
                "embedding_model": str(row[3]),
                "status": str(row[4]),
                "indexed_docs": int(row[5] or 0),
                "indexed_chunks": int(row[6] or 0),
                "error": str(row[7] or ""),
                "updated_at": (
                    row[8].isoformat() if hasattr(row[8], "isoformat") else row[8]
                ),
            }
        )
    return out


def migrate_to_chroma(
    db: Any,
    *,
    force: bool = False,
    tenant_id: str | None = None,
    rechunk: bool = False,
) -> dict[str, Any]:
    """把旧知识库按当前配置重建到 Chroma + FTS，并记录迁移状态。

    返回汇总：``tenants`` / ``collections`` / ``processed`` / ``skipped`` /
    ``documents`` / ``chunks`` / ``failed``。
    """
    from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

    if tenant_id:
        tenants = [normalize_tenant_id(tenant_id)]
    else:
        try:
            rows = db.query("SELECT DISTINCT tenant_id FROM knowledge_document")
        except Exception:  # noqa: BLE001 - 旧库尚未迁移时直接返回空汇总
            logger.warning("读取知识库租户列表失败", exc_info=True)
            return {
                "tenants": 0,
                "collections": 0,
                "processed": 0,
                "skipped": 0,
                "documents": 0,
                "chunks": 0,
                "failed": [],
            }
        tenants = sorted({normalize_tenant_id(row[0]) for row in rows if row and row[0]})

    processed = skipped = total_docs = total_chunks = total_collections = 0
    failed: list[dict[str, Any]] = []

    for tenant in tenants:
        tdb = db.for_tenant(tenant)
        model = _embedding_model_for(tdb)
        try:
            emp_rows = tdb.query(
                "SELECT DISTINCT employee_id FROM knowledge_document "
                "WHERE tenant_id = ? AND (source <> 'project_file' OR ingest_status = 'ready')",
                (tenant,),
            )
        except Exception:  # noqa: BLE001
            logger.warning("读取知识库员工列表失败 tenant=%s", tenant, exc_info=True)
            continue
        employees = sorted({str(row[0]) for row in emp_rows if row and row[0]})
        for employee_id in employees:
            collection = tenant_collection(tenant, employee_id)
            total_collections += 1
            try:
                state_rows = tdb.query(
                    "SELECT backend, embedding_model, status FROM knowledge_reindex_state "
                    "WHERE tenant_id = ? AND collection = ?",
                    (tenant, collection),
                )
            except Exception:  # noqa: BLE001 - 状态表缺失时按待迁移处理
                state_rows = []
            if (
                not force
                and state_rows
                and str(state_rows[0][0]) == STATE_BACKEND
                and str(state_rows[0][1]) == model
                and str(state_rows[0][2]) == "ready"
            ):
                skipped += 1
                continue
            set_reindex_state(
                tdb,
                tenant_id=tenant,
                collection=collection,
                status="indexing",
                embedding_model=model,
            )
            try:
                store = KnowledgeStore(tdb, tenant_id=tenant)
                docs = store.rebuild_vectors(employee_id, rechunk=rechunk)
                store.sync_keyword(employee_id)
                chunks = store.count_chunks(employee_id)
            except Exception as exc:  # noqa: BLE001 - 单 collection 失败不阻断其他
                message = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    "知识库迁移失败 tenant=%s collection=%s: %s",
                    tenant,
                    collection,
                    message,
                )
                set_reindex_state(
                    tdb,
                    tenant_id=tenant,
                    collection=collection,
                    status="failed",
                    embedding_model=model,
                    error=message,
                )
                failed.append(
                    {"tenant_id": tenant, "collection": collection, "error": message}
                )
                continue
            set_reindex_state(
                tdb,
                tenant_id=tenant,
                collection=collection,
                status="ready",
                embedding_model=model,
                indexed_docs=docs,
                indexed_chunks=chunks,
            )
            processed += 1
            total_docs += int(docs)
            total_chunks += int(chunks)

    return {
        "tenants": len(tenants),
        "collections": total_collections,
        "processed": processed,
        "skipped": skipped,
        "documents": total_docs,
        "chunks": total_chunks,
        "failed": failed,
    }


__all__ = [
    "get_reindex_state",
    "mark_collection_ready",
    "migrate_to_chroma",
    "set_reindex_state",
]
