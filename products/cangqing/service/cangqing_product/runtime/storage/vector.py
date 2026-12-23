"""向量检索兼容层：Chroma 默认 / Qdrant 可选 / 内存降级。

docs/86：知识库向量库默认切换为 Chroma（``ChromaVectorStore``，
PersistentClient + HNSW cosine，按逻辑 collection 隔离）；Qdrant 保留为可选
（``CQ_QDRANT_URL`` 或控制台配置）；数据库持久化实现（``DatabaseVectorStore``）
保留为历史代码/兼容测试，不再作为默认主链路。

    store = get_vector_store()          # 默认 Chroma，可切 Qdrant
    store.upsert(collection, ids, vectors, payloads)
    hits = store.search(collection, q_vec, top_k)

恢复路径：安装 qdrant 并设 CQ_QDRANT_URL=http://localhost:6333 即切回 Qdrant
实现，上层零改动。
"""

from __future__ import annotations

import json
import os
import uuid
from typing import Any, Protocol

from cangqing_product.runtime.storage.chroma_store import ChromaVectorStore

try:  # numpy 可用则用向量化计算；不可用则纯 python 回退
    import numpy as _np
except ImportError:  # pragma: no cover
    _np = None


class VectorStore(Protocol):
    """资料库向量检索端口（上层唯一依赖，实现可替换）。"""

    backend: str

    def upsert(
        self, collection: str, ids: list[str], vectors: list[list[float]], payloads: list[dict[str, Any]]
    ) -> int:
        ...

    def search(
        self, collection: str, query_vector: list[float], top_k: int = 5
    ) -> list[dict[str, Any]]:
        ...

    def healthy(self) -> bool:
        ...

    def delete_collection(self, collection: str) -> None:
        """重建知识库时清空该员工 collection。"""
        ...

    def delete_ids(self, collection: str, ids: list[str]) -> None:
        """删除指定向量点（删除文档/覆盖入库时清理孤儿向量）。"""
        ...


class InMemoryVectorStore:
    """降级实现：进程内余弦相似度检索（无持久化，重启即空）。"""

    backend = "in-memory"

    def __init__(self) -> None:
        self._collections: dict[str, dict[str, dict[str, Any]]] = {}

    def upsert(
        self, collection: str, ids: list[str], vectors: list[list[float]], payloads: list[dict[str, Any]]
    ) -> int:
        bucket = self._collections.setdefault(collection, {})
        for id_, vec, payload in zip(ids, vectors, payloads):
            if _np is not None:
                arr = _np.asarray(vec, dtype="float64")
                norm = float(_np.linalg.norm(arr))
                bucket[id_] = {
                    "vector": arr / norm if norm > 0 else arr,
                    "payload": payload,
                }
            else:  # pragma: no cover
                bucket[id_] = {"vector": list(vec), "payload": payload}
        return len(ids)

    def search(
        self, collection: str, query_vector: list[float], top_k: int = 5
    ) -> list[dict[str, Any]]:
        bucket = self._collections.get(collection, {})
        if not bucket:
            return []
        if _np is not None:
            q = _np.asarray(query_vector, dtype="float64")
            qn = _np.linalg.norm(q)
            q = q / qn if qn > 0 else q
            scored = [
                (float(_np.dot(q, rec["vector"])), id_, rec["payload"])
                for id_, rec in bucket.items()
            ]
        else:  # pragma: no cover
            def _cos(a: list[float], b: list[float]) -> float:
                dot = sum(x * y for x, y in zip(a, b))
                na = sum(x * x for x in a) ** 0.5 or 1.0
                nb = sum(y * y for y in b) ** 0.5 or 1.0
                return dot / (na * nb)

            scored = [
                (_cos(query_vector, rec["vector"]), id_, rec["payload"])
                for id_, rec in bucket.items()
            ]
        scored.sort(key=lambda t: t[0], reverse=True)
        return [
            {"id": id_, "score": score, "payload": payload}
            for score, id_, payload in scored[:top_k]
        ]

    def healthy(self) -> bool:
        return True  # 进程内实现无外部依赖

    def delete_collection(self, collection: str) -> None:
        self._collections.pop(collection, None)

    def delete_ids(self, collection: str, ids: list[str]) -> None:
        bucket = self._collections.get(collection)
        if not bucket:
            return
        for id_ in ids:
            bucket.pop(str(id_), None)


class DatabaseVectorStore:
    """内置轻量向量库：向量持久化在 ``knowledge_vector`` 表，暴力余弦检索。

    默认实现，零外部依赖、重启不丢；适合单机/小资料库。大规模检索可在
    控制台切换到 Qdrant（接口不变）。维度不同的旧向量（例如切换嵌入模型
    前写入）会被跳过，需重建索引。
    """

    backend = "local"

    def __init__(self, db, tenant_id: str | None = None) -> None:
        self.db = db
        from cangqing_product.runtime.storage.tenant import resolve_tenant_id

        self.tenant_id = resolve_tenant_id(tenant_id, db)

    def upsert(
        self, collection: str, ids: list[str], vectors: list[list[float]], payloads: list[dict[str, Any]]
    ) -> int:
        if not ids:
            return 0
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).isoformat()
        rows: list[tuple] = []
        for id_, vec, payload in zip(ids, vectors, payloads):
            norm = _norm(vec)
            body = [round(v / norm, 8) for v in vec] if norm > 0 else list(vec)
            data = dict(payload or {})
            data.setdefault("tenant_id", self.tenant_id)
            rows.append((
                collection,
                str(id_),
                json.dumps(body),
                json.dumps(data, ensure_ascii=False),
                now,
                self.tenant_id,
            ))
        self.db.executemany(
            "INSERT INTO knowledge_vector "
            "(collection, id, vector, payload, updated_at, tenant_id) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(tenant_id, collection, id) DO UPDATE SET "
            "vector=excluded.vector, payload=excluded.payload, updated_at=excluded.updated_at",
            rows,
        )
        return len(ids)

    def search(
        self, collection: str, query_vector: list[float], top_k: int = 5
    ) -> list[dict[str, Any]]:
        try:
            rows = self.db.query(
                "SELECT id, vector, payload FROM knowledge_vector "
                "WHERE collection = ? AND tenant_id = ?",
                (collection, self.tenant_id),
            )
        except Exception:  # noqa: BLE001 - 表未初始化/服务抖动按空结果
            return []
        qnorm = _norm(query_vector) or 1.0
        scored: list[tuple[float, str, dict[str, Any]]] = []
        for id_, raw_vec, raw_payload in rows:
            try:
                vec = json.loads(raw_vec)
                if len(vec) != len(query_vector):
                    continue  # 嵌入模型已切换，旧维度向量跳过
                dot = sum(a * b for a, b in zip(vec, query_vector))
                score = dot / qnorm  # 入库时已归一化
                payload = json.loads(raw_payload) if raw_payload else {}
            except Exception:  # noqa: BLE001 - 单条损坏不影响其他命中
                continue
            scored.append((score, str(id_), payload if isinstance(payload, dict) else {}))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [
            {"id": id_, "score": score, "payload": payload}
            for score, id_, payload in scored[:top_k]
        ]

    def healthy(self) -> bool:
        try:
            self.db.query("SELECT 1 FROM knowledge_vector LIMIT 1")
            return True
        except Exception:  # noqa: BLE001 - 未迁移时降级为不可用
            return False

    def delete_collection(self, collection: str) -> None:
        try:
            self.db.execute(
                "DELETE FROM knowledge_vector WHERE collection = ? AND tenant_id = ?",
                (collection, self.tenant_id),
            )
        except Exception:  # noqa: BLE001 - 表未初始化时不阻断调用方
            return

    def delete_ids(self, collection: str, ids: list[str]) -> None:
        items = [str(item) for item in ids if str(item)]
        if not items:
            return
        # SQLite 变量数有上限，分批删除
        for start in range(0, len(items), 400):
            batch = items[start:start + 400]
            placeholders = ",".join("?" for _ in batch)
            try:
                self.db.execute(
                    "DELETE FROM knowledge_vector WHERE tenant_id = ? AND collection = ? "
                    f"AND id IN ({placeholders})",
                    (self.tenant_id, collection, *batch),
                )
            except Exception:  # noqa: BLE001 - 清理失败不阻断主流程
                return


def _norm(vec: list[float]) -> float:
    return float(sum(float(v) * float(v) for v in vec) ** 0.5)


class QdrantVectorStore:  # pragma: no cover - docs/10 真实环境验证
    """Qdrant 实现（REST/httpx，不依赖 qdrant-client/grpcio）。

    设计取舍：私有化内网/离线镜像不需要拖入 grpcio 等大依赖；Qdrant HTTP API
    稳定且足够 M1 使用。适配点：
    - 首次 upsert 自动建 collection（COSINE，维度取自向量）；
    - Qdrant point id 只接受 UUID/int，业务 id（文件路径）转 UUID5，
      原 id 放 payload ``_cq_id``，检索时还原；
    - collection 不存在时 search 返回空（不报错）。
    """

    backend = "qdrant"

    def __init__(self, url: str | None = None, tenant_id: str | None = None) -> None:
        self.url = (url or os.environ.get("CQ_QDRANT_URL", "http://localhost:6333")).rstrip("/")
        self.timeout = float(os.environ.get("CQ_QDRANT_TIMEOUT", "30"))
        from cangqing_product.runtime.storage.tenant import normalize_tenant_id

        self.tenant_id = normalize_tenant_id(tenant_id)

    # ------------------------------------------------------------- HTTP 基元
    def _call(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        import httpx

        response = httpx.request(
            method,
            f"{self.url}{path}",
            json=payload,
            timeout=self.timeout,
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json() if response.content else {}

    @staticmethod
    def _path(collection: str, suffix: str = "") -> str:
        from urllib.parse import quote

        return f"/collections/{quote(collection, safe='')}{suffix}"

    def _collection_exists(self, collection: str) -> bool:
        try:
            return self._call("GET", self._path(collection)) is not None
        except Exception:  # noqa: BLE001 - 服务未就绪按不存在处理
            return False

    def _ensure_collection(self, collection: str, size: int) -> None:
        if self._collection_exists(collection):
            return
        body = {"vectors": {"size": size, "distance": "Cosine"}}
        try:
            self._call("PUT", self._path(collection), body)
        except Exception:  # noqa: BLE001 - 并发建集合冲突时复查
            if not self._collection_exists(collection):
                raise

    @staticmethod
    def _point_id(value: str) -> str:
        try:
            return str(uuid.UUID(str(value)))
        except ValueError:
            return str(uuid.uuid5(uuid.NAMESPACE_URL, str(value)))

    def _search_filter(self) -> dict[str, Any] | None:
        # default 旧向量没有 payload tenant_id；不能因过滤器把历史知识全部隐藏。
        if self.tenant_id == "default":
            return None
        return {
            "must": [{
                "key": "tenant_id",
                "match": {"value": self.tenant_id},
            }]
        }

    # --------------------------------------------------------------- 写入/检索
    def upsert(
        self, collection: str, ids: list[str], vectors: list[list[float]], payloads: list[dict[str, Any]]
    ) -> int:
        if not ids:
            return 0
        self._ensure_collection(collection, len(vectors[0]))
        points = []
        for id_, vec, payload in zip(ids, vectors, payloads):
            data = dict(payload or {})
            data["_cq_id"] = str(id_)
            data["tenant_id"] = self.tenant_id
            points.append({"id": self._point_id(id_), "vector": vec, "payload": data})
        self._call(
            "PUT",
            self._path(collection, "/points?wait=true"),
            {"points": points},
        )
        return len(points)

    def search(
        self, collection: str, query_vector: list[float], top_k: int = 5
    ) -> list[dict[str, Any]]:
        try:
            body = self._call(
                "POST",
                self._path(collection, "/points/search"),
                {
                    "vector": query_vector,
                    "limit": top_k,
                    "with_payload": True,
                    "filter": self._search_filter(),
                },
            )
        except Exception:  # noqa: BLE001 - collection 不存在/服务抖动按空结果
            return []
        if not body:
            return []
        out: list[dict[str, Any]] = []
        for hit in body.get("result") or []:
            payload = dict(hit.get("payload") or {})
            original = payload.pop("_cq_id", str(hit.get("id", "")))
            out.append(
                {
                    "id": str(original),
                    "score": float(hit.get("score") or 0.0),
                    "payload": payload,
                }
            )
        return out

    def healthy(self) -> bool:
        try:
            return self._call("GET", "/collections") is not None
        except Exception:
            return False

    def delete_collection(self, collection: str) -> None:
        try:
            self._call("DELETE", self._path(collection))
        except Exception:  # noqa: BLE001 - 不存在/服务抖动时由后续 upsert 重建
            return

    def delete_ids(self, collection: str, ids: list[str]) -> None:
        items = [self._point_id(str(item)) for item in ids if str(item)]
        if not items:
            return
        try:
            self._call(
                "POST",
                self._path(collection, "/points/delete?wait=true"),
                {"points": items},
            )
        except Exception:  # noqa: BLE001 - 清理失败不阻断主流程
            return


_shared_memory_store: InMemoryVectorStore | None = None
_shared_db_stores: dict[str, DatabaseVectorStore] = {}
_shared_chroma_stores: dict[str, ChromaVectorStore] = {}


def get_vector_store(url: str | None = None, db=None, tenant_id: str | None = None) -> VectorStore:
    """向量库工厂：显式/环境 Qdrant → 控制台配置 → Chroma 默认 → 内存兜底。

    优先级：
    1. 参数 ``url`` 或环境 ``CQ_QDRANT_URL``（启动脚本兼容）；
    2. ``system_setting.retrieval`` 选 ``qdrant`` 且填了地址；
    3. 默认 ``ChromaVectorStore``（``CQ_CHROMA_DIR``，默认数据目录下 chroma/）；
       旧配置 ``vector.backend=local`` 由配置层映射为 ``chroma``；
    4. 配置/DB 不可用时兜底进程内实现（仅极端降级，health 会报 degraded）。
    """
    global _shared_memory_store
    resolved_tenant = tenant_id or getattr(db, "tenant_id", None)
    target = (url or os.environ.get("CQ_QDRANT_URL") or "").strip()
    if target:
        return QdrantVectorStore(target, tenant_id=resolved_tenant)
    try:
        from cangqing_product.runtime.kernel.knowledge.retrieval import RetrievalSettingsStore

        if db is None:
            from cangqing_product.runtime.storage.db import Database

            db = Database()
        config = RetrievalSettingsStore(db).vector()
        if config["backend"] == "qdrant" and config["url"]:
            store = QdrantVectorStore(config["url"], tenant_id=resolved_tenant)
            store.timeout = float(config["timeout"])
            return store
        from cangqing_product.runtime.storage.chroma_store import chroma_dir
        from cangqing_product.runtime.storage.tenant import tenant_cache_key

        path = str(chroma_dir(db).expanduser().resolve())
        key = tenant_cache_key(
            resolved_tenant or "default",
            "chroma-vector",
            path,
            getattr(db, "url", "") or id(db),
        )
        cached = _shared_chroma_stores.get(key)
        if cached is None:
            cached = ChromaVectorStore(db=db, tenant_id=resolved_tenant, path=path)
            _shared_chroma_stores[key] = cached
        return cached
    except Exception:  # noqa: BLE001 - 配置/DB 不可用时不阻断健康检查
        if _shared_memory_store is None:
            _shared_memory_store = InMemoryVectorStore()
        return _shared_memory_store
