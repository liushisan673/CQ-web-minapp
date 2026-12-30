"""O5 检索运行时、检索健康与 Agent 访问模式解析。

约束（V1.1 02/03）：
- 检索范围只由可信 KnowledgeScope / Agent SecurityContext（tenant_id + employee_id）解析；
- 不接受客户端传入 scene/base/employee/collection 作为授权依据；
- 向量与 FTS 隔离：O5 向量 collection 按 KB 逻辑 key（Chroma 内部映射为 kb_<safe>_<sha12>），
  O5 FTS collection 为 tenant:scene:kb；
- 检索降级：healthy/hybrid、degraded/vector_only、unavailable；禁止隐式 legacy ↔ scene 回退。
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any

from cangqing_product.knowledge_scenes import (
    KnowledgeScope,
    O5Error,
    _validate_field_value,
    effective_configs,
    iso_value,
    loads,
    require_base,
    require_scene,
)

# ---------------------------------------------------------------- 基础健康
def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _vector_healthy(db: Any, tenant_id: str) -> bool:
    try:
        from cangqing_product.runtime.storage.vector import get_vector_store

        return bool(get_vector_store(db=db, tenant_id=tenant_id).healthy())
    except Exception:  # noqa: BLE001
        return False


def _fts_healthy(db: Any) -> bool:
    try:
        from cangqing_product.runtime.kernel.knowledge import keyword_index

        return bool(keyword_index.status(db).get("healthy"))
    except Exception:  # noqa: BLE001
        return False


def _collection_key(base: dict[str, Any]) -> str:
    return str(base.get("index_collection") or base["id"])


def _base_ready_count(db: Any, tenant_id: str, scene_id: str, base_id: str) -> int:
    rows = db.query(
        "SELECT COUNT(*) FROM knowledge_scene_document d "
        "JOIN knowledge_document_version v "
        "ON v.id = d.current_version_id AND v.tenant_id = d.tenant_id "
        "JOIN knowledge_asset a ON a.id = d.asset_id AND a.tenant_id = d.tenant_id "
        "AND a.scene_id = d.scene_id AND a.knowledge_base_id = d.knowledge_base_id "
        "WHERE d.tenant_id = ? AND d.scene_id = ? AND d.knowledge_base_id = ? "
        "AND d.deleted_at IS NULL AND d.current_version_id IS NOT NULL "
        "AND v.status = 'ready' AND a.status = 'published' AND a.review_status = 'approved'",
        (tenant_id, scene_id, base_id),
    )
    return int(rows[0][0] or 0) if rows else 0


def _embedding_mismatch(db: Any, base: dict[str, Any]) -> tuple[bool, str]:
    """校验知识库当前索引 embedding profile 与当前配置是否一致。"""
    kb_profile = str(base.get("index_embedding_profile") or "")
    if not kb_profile:
        return False, ""
    try:
        from cangqing_product.runtime.kernel.llm.embeddings import embedding_profile

        current = str(embedding_profile(db).get("profile_id") or "")
    except Exception:  # noqa: BLE001 - 配置不可读时不在健康检查中误报
        return False, ""
    return (bool(current) and kb_profile != current), kb_profile


def _latest_success_at(db: Any, tenant_id: str, scene_id: str, base_id: str) -> str | None:
    rows = db.query(
        "SELECT MAX(finished_at) FROM knowledge_ingest_run "
        "WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ? "
        "AND status = 'succeeded'",
        (tenant_id, scene_id, base_id),
    )
    if not rows or not rows[0][0]:
        return None
    return iso_value(rows[0][0])


def compute_base_health(
    db: Any, tenant_id: str, scene_id: str, base_id: str,
    *, _cache: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """知识库检索健康：生命周期状态与检索健康独立。"""
    cache = _cache if _cache is not None else {}
    if "vector_ok" not in cache:
        cache["vector_ok"] = _vector_healthy(db, tenant_id)
        cache["fts_ok"] = _fts_healthy(db)
    vector_ok = bool(cache["vector_ok"])
    fts_ok = bool(cache["fts_ok"])
    now = _now()
    try:
        base = require_base(db, tenant_id, scene_id, base_id)
    except O5Error:
        return {
            "knowledge_base_id": base_id,
            "retrieval_health": "unavailable",
            "retrieval_mode": "unavailable",
            "reason": "base_not_found",
            "vector_available": vector_ok,
            "fts_available": fts_ok,
            "documents_ready": 0,
            "last_success_at": None,
            "last_checked_at": now,
        }
    ready_count = _base_ready_count(db, tenant_id, scene_id, base_id)
    try:
        scene = require_scene(db, tenant_id, scene_id)
        configs = effective_configs(db, tenant_id, scene, base)
        mode = str(configs["retrieval_config"].get("mode") or "hybrid")
    except Exception:  # noqa: BLE001
        mode = "hybrid"
    base_info = {
        "knowledge_base_id": base_id,
        "status": base["status"],
        "documents_ready": ready_count,
        "vector_available": vector_ok,
        "fts_available": fts_ok,
        "last_success_at": _latest_success_at(db, tenant_id, scene_id, base_id),
        "last_checked_at": now,
    }
    if ready_count <= 0:
        base_info.update(
            retrieval_health="unavailable",
            retrieval_mode="unavailable",
            reason="no_ready_content",
        )
        return base_info
    mismatch, kb_profile = _embedding_mismatch(db, base)
    if mismatch:
        base_info.update(
            retrieval_health="unavailable",
            retrieval_mode="unavailable",
            reason="embedding_profile_mismatch",
            indexed_embedding_profile=kb_profile,
        )
        return base_info
    if mode == "vector":
        if vector_ok:
            base_info.update(retrieval_health="healthy", retrieval_mode="vector_only", reason="")
        else:
            base_info.update(retrieval_health="unavailable", retrieval_mode="unavailable", reason="vector_unavailable")
        return base_info
    if mode == "keyword":
        if fts_ok:
            base_info.update(retrieval_health="healthy", retrieval_mode="keyword_only", reason="")
        else:
            base_info.update(retrieval_health="unavailable", retrieval_mode="unavailable", reason="fts_unavailable")
        return base_info
    # hybrid
    if vector_ok and fts_ok:
        base_info.update(retrieval_health="healthy", retrieval_mode="hybrid", reason="")
    elif vector_ok and not fts_ok:
        base_info.update(
            retrieval_health="degraded",
            retrieval_mode="vector_only",
            reason="fts_unavailable",
            warning_code="KNOWLEDGE_RETRIEVAL_DEGRADED",
        )
    elif not vector_ok and fts_ok:
        # 配置未显式支持关键词单路时按不可用处理（不得伪报 hybrid）
        base_info.update(
            retrieval_health="unavailable",
            retrieval_mode="unavailable",
            reason="vector_unavailable",
        )
    else:
        base_info.update(
            retrieval_health="unavailable",
            retrieval_mode="unavailable",
            reason="vector_and_fts_unavailable",
        )
    return base_info


def compute_scene_health(db: Any, tenant_id: str, scene_id: str) -> dict[str, Any]:
    now = _now()
    try:
        require_scene(db, tenant_id, scene_id)
    except O5Error:
        return {
            "scene_id": scene_id,
            "retrieval_health": "unavailable",
            "retrieval_mode": "unavailable",
            "reason": "scene_not_found",
            "vector_available": False,
            "fts_available": False,
            "affected_kb_ids": [],
            "last_success_at": None,
            "last_checked_at": now,
        }
    rows = db.query(
        "SELECT id FROM knowledge_base WHERE tenant_id = ? AND scene_id = ? AND status = 'active' "
        "ORDER BY created_at ASC, id ASC",
        (tenant_id, scene_id),
    )
    base_ids = [str(r[0]) for r in rows]
    if not base_ids:
        return {
            "scene_id": scene_id,
            "retrieval_health": "unavailable",
            "retrieval_mode": "unavailable",
            "reason": "no_active_base",
            "vector_available": _vector_healthy(db, tenant_id),
            "fts_available": _fts_healthy(db),
            "affected_kb_ids": [],
            "bases": [],
            "last_success_at": None,
            "last_checked_at": now,
        }
    cache: dict[str, Any] = {}
    healths = [
        compute_base_health(db, tenant_id, scene_id, bid, _cache=cache)
        for bid in base_ids
    ]
    healthy = [h for h in healths if h["retrieval_health"] == "healthy"]
    degraded = [h for h in healths if h["retrieval_health"] == "degraded"]
    unhealthy = [h for h in healths if h["retrieval_health"] == "unavailable"]
    affected = [h["knowledge_base_id"] for h in healths if h["retrieval_health"] != "healthy"]
    last_success_values = [h["last_success_at"] for h in healths if h.get("last_success_at")]
    if healthy:
        overall = "healthy"
        reason = ""
        mode = "hybrid" if all(h.get("retrieval_mode") == "hybrid" for h in healthy) else healthy[0].get("retrieval_mode", "hybrid")
    elif degraded:
        overall = "degraded"
        reason = degraded[0].get("reason", "fts_unavailable")
        mode = degraded[0].get("retrieval_mode", "vector_only")
    else:
        overall = "unavailable"
        reason = unhealthy[0].get("reason", "unavailable") if unhealthy else "unavailable"
        mode = "unavailable"
    return {
        "scene_id": scene_id,
        "retrieval_health": overall,
        "retrieval_mode": mode,
        "reason": reason,
        "vector_available": bool(cache.get("vector_ok")),
        "fts_available": bool(cache.get("fts_ok")),
        "affected_kb_ids": affected,
        "last_success_at": max(last_success_values) if last_success_values else None,
        "last_checked_at": now,
        "bases": healths,
    }


# ---------------------------------------------------------------- 查询规范化/过滤
def normalize_query(query: Any) -> str:
    text = str(query or "")
    text = "".join(ch for ch in text if ord(ch) >= 32 or ch in "\t\n")
    text = text.strip()
    if not text:
        raise O5Error("KNOWLEDGE_INVALID_QUERY", "query 不能为空", 422)
    if len(text) > 2000:
        raise O5Error("KNOWLEDGE_INVALID_QUERY", "query 不能超过 2000 字", 422)
    return text


def validate_filters(filters: Any, schema: dict[str, Any]) -> dict[str, Any]:
    """过滤字段必须登记在当前 metadata_schema 中；未知字段 422。"""
    if filters is None:
        return {}
    if not isinstance(filters, dict):
        raise O5Error("KNOWLEDGE_FILTER_INVALID", "filters 必须为对象", 422)
    if "metadata" in filters and len(filters) == 1:
        filters = filters.get("metadata") or {}
    if not isinstance(filters, dict):
        raise O5Error("KNOWLEDGE_FILTER_INVALID", "filters 必须为对象", 422)
    fields = {f["key"]: f for f in (schema.get("fields") or [])}
    out: dict[str, Any] = {}
    for key, value in filters.items():
        if key not in fields:
            raise O5Error(
                "KNOWLEDGE_FILTER_INVALID",
                f"未知过滤字段: {key}",
                422,
                {"field": str(key)},
            )
        field = fields[key]
        if isinstance(value, list):
            values = [_validate_field_value(field, item) for item in value]
            out[key] = values
        else:
            out[key] = [_validate_field_value(field, value)]
    return out


def _hit_matches_filters(metadata: dict[str, Any], filters: dict[str, list[Any]]) -> bool:
    for key, allowed in filters.items():
        if metadata.get(key) not in allowed:
            return False
    return True


# ---------------------------------------------------------------- DB 回查
def _load_valid_chunks(
    db: Any, scope: KnowledgeScope, chunk_ids: list[str]
) -> dict[str, dict[str, Any]]:
    ids = [str(cid) for cid in chunk_ids if str(cid)]
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    rows = db.query(
        "SELECT c.id, c.document_id, c.document_version_id, c.chunk_no, c.kind, "
        "c.heading_path, c.locator, c.text, c.content_sha256, c.metadata, "
        "d.file_name, d.metadata, d.source, d.content_type "
        "FROM knowledge_scene_chunk c "
        "JOIN knowledge_scene_document d "
        "ON d.id = c.document_id AND d.tenant_id = c.tenant_id "
        "JOIN knowledge_document_version v "
        "ON v.id = d.current_version_id AND v.tenant_id = d.tenant_id "
        "JOIN knowledge_asset a ON a.id = d.asset_id AND a.tenant_id = d.tenant_id "
        "AND a.scene_id = d.scene_id AND a.knowledge_base_id = d.knowledge_base_id "
        "WHERE c.tenant_id = ? AND c.scene_id = ? AND c.knowledge_base_id = ? "
        f"AND c.id IN ({placeholders}) "
        "AND d.deleted_at IS NULL AND v.status = 'ready' "
        "AND a.status = 'published' AND a.review_status = 'approved' "
        "AND d.current_version_id = c.document_version_id",
        (scope.tenant_id, scope.scene_id, scope.knowledge_base_id, *ids),
    )
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        (
            cid, document_id, version_id, chunk_no, kind, heading_path, locator,
            text, content_sha, chunk_meta, file_name, _doc_meta, source, content_type,
        ) = row
        out[str(cid)] = {
            "chunk_id": str(cid),
            "document_id": str(document_id),
            "document_version_id": str(version_id),
            "chunk_no": int(chunk_no or 0),
            "kind": str(kind or "text"),
            "heading_path": str(heading_path or ""),
            "locator": str(locator or ""),
            "text": str(text or ""),
            "content_sha256": str(content_sha or ""),
            "metadata": loads(chunk_meta, {}),
            "file_name": str(file_name or ""),
            "source": str(source or ""),
            "content_type": str(content_type or ""),
        }
    return out


# ---------------------------------------------------------------- 单 KB 检索
def _search_kb_vector(
    db: Any, scope: KnowledgeScope, base: dict[str, Any], query: str,
    candidate_k: int, *, store_cache: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], bool, str, float]:
    started = time.perf_counter()
    try:
        from cangqing_product.runtime.kernel.llm.embeddings import embed_one
        from cangqing_product.runtime.storage.vector import get_vector_store

        store = None
        if store_cache is not None:
            store = store_cache.get("store")
        if store is None:
            store = get_vector_store(db=db, tenant_id=scope.tenant_id)
            if store_cache is not None:
                store_cache["store"] = store
                store_cache["healthy"] = bool(store.healthy())
        if store_cache is not None and not store_cache.get("healthy", True):
            return [], False, "vector_unavailable", (time.perf_counter() - started) * 1000
        collection = _collection_key(base)
        vector = embed_one(query, db=db)
        hits = store.search(collection, vector, top_k=max(1, int(candidate_k)))
    except Exception as exc:  # noqa: BLE001
        return [], False, f"vector_error:{type(exc).__name__}", (time.perf_counter() - started) * 1000
    chunk_ids = []
    raw_scores: dict[str, float] = {}
    for hit in hits:
        payload = hit.get("payload") or {}
        # 作用域二次校验：payload 必须与当前 scope 一致（防御跨域）
        for field, expected in (
            ("tenant_id", scope.tenant_id),
            ("scene_id", scope.scene_id),
            ("knowledge_base_id", scope.knowledge_base_id),
        ):
            value = str(payload.get(field) or "")
            if value and value != expected:
                break
        else:
            cid = str(payload.get("chunk_id") or hit.get("id") or "")
            if cid and cid not in raw_scores:
                chunk_ids.append(cid)
                raw_scores[cid] = float(hit.get("score") or 0.0)
            continue
        continue
    chunks = _load_valid_chunks(db, scope, chunk_ids)
    out: list[dict[str, Any]] = []
    for cid in chunk_ids:
        chunk = chunks.get(cid)
        if chunk is None:
            continue
        chunk = dict(chunk)
        chunk["score"] = round(raw_scores.get(cid, 0.0), 6)
        out.append(chunk)
    return out, True, "", (time.perf_counter() - started) * 1000


def _search_kb_keyword(
    db: Any, scope: KnowledgeScope, query: str, candidate_k: int
) -> tuple[list[dict[str, Any]], bool, str, float]:
    started = time.perf_counter()
    try:
        from cangqing_product.runtime.kernel.knowledge import keyword_index

        if not keyword_index.status(db).get("healthy"):
            return [], False, "fts_unavailable", (time.perf_counter() - started) * 1000
        rows = keyword_index.search(db, scope.fts_collection(), query, top_k=max(1, int(candidate_k)))
    except Exception as exc:  # noqa: BLE001
        return [], False, f"fts_error:{type(exc).__name__}", (time.perf_counter() - started) * 1000
    chunk_ids: list[str] = []
    scores: dict[str, float] = {}
    for row in rows:
        cid = str(row.get("entry_id") or "")
        if cid and cid not in scores:
            chunk_ids.append(cid)
            scores[cid] = float(row.get("score") or 0.0)
    chunks = _load_valid_chunks(db, scope, chunk_ids)
    out: list[dict[str, Any]] = []
    for cid in chunk_ids:
        chunk = chunks.get(cid)
        if chunk is None:
            continue
        chunk = dict(chunk)
        chunk["score"] = round(scores.get(cid, 0.0), 6)
        out.append(chunk)
    return out, True, "", (time.perf_counter() - started) * 1000


def _rrf_merge(
    vector_results: list[dict[str, Any]],
    keyword_results: list[dict[str, Any]],
    limit: int,
    rrf_k: int,
    vector_weight: float = 1.0,
    keyword_weight: float = 1.0,
) -> list[dict[str, Any]]:
    rankings = [
        (vector_results, vector_weight),
        (keyword_results, keyword_weight),
    ]
    scores: dict[str, float] = {}
    best_rank: dict[str, int] = {}
    items: dict[str, dict[str, Any]] = {}
    for ranking, weight in rankings:
        if not ranking or weight <= 0:
            continue
        for rank, item in enumerate(ranking, start=1):
            cid = str(item.get("chunk_id") or "")
            if not cid:
                continue
            items.setdefault(cid, dict(item))
            scores[cid] = scores.get(cid, 0.0) + float(weight) / (float(rrf_k) + rank)
            best_rank[cid] = min(best_rank.get(cid, rank), rank)
    ordered = sorted(scores, key=lambda cid: (-scores[cid], best_rank.get(cid, 10**9)))
    out: list[dict[str, Any]] = []
    for cid in ordered[: max(1, int(limit))]:
        item = items[cid]
        item["score"] = round(scores[cid], 6)
        out.append(item)
    return out


def _apply_citation(
    items: list[dict[str, Any]], scope: KnowledgeScope, config: dict[str, Any]
) -> list[dict[str, Any]]:
    citation = config.get("citation") or {}
    enabled = bool(citation.get("enabled", True))
    include_locator = bool(citation.get("include_locator", True))
    out: list[dict[str, Any]] = []
    for item in items:
        meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        source_meta = meta.get("_source") if isinstance(meta.get("_source"), dict) else {}
        page_start = source_meta.get("page_start")
        page_end = source_meta.get("page_end")
        source = {
            "scene_id": scope.scene_id,
            "knowledge_base_id": scope.knowledge_base_id,
            "document_id": item.get("document_id", ""),
            "document_version_id": item.get("document_version_id", ""),
            "file_name": item.get("file_name", ""),
            "heading_path": item.get("heading_path", "") if enabled else "",
            "chapter_path": str(source_meta.get("chapter_path") or item.get("heading_path", "")),
            "locator": (item.get("locator", "") if include_locator and enabled else None),
            "kind": item.get("kind", "text"),
            "chunk_no": int(item.get("chunk_no") or 0),
            "page_start": int(page_start) if page_start else None,
            "page_end": int(page_end) if page_end else (int(page_start) if page_start else None),
            "content_role": str(source_meta.get("content_role") or ""),
        }
        out.append({
            "chunk_id": item.get("chunk_id", ""),
            "score": float(item.get("score") or 0.0),
            "text": item.get("text", ""),
            "source": source,
            "metadata": item.get("metadata") or {},
        })
    return out


def _maybe_rerank(
    db: Any, query: str, items: list[dict[str, Any]], limit: int,
    config: dict[str, Any], trace: dict[str, Any],
) -> list[dict[str, Any]]:
    rerank_cfg = config.get("rerank") or {}
    if not rerank_cfg.get("enabled") or not items:
        trace["rerank_status"] = "disabled" if not rerank_cfg.get("enabled") else "skipped"
        return items[:limit]
    try:
        from cangqing_product.runtime.kernel.knowledge import reranker
        from cangqing_product.runtime.kernel.knowledge.retrieval import RetrievalSettingsStore

        tenant_cfg = RetrievalSettingsStore(db).rerank_internal()
        api_url = str(rerank_cfg.get("api_url") or tenant_cfg.get("api_url") or "").strip()
        if not api_url:
            trace["rerank_status"] = "fallback"
            return items[:limit]
        result = reranker.rerank(
            query,
            [{"text": item.get("text", ""), "chunk_id": item.get("chunk_id", "")} for item in items],
            limit,
            api_url=api_url,
            api_key=str(tenant_cfg.get("api_key") or ""),
            model=str(rerank_cfg.get("model") or tenant_cfg.get("model") or ""),
            timeout=float(rerank_cfg.get("timeout") or tenant_cfg.get("timeout") or 10),
            trace=trace,
        )
        by_id = {str(item.get("chunk_id")): item for item in items}
        ordered: list[dict[str, Any]] = []
        used: set[str] = set()
        for hit in result:
            cid = str(hit.get("chunk_id") or "")
            original = by_id.get(cid)
            if original is None:
                continue
            copy = dict(original)
            copy["score"] = float(hit.get("score") or copy.get("score") or 0.0)
            ordered.append(copy)
            used.add(cid)
        for item in items:
            if len(ordered) >= limit:
                break
            cid = str(item.get("chunk_id"))
            if cid not in used:
                ordered.append(item)
        return ordered[:limit]
    except Exception:  # noqa: BLE001
        trace["rerank_status"] = "fallback"
        return items[:limit]


def _kb_config(
    db: Any, tenant_id: str, scene: dict[str, Any], base: dict[str, Any],
    filters: Any, top_k: int | None, agent_params: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, list[Any]]]:
    configs = effective_configs(db, tenant_id, scene, base)
    config = dict(configs["retrieval_config"])
    # Agent 单次调用参数只能收窄：top_k / candidate_k 不得突破最终配置
    if agent_params:
        if isinstance(agent_params.get("top_k"), int) and not isinstance(agent_params.get("top_k"), bool):
            config["top_k"] = max(1, min(int(agent_params["top_k"]), int(config["top_k"]), 20))
        if isinstance(agent_params.get("candidate_k"), int) and not isinstance(agent_params.get("candidate_k"), bool):
            config["candidate_k"] = max(
                int(config["top_k"]),
                min(int(agent_params["candidate_k"]), int(config["candidate_k"]), 100),
            )
    if top_k is not None:
        config["top_k"] = max(1, min(int(top_k), int(config.get("top_k") or 8), 20))
    if int(config.get("candidate_k") or 0) < int(config.get("top_k") or 0):
        config["candidate_k"] = int(config["top_k"])
    schema_filters = validate_filters(filters, configs["metadata_schema"])
    return config, configs, configs["versions"], schema_filters


def search_kb(
    db: Any, tenant_id: str, scene_id: str, base_id: str, query: Any, *,
    top_k: int | None = None, filters: Any = None,
    agent_params: dict[str, Any] | None = None,
    store_cache: dict[str, Any] | None = None,
    agent_id: str = "",
) -> dict[str, Any]:
    """单 KB 检索，返回 {results, retrieval_health, retrieval_mode, warnings, trace, config_versions}。"""
    started = time.perf_counter()
    query_text = normalize_query(query)
    scene = require_scene(db, tenant_id, scene_id)
    base = require_base(db, tenant_id, scene_id, base_id)
    if scene["status"] == "archived":
        raise O5Error("KNOWLEDGE_SCENE_INACTIVE", "知识场景已归档", 409)
    if base["status"] != "active":
        raise O5Error("KNOWLEDGE_BASE_INACTIVE", "知识库未启用", 409)
    mismatch, kb_profile = _embedding_mismatch(db, base)
    if mismatch:
        raise O5Error(
            "KNOWLEDGE_EMBEDDING_MISMATCH",
            "知识库索引与当前 Embedding 模型不一致，请先重建索引后再检索",
            409,
            {"indexed_embedding_profile": kb_profile},
        )
    scope = KnowledgeScope(tenant_id, scene_id, base_id)
    config, _configs, versions, scope_filters = _kb_config(
        db, tenant_id, scene, base, filters, top_k, agent_params=agent_params
    )
    mode = str(config.get("mode") or "hybrid")
    top_k_value = max(1, min(int(config.get("top_k") or 8), 20))
    candidate_k = max(top_k_value, min(int(config.get("candidate_k") or 30), 100))
    trace: dict[str, Any] = {
        "knowledge_base_id": base_id,
        "mode": mode,
        "top_k": top_k_value,
        "candidate_k": candidate_k,
        "config_versions": versions,
    }
    warnings: list[str] = []
    vector_results: list[dict[str, Any]] = []
    keyword_results: list[dict[str, Any]] = []
    vector_ok = False
    fts_ok = False
    vector_ms = 0.0
    keyword_ms = 0.0
    vector_reason = ""
    keyword_reason = ""
    if mode in ("hybrid", "vector"):
        vector_results, vector_ok, vector_reason, vector_ms = _search_kb_vector(
            db, scope, base, query_text, candidate_k, store_cache=store_cache,
        )
    else:
        vector_ok = False
    if mode in ("hybrid", "keyword"):
        keyword_results, fts_ok, keyword_reason, keyword_ms = _search_kb_keyword(
            db, scope, query_text, candidate_k,
        )
    else:
        fts_ok = False
    if scope_filters:
        vector_results = [n for n in vector_results if _hit_matches_filters(n.get("metadata") or {}, scope_filters)]
        keyword_results = [n for n in keyword_results if _hit_matches_filters(n.get("metadata") or {}, scope_filters)]
    # WP13：标准知识可见性过滤（未发布/未生效/scope 不匹配的标准文档不进入检索结果）
    standard_hidden = 0
    candidate_doc_ids = sorted({
        str(n.get("document_id") or "")
        for n in (*vector_results, *keyword_results)
        if str(n.get("document_id") or "")
    })
    if candidate_doc_ids:
        try:
            from cangqing_product import knowledge_standards as standards_mod

            visibility = standards_mod.document_standard_visibility(
                db, tenant_id, scene_id, candidate_doc_ids,
                employee_id=agent_id or "", knowledge_base_id=base_id,
            )
            before_count = len(vector_results) + len(keyword_results)
            vector_results = [
                n for n in vector_results
                if visibility.get(str(n.get("document_id") or ""), True)
            ]
            keyword_results = [
                n for n in keyword_results
                if visibility.get(str(n.get("document_id") or ""), True)
            ]
            standard_hidden = before_count - len(vector_results) - len(keyword_results)
        except Exception:  # noqa: BLE001 - 过滤失败不改变既有检索行为
            standard_hidden = 0
    trace["standard_hidden"] = standard_hidden
    trace.update({
        "vector_ok": vector_ok,
        "fts_ok": fts_ok,
        "vector_reason": vector_reason,
        "keyword_reason": keyword_reason,
        "vector_hits": len(vector_results),
        "keyword_hits": len(keyword_results),
        "vector_ms": round(vector_ms, 2),
        "keyword_ms": round(keyword_ms, 2),
    })
    if mode == "vector":
        if not vector_ok:
            health = "unavailable"
            mode_out = "unavailable"
            vector_reason = vector_reason or "vector_unavailable"
        else:
            health = "healthy"
            mode_out = "vector_only"
    elif mode == "keyword":
        if not fts_ok:
            health = "unavailable"
            mode_out = "unavailable"
            keyword_reason = keyword_reason or "fts_unavailable"
        else:
            health = "healthy"
            mode_out = "keyword_only"
    else:  # hybrid
        if vector_ok and fts_ok:
            health = "healthy"
            mode_out = "hybrid"
        elif vector_ok and not fts_ok:
            health = "degraded"
            mode_out = "vector_only"
            warnings.append("KNOWLEDGE_RETRIEVAL_DEGRADED")
        elif not vector_ok and fts_ok:
            # 配置为 hybrid 时未显式允许关键词单路 -> 不可用（不得伪报 hybrid）
            health = "unavailable"
            mode_out = "unavailable"
            vector_reason = vector_reason or "vector_unavailable"
        else:
            health = "unavailable"
            mode_out = "unavailable"
    if health == "unavailable":
        raise O5Error(
            "KNOWLEDGE_INDEX_UNAVAILABLE",
            "知识索引不可用",
            503,
            {
                "retrieval_health": health,
                "reason": vector_reason or keyword_reason or "index_unavailable",
                "vector_available": bool(vector_ok),
                "fts_available": bool(fts_ok),
            },
        )
    if mode_out == "vector_only" and mode == "hybrid":
        items = list(vector_results)
    elif mode_out == "keyword_only":
        items = list(keyword_results)
    elif mode_out == "hybrid":
        items = _rrf_merge(
            vector_results,
            keyword_results,
            max(candidate_k, top_k_value),
            int(config.get("rrf_k") or 60),
            float(config.get("vector_weight") or 1.0),
            float(config.get("keyword_weight") or 1.0),
        )
    else:
        items = list(vector_results)
    items = _maybe_rerank(db, query_text, items, top_k_value, config, trace)
    if trace.get("rerank_status") == "applied" and mode_out == "hybrid":
        mode_out = "hybrid_rerank"
    results = _apply_citation(items[:top_k_value], scope, config)
    trace.update({
        "retrieval_health": health,
        "retrieval_mode": mode_out,
        "returned": len(results),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
    })
    return {
        "results": results,
        "retrieval_health": health,
        "retrieval_mode": mode_out,
        "reason": keyword_reason if health == "degraded" else "",
        "warnings": warnings,
        "trace": trace,
        "config_versions": versions,
        "effective_config": config,
    }


# ---------------------------------------------------------------- 多 KB 检索测试
def test_retrieval(
    db: Any, tenant_id: str, scene_id: str, query: Any, *,
    knowledge_base_ids: list[str] | None = None, top_k: int | None = None,
    filters: Any = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    query_text = normalize_query(query)
    scene = require_scene(db, tenant_id, scene_id)
    if scene["status"] == "archived":
        raise O5Error("KNOWLEDGE_SCENE_INACTIVE", "知识场景已归档", 409)
    requested = [str(x).strip() for x in (knowledge_base_ids or []) if str(x).strip()]
    bases_rows = db.query(
        "SELECT id FROM knowledge_base WHERE tenant_id = ? AND scene_id = ? AND status = 'active' "
        "ORDER BY created_at ASC, id ASC",
        (tenant_id, scene_id),
    )
    active_ids = [str(r[0]) for r in bases_rows]
    if requested:
        missing = [bid for bid in requested if bid not in active_ids]
        if missing:
            raise O5Error(
                "KNOWLEDGE_BASE_INACTIVE",
                "检索测试的 KB 不属于该场景或未启用",
                409,
                {"knowledge_base_ids": missing},
            )
        kb_ids = requested
    else:
        kb_ids = active_ids
    if not kb_ids:
        return {
            "results": [],
            "retrieval_health": "unavailable",
            "retrieval_mode": "unavailable",
            "reason": "no_active_base",
            "warnings": [],
            "trace": {"elapsed_ms": round((time.perf_counter() - started) * 1000, 2)},
            "config_versions": {},
        }
    per_kb: list[dict[str, Any]] = []
    store_cache: dict[str, Any] = {}
    all_candidates: list[dict[str, Any]] = []
    worst = "healthy"
    modes: list[str] = []
    warnings: list[str] = []
    reason = ""
    limit = max(1, min(int(top_k or 8), 20))
    for bid in kb_ids:
        kb_started = time.perf_counter()
        try:
            result = search_kb(
                db, tenant_id, scene_id, bid, query_text,
                top_k=limit, filters=filters, store_cache=store_cache,
            )
        except O5Error as exc:
            if exc.code == "KNOWLEDGE_INDEX_UNAVAILABLE":
                per_kb.append({
                    "knowledge_base_id": bid,
                    "retrieval_health": "unavailable",
                    "retrieval_mode": "unavailable",
                    "results": [],
                    "trace": {
                        "error": exc.code,
                        "details": exc.details,
                        "elapsed_ms": round((time.perf_counter() - kb_started) * 1000, 2),
                    },
                })
                worst = "unavailable"
                reason = str((exc.details or {}).get("reason") or "index_unavailable")
                continue
            raise
        health = result["retrieval_health"]
        if health == "unavailable":
            worst = "unavailable"
        elif health == "degraded" and worst != "unavailable":
            worst = "degraded"
        modes.append(str(result["retrieval_mode"]))
        warnings.extend(result.get("warnings") or [])
        if health == "degraded" and not reason:
            reason = str(result.get("reason") or "")
        if health != "unavailable":
            for item in result["results"]:
                candidate = dict(item)
                candidate["_kb_id"] = bid
                all_candidates.append(candidate)
        per_kb.append({
            "knowledge_base_id": bid,
            "retrieval_health": health,
            "retrieval_mode": result["retrieval_mode"],
            "results": result["results"],
            "trace": result["trace"],
            "config_versions": result.get("config_versions") or {},
        })
    # 跨 KB RRF 合并（按每 KB 内名次融合，按 chunk_id 去重）
    fused_scores: dict[str, float] = {}
    best_items: dict[str, dict[str, Any]] = {}
    rrf_k = 60
    for kb_block in per_kb:
        for rank, item in enumerate(kb_block.get("results") or [], start=1):
            cid = str(item.get("chunk_id") or "")
            if not cid:
                continue
            best_items.setdefault(cid, item)
            fused_scores[cid] = fused_scores.get(cid, 0.0) + 1.0 / (rrf_k + rank)
    ranked = sorted(fused_scores, key=lambda cid: -fused_scores[cid])[:limit]
    merged: list[dict[str, Any]] = []
    for cid in ranked:
        item = dict(best_items[cid])
        item["score"] = round(fused_scores[cid], 6)
        merged.append(item)
    if all(v == "unavailable" for v in ([b["retrieval_health"] for b in per_kb] or ["unavailable"])):
        overall = "unavailable"
    elif worst == "unavailable":
        overall = "healthy" if any(b["retrieval_health"] == "healthy" for b in per_kb) else ("degraded" if any(b["retrieval_health"] == "degraded" for b in per_kb) else "unavailable")
    else:
        overall = worst
    mode_out = "hybrid" if overall == "healthy" and any(m == "hybrid" for m in modes) else (
        "vector_only" if overall == "degraded" else ("unavailable" if overall == "unavailable" else (modes[0] if modes else "hybrid"))
    )
    return {
        "results": merged,
        "retrieval_health": overall,
        "retrieval_mode": mode_out,
        "reason": reason,
        "warnings": sorted(set(warnings)),
        "per_kb": per_kb,
        "trace": {
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            "kb_count": len(kb_ids),
            "per_kb": [b.get("trace") for b in per_kb],
        },
        "config_versions": {
            "scene_retrieval_config": scene["retrieval_config_version"],
            "metadata_schema": scene["metadata_schema_version"],
        },
    }


# ---------------------------------------------------------------- Agent 访问模式
ACCESS_MODES = ("legacy", "scene", "hybrid")


def get_employee_access_mode(db: Any, tenant_id: str, employee_id: str) -> str:
    rows = db.query(
        "SELECT config FROM employee WHERE id = ? AND tenant_id = ? LIMIT 1",
        (employee_id, tenant_id),
    )
    if not rows:
        return "legacy"
    config = loads(rows[0][0], {})
    if not isinstance(config, dict):
        return "legacy"
    value = config.get("knowledge_access_mode")
    if value is None and isinstance(config.get("settings"), dict):
        value = config["settings"].get("knowledge_access_mode")
    mode = str(value or "legacy").strip().lower()
    return mode if mode in ACCESS_MODES else "legacy"


def set_employee_access_mode(
    db: Any, tenant_id: str, employee_id: str, mode: str
) -> dict[str, Any]:
    mode_value = str(mode or "").strip().lower()
    if mode_value not in ACCESS_MODES:
        raise O5Error(
            "KNOWLEDGE_INVALID_INPUT",
            f"knowledge_access_mode 仅支持 {'/'.join(ACCESS_MODES)}",
            422,
        )
    rows = db.query(
        "SELECT id, config FROM employee WHERE id = ? AND tenant_id = ? LIMIT 1",
        (employee_id, tenant_id),
    )
    if not rows:
        raise O5Error("KNOWLEDGE_AGENT_NOT_IN_TENANT", "Agent 不属于当前租户", 403)
    config = rows[0][1]
    if isinstance(config, str):
        parsed = loads(config, {})
    elif isinstance(config, dict):
        parsed = dict(config)
    else:
        parsed = {}
    if not isinstance(parsed, dict):
        parsed = {}
    before = get_employee_access_mode(db, tenant_id, employee_id)
    parsed["knowledge_access_mode"] = mode_value
    payload = json.dumps(parsed, ensure_ascii=False, default=str)
    db.execute(
        "UPDATE employee SET config = ?, updated_at = ? WHERE id = ? AND tenant_id = ?",
        (payload, _now(), employee_id, tenant_id),
    )
    return {"employee_id": employee_id, "before": before, "knowledge_access_mode": mode_value}


def _binding_kb_filter(profile: dict[str, Any]) -> list[str]:
    value = profile.get("knowledge_base_ids")
    if isinstance(value, list):
        return [str(item) for item in value if str(item)]
    return []


def resolve_agent_scopes(
    db: Any, tenant_id: str, employee_id: str
) -> list[dict[str, Any]]:
    """解析 Agent 当前有效的 O5 授权范围（身份绑定，不绑定版本）。"""
    # 绑定表本身不含 knowledge_base_id（场景级授权），按场景展开 active KB
    rows = db.query(
        "SELECT b.id, b.scene_id, b.retrieval_profile "
        "FROM knowledge_scene_agent_binding b "
        "JOIN knowledge_scene s ON s.id = b.scene_id AND s.tenant_id = b.tenant_id "
        "WHERE b.tenant_id = ? AND b.employee_id = ? AND b.status = 'active' "
        "AND s.status = 'active' "
        "ORDER BY b.created_at ASC, b.id ASC",
        (tenant_id, employee_id),
    )
    scopes: list[dict[str, Any]] = []
    for binding_id, scene_id, raw_profile in rows:
        profile = loads(raw_profile, {})
        if not isinstance(profile, dict):
            profile = {}
        allowed_ids = _binding_kb_filter(profile)
        base_rows = db.query(
            "SELECT id FROM knowledge_base WHERE tenant_id = ? AND scene_id = ? AND status = 'active' "
            "ORDER BY created_at ASC, id ASC",
            (tenant_id, str(scene_id)),
        )
        for (base_id,) in base_rows:
            bid = str(base_id)
            if allowed_ids and bid not in allowed_ids:
                continue
            scopes.append({
                "scope": KnowledgeScope(tenant_id, str(scene_id), bid),
                "binding_id": str(binding_id),
                "scene_id": str(scene_id),
                "knowledge_base_id": bid,
                "retrieval_profile": profile,
            })
    return scopes


def _legacy_search(
    db: Any, tenant_id: str, employee_id: str, query: str, top_k: int,
    trace: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

    store = KnowledgeStore(db, tenant_id=tenant_id)
    return store.search(employee_id, query, top_k=top_k, trace=trace)


def _scene_search_for_agent(
    db: Any, tenant_id: str, employee_id: str, query: str, top_k: int,
    filters: Any, trace: dict[str, Any],
) -> list[dict[str, Any]]:
    bindings = resolve_agent_scopes(db, tenant_id, employee_id)
    if not bindings:
        trace["code"] = "KNOWLEDGE_SCENE_NOT_BOUND"
        trace["scene_ids"] = []
        trace["knowledge_base_ids"] = []
        return []
    scene_ids = sorted({b["scene_id"] for b in bindings})
    kb_ids = sorted({b["knowledge_base_id"] for b in bindings})
    trace["scene_ids"] = scene_ids
    trace["knowledge_base_ids"] = kb_ids
    all_results: list[dict[str, Any]] = []
    per_kb_traces: list[dict[str, Any]] = []
    warnings: list[str] = []
    store_cache: dict[str, Any] = {}
    limit = max(1, min(int(top_k or 5), 20))
    # 多场景检索：按场景配置分别检索后跨 KB RRF 融合（每 KB 候选不超过 20）
    for binding in bindings:
        scope: KnowledgeScope = binding["scope"]
        try:
            result = search_kb(
                db, tenant_id, scope.scene_id, scope.knowledge_base_id, query,
                top_k=limit, filters=filters,
                agent_params=binding.get("retrieval_profile") or {},
                store_cache=store_cache,
                agent_id=employee_id,
            )
        except O5Error as exc:
            if exc.code == "KNOWLEDGE_INDEX_UNAVAILABLE":
                per_kb_traces.append({
                    "scene_id": scope.scene_id,
                    "knowledge_base_id": scope.knowledge_base_id,
                    "error": exc.code,
                    "details": exc.details,
                })
                warnings.append("KNOWLEDGE_INDEX_UNAVAILABLE")
                continue
            raise
        warnings.extend(result.get("warnings") or [])
        per_kb_traces.append(result["trace"])
        for item in result["results"]:
            entry = dict(item)
            entry["access_mode"] = "scene"
            all_results.append(entry)
    # 跨 KB RRF 去重融合
    fused_scores: dict[str, float] = {}
    best_items: dict[str, dict[str, Any]] = {}
    for item in all_results:
        cid = str(item.get("chunk_id") or "")
        if not cid:
            continue
        key = f"{item.get('source', {}).get('knowledge_base_id', '')}:{cid}"
        best_items.setdefault(key, item)
        # 简单按出现次序+来源分给分，避免跨 KB 原始分数不可比
        fused_scores.setdefault(key, 0.0)
    if fused_scores:
        # 重新按每个 KB 的结果顺序计算名次 RRF
        by_kb: dict[str, list[dict[str, Any]]] = {}
        for item in all_results:
            kb = str(item.get("source", {}).get("knowledge_base_id") or "")
            by_kb.setdefault(kb, []).append(item)
        fused_scores = {}
        best_items = {}
        for kb, items in by_kb.items():
            for rank, item in enumerate(items, start=1):
                cid = str(item.get("chunk_id") or "")
                key = f"{kb}:{cid}"
                best_items[key] = item
                fused_scores[key] = fused_scores.get(key, 0.0) + 1.0 / (60 + rank)
    ranked_keys = sorted(fused_scores, key=lambda k: -fused_scores[k])[:limit]
    merged: list[dict[str, Any]] = []
    for key in ranked_keys:
        item = dict(best_items[key])
        item["score"] = round(fused_scores[key], 6)
        merged.append(item)
    trace["per_kb"] = per_kb_traces
    trace["retrieval_health"] = "degraded" if warnings else "healthy"
    trace["warnings"] = sorted(set(warnings))
    trace["retrieval_mode"] = "vector_only" if "KNOWLEDGE_RETRIEVAL_DEGRADED" in warnings else "hybrid"
    return merged


def search_for_agent(
    db: Any, tenant_id: str, employee_id: str, query: Any, *,
    top_k: int = 5, filters: Any = None, trace: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Agent 检索入口：按 knowledge_access_mode 分派，禁止隐式回退。"""
    query_text = normalize_query(query)
    limit = max(1, min(int(top_k or 5), 20))
    trace = trace if trace is not None else {}
    mode = get_employee_access_mode(db, tenant_id, employee_id)
    trace["access_mode"] = mode
    if mode == "legacy":
        legacy_trace: dict[str, Any] = {}
        try:
            results = _legacy_search(db, tenant_id, employee_id, query_text, limit, legacy_trace)
            trace["legacy"] = legacy_trace
            return results
        except Exception as exc:  # noqa: BLE001
            trace["legacy"] = {"error": f"{type(exc).__name__}: {exc}"}
            raise
    if mode == "scene":
        return _scene_search_for_agent(db, tenant_id, employee_id, query_text, limit, filters, trace)
    # hybrid：显式两路，分别记录，不因单路失败/空结果隐式降级
    legacy_results: list[dict[str, Any]] = []
    legacy_trace: dict[str, Any] = {}
    legacy_error = ""
    try:
        legacy_results = _legacy_search(db, tenant_id, employee_id, query_text, limit, legacy_trace)
    except Exception as exc:  # noqa: BLE001
        legacy_error = f"{type(exc).__name__}: {exc}"
    scene_trace: dict[str, Any] = {}
    scene_results: list[dict[str, Any]] = []
    scene_error = ""
    try:
        scene_results = _scene_search_for_agent(db, tenant_id, employee_id, query_text, limit, filters, scene_trace)
    except O5Error as exc:
        scene_error = exc.code
    except Exception as exc:  # noqa: BLE001
        scene_error = f"{type(exc).__name__}: {exc}"
    trace["legacy"] = {**legacy_trace, **({"error": legacy_error} if legacy_error else {})}
    trace["scene"] = {**scene_trace, **({"error": scene_error} if scene_error else {})}
    trace["legacy_error"] = legacy_error
    trace["scene_error"] = scene_error
    # 显式融合：两路按名次 RRF，保留来源标记与失败状态
    merged_scores: dict[str, float] = {}
    items: dict[str, dict[str, Any]] = {}
    for path, results in (("legacy", legacy_results), ("scene", scene_results)):
        for rank, item in enumerate(results, start=1):
            key = (
                f"scene:{item.get('source', {}).get('knowledge_base_id', '')}:{item.get('chunk_id')}"
                if path == "scene"
                else f"legacy:{item.get('doc_id') or item.get('id')}:{item.get('chunk')}"
            )
            entry = dict(item)
            entry.setdefault("access_path", path)
            items.setdefault(key, entry)
            merged_scores[key] = merged_scores.get(key, 0.0) + 1.0 / (60 + rank)
    ordered = sorted(merged_scores, key=lambda k: -merged_scores[k])[:limit]
    out = []
    for key in ordered:
        item = dict(items[key])
        item["score"] = round(merged_scores[key], 6)
        out.append(item)
    return out


# ---------------------------------------------------------------- Agent 切片读取（scene/hybrid）
def read_agent_chunks(
    db: Any, tenant_id: str, employee_id: str, *,
    doc_id: str = "", file: str = "", start: int = 0, limit: int = 3,
    max_chars: int = 4000,
) -> dict[str, Any]:
    mode = get_employee_access_mode(db, tenant_id, employee_id)
    if mode == "legacy":
        from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

        return KnowledgeStore(db, tenant_id=tenant_id).read_chunks(
            employee_id, doc_id=doc_id, file=file, start=start, limit=limit, max_chars=max_chars,
        )
    doc = None
    bindings = resolve_agent_scopes(db, tenant_id, employee_id)
    if not bindings:
        return {"error": "KNOWLEDGE_SCENE_NOT_BOUND", "code": "KNOWLEDGE_SCENE_NOT_BOUND"}
    scope_pairs = [(b["scope"].scene_id, b["scope"].knowledge_base_id) for b in bindings]
    for scene_id, base_id in scope_pairs:
        if doc_id:
            rows = db.query(
                "SELECT d.id, d.file_name, d.scene_id, d.knowledge_base_id, d.current_version_id, d.metadata "
                "FROM knowledge_scene_document d "
                "JOIN knowledge_document_version v ON v.id = d.current_version_id AND v.tenant_id = d.tenant_id "
                "JOIN knowledge_asset a ON a.id = d.asset_id AND a.tenant_id = d.tenant_id "
                "AND a.scene_id = d.scene_id AND a.knowledge_base_id = d.knowledge_base_id "
                "WHERE d.tenant_id = ? AND d.scene_id = ? AND d.knowledge_base_id = ? "
                "AND d.id = ? AND d.deleted_at IS NULL AND v.status = 'ready' "
                "AND a.status = 'published' AND a.review_status = 'approved' "
                "AND d.current_version_id IS NOT NULL LIMIT 1",
                (tenant_id, scene_id, base_id, doc_id),
            )
        else:
            rows = db.query(
                "SELECT d.id, d.file_name, d.scene_id, d.knowledge_base_id, d.current_version_id, d.metadata "
                "FROM knowledge_scene_document d "
                "JOIN knowledge_document_version v ON v.id = d.current_version_id AND v.tenant_id = d.tenant_id "
                "JOIN knowledge_asset a ON a.id = d.asset_id AND a.tenant_id = d.tenant_id "
                "AND a.scene_id = d.scene_id AND a.knowledge_base_id = d.knowledge_base_id "
                "WHERE d.tenant_id = ? AND d.scene_id = ? AND d.knowledge_base_id = ? "
                "AND d.file_name = ? AND d.deleted_at IS NULL AND v.status = 'ready' "
                "AND a.status = 'published' AND a.review_status = 'approved' "
                "AND d.current_version_id IS NOT NULL ORDER BY d.updated_at DESC LIMIT 1",
                (tenant_id, scene_id, base_id, file),
            )
        if rows:
            r = rows[0]
            doc = {
                "id": str(r[0]),
                "file_name": str(r[1] or ""),
                "scene_id": str(r[2]),
                "knowledge_base_id": str(r[3]),
                "version_id": str(r[4]),
                "metadata": loads(r[5], {}),
            }
            break
    if doc is None:
        if mode == "hybrid" and (doc_id or file):
            from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

            return KnowledgeStore(db, tenant_id=tenant_id).read_chunks(
                employee_id, doc_id=doc_id, file=file, start=start, limit=limit, max_chars=max_chars,
            )
        return {"error": "文档不存在、未授权或尚未完成入库"}
    # WP13：未发布/未生效标准绑定的文档不允许 Agent 读取
    try:
        from cangqing_product import knowledge_standards as standards_mod

        visibility = standards_mod.document_standard_visibility(
            db, tenant_id, doc["scene_id"], [doc["id"]],
            employee_id=employee_id, knowledge_base_id=doc["knowledge_base_id"],
        )
        if not visibility.get(doc["id"], True):
            return {
                "error": "KNOWLEDGE_STANDARD_UNAVAILABLE",
                "code": "KNOWLEDGE_STANDARD_UNAVAILABLE",
                "message": "该文档关联的标准知识未发布或未生效，暂不可读取",
            }
    except Exception:  # noqa: BLE001 - 可见性判断异常时保持原行为
        pass
    rows = db.query(
        "SELECT id, chunk_no, kind, heading_path, locator, text, char_start, char_end, metadata "
        "FROM knowledge_scene_chunk "
        "WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ? "
        "AND document_version_id = ? ORDER BY chunk_no ASC",
        (tenant_id, doc["scene_id"], doc["knowledge_base_id"], doc["version_id"]),
    )
    total = len(rows)
    if total == 0:
        return {
            "error": "该文档尚未切片，请先重试加工或重建索引",
            "doc_id": doc["id"],
            "file": doc["file_name"],
        }
    chunks = [
        {
            "ordinal": int(r[1] or 0),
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
    start_idx = max(0, int(start))
    max_count = max(1, min(int(limit or 3), 8))
    picked: list[dict[str, Any]] = []
    used = 0
    for chunk in chunks[start_idx:]:
        if picked and (len(picked) >= max_count or used + len(chunk["text"]) > max_chars):
            break
        picked.append(chunk)
        used += len(chunk["text"])
        if len(picked) >= max_count:
            break
    next_ordinal = start_idx + len(picked)
    return {
        "doc_id": doc["id"],
        "file": doc["file_name"],
        "chunks": [
            {k: item[k] for k in ("ordinal", "chunk_no", "kind", "heading_path", "locator", "text")}
            for item in picked
        ],
        "text": "\n\n".join(item["text"] for item in picked),
        "next_chunk": next_ordinal if next_ordinal < total else None,
        "total_chunks": total,
        "source": {
            "scene_id": doc["scene_id"],
            "knowledge_base_id": doc["knowledge_base_id"],
            "document_id": doc["id"],
            "document_version_id": doc["version_id"],
            "file_name": doc["file_name"],
        },
        "access_mode": mode,
    }


__all__ = [
    "ACCESS_MODES",
    "compute_base_health",
    "compute_scene_health",
    "get_employee_access_mode",
    "normalize_query",
    "read_agent_chunks",
    "resolve_agent_scopes",
    "search_for_agent",
    "search_kb",
    "set_employee_access_mode",
    "test_retrieval",
    "validate_filters",
]
