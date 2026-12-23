"""Chroma 持久化向量库适配（docs/86）。

- ``ChromaVectorStore`` 实现 ``VectorStore`` 协议，底层 Chroma ``PersistentClient`` +
  HNSW cosine collection；
- 逻辑 collection（``tenant_collection``，可能含 ``:`` 等非法字符）确定性地映射为
  Chroma 合法 collection 名：``kb_<safe前40位>_<sha256前12位>``，无碰撞且可复现；
- 不依赖 Chroma 默认 embedding function（离线模型由 ``LocalOnnxEmbedding`` 提供），
  所有写入/查询都显式传入向量；
- 数据目录优先 ``CQ_CHROMA_DIR``，否则取业务 SQLite 同目录 ``chroma/``，最后
  ``CQ_DATA_DIR/chroma``；client 按路径进程内缓存并加锁初始化。
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger("cangqing_product.runtime.storage.chroma")

_CLIENTS: dict[str, Any] = {}
_CLIENT_LOCK = threading.Lock()
_UPSERT_BATCH = 64
_DELETE_BATCH = 400
_SAFE_RE = re.compile(r"[^a-zA-Z0-9._-]")


def chroma_collection_name(logical: str) -> str:
    """逻辑 collection → Chroma 合法名称（确定性、无碰撞、3–512 字符）。"""
    raw = str(logical or "default")
    safe = _SAFE_RE.sub("_", raw)[:40].strip("._-") or "kb"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    return f"kb_{safe}_{digest}"


def chroma_dir(db: Any = None) -> Path:
    """Chroma 持久化目录：``CQ_CHROMA_DIR`` > SQLite 同目录 ``chroma/`` > ``CQ_DATA_DIR/chroma``。"""
    override = os.environ.get("CQ_CHROMA_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    url = str(getattr(db, "url", "") or os.environ.get("CQ_DB_URL", "") or "")
    if url.startswith("sqlite"):
        from cangqing_product.runtime.storage.db import sqlite_path_from_url

        raw = sqlite_path_from_url(url)
        if raw and raw != ":memory:":
            return Path(raw).expanduser().parent / "chroma"
    data_dir = os.environ.get("CQ_DATA_DIR", "data").strip() or "data"
    return Path(data_dir) / "chroma"


def get_chroma_client(path: str | Path) -> Any:
    """按路径缓存 PersistentClient；线程安全初始化，关闭遥测。"""
    target = str(Path(path).expanduser().resolve())
    client = _CLIENTS.get(target)
    if client is not None:
        return client
    with _CLIENT_LOCK:
        client = _CLIENTS.get(target)
        if client is None:
            import chromadb
            from chromadb.config import Settings as ChromaSettings

            client = chromadb.PersistentClient(
                path=target,
                settings=ChromaSettings(anonymized_telemetry=False, allow_reset=False),
            )
            _CLIENTS[target] = client
        return client


def clear_chroma_clients() -> None:
    """清空 client 缓存（测试用；同时清理 Chroma 内部 system 缓存以便模拟重开）。"""
    with _CLIENT_LOCK:
        _CLIENTS.clear()
    try:  # pragma: no cover - 依赖 Chroma 内部 API
        from chromadb.api.shared_system_client import SharedSystemClient

        SharedSystemClient.clear_system_cache()
    except Exception:  # noqa: BLE001
        pass


def _external_embedding_function() -> Any:
    """占位 embedding function：本适配层始终显式传向量，不触发 Chroma 自动下载模型。"""
    from chromadb.api.types import EmbeddingFunction

    class _ExternalEmbeddingFunction(EmbeddingFunction):
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def __call__(self, input):  # noqa: A002 - Chroma 协议签名
            raise RuntimeError(
                "ChromaVectorStore 使用外部嵌入，不应调用 Chroma 默认 embedding function"
            )

        @staticmethod
        def name() -> str:
            return "cangqing_external"

        def get_config(self) -> dict[str, Any]:
            return {}

    return _ExternalEmbeddingFunction()


def _clean_metadata(payload: dict[str, Any], tenant_id: str) -> tuple[str, dict[str, Any]]:
    """拆出 documents 正文，并只保留 Chroma 支持的标量 metadata 字段。"""
    data = dict(payload or {})
    data.setdefault("tenant_id", tenant_id)
    text = data.pop("text", "")
    meta: dict[str, Any] = {}
    for key, value in data.items():
        if value is None:
            continue
        if isinstance(value, bool):
            meta[key] = value
        elif isinstance(value, (int, float, str)):
            meta[key] = value
        # Chroma metadata 不接受 dict/list/None，复杂字段忽略
    return ("" if text is None else str(text)), meta


class ChromaVectorStore:
    """Chroma PersistentClient 向量库（HNSW cosine，按逻辑 collection 隔离）。"""

    backend = "chroma"

    def __init__(
        self,
        db: Any = None,
        tenant_id: str | None = None,
        path: str | Path | None = None,
    ) -> None:
        from cangqing_product.runtime.storage.tenant import resolve_tenant_id

        self.db = db
        self.tenant_id = resolve_tenant_id(tenant_id, db)
        self.path = Path(path).expanduser() if path is not None else chroma_dir(db)
        self._client: Any = None
        self._embedding_function: Any = None

    # ------------------------------------------------------------- internals
    def _get_client(self) -> Any:
        if self._client is None:
            self._client = get_chroma_client(self.path)
        return self._client

    def _get_ef(self) -> Any:
        if self._embedding_function is None:
            self._embedding_function = _external_embedding_function()
        return self._embedding_function

    def _get_or_create(self, collection: str) -> Any:
        return self._get_client().get_or_create_collection(
            name=chroma_collection_name(collection),
            metadata={"hnsw:space": "cosine"},
            embedding_function=self._get_ef(),
        )

    def _get_existing(self, collection: str) -> Any | None:
        try:
            return self._get_client().get_collection(
                name=chroma_collection_name(collection),
                embedding_function=self._get_ef(),
            )
        except Exception:  # noqa: BLE001 - collection 不存在/服务异常按不存在处理
            return None

    # --------------------------------------------------------------- 写入/检索
    def upsert(
        self,
        collection: str,
        ids: list[str],
        vectors: list[list[float]],
        payloads: list[dict[str, Any]],
    ) -> int:
        if not ids:
            return 0
        col = self._get_or_create(collection)
        total = min(len(ids), len(vectors))
        for start in range(0, total, _UPSERT_BATCH):
            end = start + _UPSERT_BATCH
            batch_ids = [str(item) for item in ids[start:end]]
            batch_vectors = [[float(v) for v in vec] for vec in vectors[start:end]]
            documents: list[str] = []
            metadatas: list[dict[str, Any]] = []
            for offset, payload in enumerate(payloads[start:end]):
                text, meta = _clean_metadata(payload or {}, self.tenant_id)
                documents.append(text)
                metadatas.append(meta if meta else {"_id": batch_ids[offset]})
            col.upsert(
                ids=batch_ids,
                embeddings=batch_vectors,
                documents=documents,
                metadatas=metadatas,
            )
        return total

    def search(
        self, collection: str, query_vector: list[float], top_k: int = 5
    ) -> list[dict[str, Any]]:
        col = self._get_existing(collection)
        if col is None:
            return []
        try:
            total = int(col.count())
        except Exception:  # noqa: BLE001
            return []
        if total <= 0:
            return []
        n_results = min(max(int(top_k or 1), 1), total)
        try:
            result = col.query(
                query_embeddings=[[float(v) for v in query_vector]],
                n_results=n_results,
                include=["documents", "metadatas", "distances"],
            )
        except Exception:  # noqa: BLE001 - 维度不符/collection 损坏按空结果
            logger.warning("Chroma 检索失败 collection=%s", collection, exc_info=True)
            return []
        ids = (result.get("ids") or [[]])[0]
        documents = (result.get("documents") or [[]])[0]
        metadatas = (result.get("metadatas") or [[]])[0]
        distances = (result.get("distances") or [[]])[0]
        out: list[dict[str, Any]] = []
        for index, id_ in enumerate(ids):
            meta = metadatas[index] if index < len(metadatas) else {}
            document = documents[index] if index < len(documents) else ""
            distance = distances[index] if index < len(distances) else None
            payload = dict(meta or {})
            payload["text"] = "" if document is None else str(document)
            score = round(1.0 - float(distance), 4) if distance is not None else 0.0
            out.append({"id": str(id_), "score": score, "payload": payload})
        return out

    def healthy(self) -> bool:
        try:
            self._get_client().heartbeat()
            return True
        except Exception:  # noqa: BLE001
            return False

    def delete_collection(self, collection: str) -> None:
        try:
            self._get_client().delete_collection(chroma_collection_name(collection))
        except Exception:  # noqa: BLE001 - 不存在/服务抖动时忽略
            return

    def delete_ids(self, collection: str, ids: list[str]) -> None:
        items = [str(item) for item in ids if str(item)]
        if not items:
            return
        col = self._get_existing(collection)
        if col is None:
            return
        for start in range(0, len(items), _DELETE_BATCH):
            batch = items[start:start + _DELETE_BATCH]
            try:
                col.delete(ids=batch)
            except Exception:  # noqa: BLE001 - 清理失败不阻断主流程
                return


__all__ = [
    "ChromaVectorStore",
    "chroma_collection_name",
    "chroma_dir",
    "clear_chroma_clients",
    "get_chroma_client",
]
