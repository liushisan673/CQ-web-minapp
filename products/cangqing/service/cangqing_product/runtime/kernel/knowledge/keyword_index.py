"""关键词索引（本地兜底）：SQLite FTS5 + BM25 + 中文重叠二元分词。

设计要点（参照 Lead-chat 的本地兜底实现）：
- 索引放在独立 SQLite 文件（默认与业务 SQLite 库同目录，PG 部署走
  ``CQ_DATA_DIR/knowledge_fts.db``，可用 ``CQ_KB_FTS_PATH`` 覆盖），不依赖
  业务库类型，也不引入 Elasticsearch / jieba 等额外服务；
- 中文按重叠二元组切分（退款政策 → 退款 款政 政策），英文/数字按单词切；
  查询与索引使用同一套切分规则，两字中文词也能命中；
- FTS5 不可用时自动降级：索引写入静默跳过、检索返回空，混合检索退化为纯向量；
- 按 ``collection``（租户 + 员工）隔离，与向量 collection 同口径过滤。
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import threading
import unicodedata
from pathlib import Path
from typing import Any

logger = logging.getLogger("cangqing_product.runtime.kernel.knowledge.keyword_index")

_TABLE_DDL = """
CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_chunks USING fts5(
    entry_id UNINDEXED,
    collection UNINDEXED,
    doc_id UNINDEXED,
    chunk_index UNINDEXED,
    filename UNINDEXED,
    kind UNINDEXED,
    heading_path UNINDEXED,
    locator UNINDEXED,
    content UNINDEXED,
    tokens,
    tokenize='unicode61'
)
"""

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_WORD_RE = re.compile(r"[a-z0-9_]+")
_MAX_QUERY_TOKENS = 64

_insert_lock = threading.Lock()
_init_lock = threading.Lock()
_schema_ready: set[str] = set()
_unavailable: set[str] = set()


def db_path(db: Any = None) -> Path:
    """关键词索引文件路径。

    优先级：``CQ_KB_FTS_PATH`` > 业务 SQLite 库同目录 > ``CQ_DATA_DIR``。
    """
    override = os.environ.get("CQ_KB_FTS_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    url = str(getattr(db, "url", "") or os.environ.get("CQ_DB_URL", "") or "")
    if url.startswith("sqlite"):
        from cangqing_product.runtime.storage.db import sqlite_path_from_url

        raw = sqlite_path_from_url(url)
        if raw and raw != ":memory:":
            path = Path(raw).expanduser()
            return path.parent / "knowledge_fts.db"
    data_dir = os.environ.get("CQ_DATA_DIR", "data").strip() or "data"
    return Path(data_dir) / "knowledge_fts.db"


def tokenize(text: str) -> str:
    """把文本转换为 FTS5 可索引的词元序列（空格分隔）。"""
    text = unicodedata.normalize("NFKC", text or "").lower()
    tokens = _WORD_RE.findall(text)
    for run in _CJK_RE.findall(text):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return " ".join(tokens)


def _query_tokens(query: str) -> list[str]:
    """查询词元去重（保持顺序）并限制数量。"""
    out: list[str] = []
    for token in tokenize(query).split():
        if token not in out:
            out.append(token)
        if len(out) >= _MAX_QUERY_TOKENS:
            break
    return out


def _connect(path: Path) -> sqlite3.Connection | None:
    """打开索引库连接并确保表结构；FTS5 不可用时返回 None（降级）。"""
    key = str(path)
    if key in _unavailable:
        return None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=10)
        conn.execute("PRAGMA busy_timeout=10000")
        if key not in _schema_ready:
            with _init_lock:
                if key not in _schema_ready:
                    conn.execute(_TABLE_DDL)
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.commit()
                    _schema_ready.add(key)
        return conn
    except sqlite3.Error as e:  # pragma: no cover - 依赖缺失环境降级分支
        _unavailable.add(key)
        logger.warning("关键词索引不可用，检索降级为纯向量: %s", e)
        return None


def _entry_row(collection: str, entry: dict[str, Any]) -> tuple:
    content = str(entry.get("content") or "")
    chunk_index = entry.get("chunk_index")
    return (
        str(entry.get("entry_id") or ""),
        str(collection or ""),
        str(entry.get("doc_id") or ""),
        "" if chunk_index is None else int(chunk_index),
        str(entry.get("filename") or ""),
        str(entry.get("kind") or "text"),
        str(entry.get("heading_path") or ""),
        str(entry.get("locator") or ""),
        content,
        tokenize(content),
    )


def index_collection(
    db: Any, collection: str, entries: list[dict[str, Any]]
) -> bool:
    """整体替换某 collection 的关键词索引；返回是否写入成功。"""
    conn = _connect(db_path(db))
    if conn is None:
        return False
    with _insert_lock:
        try:
            conn.execute("DELETE FROM knowledge_chunks WHERE collection = ?", (collection,))
            rows = [_entry_row(collection, entry) for entry in entries]
            if rows:
                conn.executemany(
                    "INSERT INTO knowledge_chunks "
                    "(entry_id, collection, doc_id, chunk_index, filename, kind, "
                    "heading_path, locator, content, tokens) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    rows,
                )
            conn.commit()
            return True
        except sqlite3.Error as e:
            logger.warning("关键词索引写入失败 collection=%s: %s", collection, e)
            return False
        finally:
            conn.close()


def index_document(
    db: Any, collection: str, doc_id: str, entries: list[dict[str, Any]]
) -> bool:
    """覆盖单篇文档的关键词索引（全量替换该 doc_id）。"""
    conn = _connect(db_path(db))
    if conn is None:
        return False
    with _insert_lock:
        try:
            conn.execute(
                "DELETE FROM knowledge_chunks WHERE collection = ? AND doc_id = ?",
                (collection, str(doc_id)),
            )
            rows = [
                _entry_row(collection, {**entry, "doc_id": str(doc_id)})
                for entry in entries
            ]
            if rows:
                conn.executemany(
                    "INSERT INTO knowledge_chunks "
                    "(entry_id, collection, doc_id, chunk_index, filename, kind, "
                    "heading_path, locator, content, tokens) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    rows,
                )
            conn.commit()
            return True
        except sqlite3.Error as e:
            logger.warning("关键词索引写入失败 doc_id=%s: %s", doc_id, e)
            return False
        finally:
            conn.close()


def delete_document(db: Any, collection: str, doc_id: str) -> bool:
    """删除单篇文档的关键词索引。"""
    conn = _connect(db_path(db))
    if conn is None:
        return False
    with _insert_lock:
        try:
            conn.execute(
                "DELETE FROM knowledge_chunks WHERE collection = ? AND doc_id = ?",
                (collection, str(doc_id)),
            )
            conn.commit()
            return True
        except sqlite3.Error as e:
            logger.warning("关键词索引删除失败 doc_id=%s: %s", doc_id, e)
            return False
        finally:
            conn.close()


def delete_collection(db: Any, collection: str) -> bool:
    """删除整个 collection 的关键词索引。"""
    conn = _connect(db_path(db))
    if conn is None:
        return False
    with _insert_lock:
        try:
            conn.execute("DELETE FROM knowledge_chunks WHERE collection = ?", (collection,))
            conn.commit()
            return True
        except sqlite3.Error as e:
            logger.warning("关键词索引清理失败 collection=%s: %s", collection, e)
            return False
        finally:
            conn.close()


def search(
    db: Any, collection: str, query: str, top_k: int = 5
) -> list[dict[str, Any]]:
    """BM25 关键词检索；按 collection 隔离。"""
    if not collection:
        return []
    tokens = _query_tokens(query)
    if not tokens:
        return []
    conn = _connect(db_path(db))
    if conn is None:
        return []
    try:
        match = " OR ".join(f'"{t}"' for t in tokens)
        sql = (
            "SELECT entry_id, doc_id, chunk_index, filename, kind, heading_path, "
            "locator, content, -bm25(knowledge_chunks) AS score "
            "FROM knowledge_chunks WHERE knowledge_chunks MATCH ? AND collection = ? "
            "ORDER BY score DESC, rowid LIMIT ?"
        )
        rows = conn.execute(sql, (match, str(collection), max(1, int(top_k)))).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            raw_chunk = row[2]
            chunk_index = (
                int(raw_chunk) if raw_chunk not in (None, "") else None
            )
            out.append(
                {
                    "entry_id": str(row[0] or ""),
                    "doc_id": str(row[1] or ""),
                    "chunk_index": chunk_index,
                    "filename": str(row[3] or ""),
                    "kind": str(row[4] or "text"),
                    "heading_path": str(row[5] or ""),
                    "locator": str(row[6] or ""),
                    "content": str(row[7] or ""),
                    "score": round(float(row[8] or 0.0), 4),
                }
            )
        return out
    except sqlite3.Error as e:
        logger.warning("关键词检索失败: %s", e)
        return []
    finally:
        conn.close()


def count(db: Any, collection: str | None = None) -> int:
    """索引中的切片（条目）总数；可按 collection 过滤。"""
    conn = _connect(db_path(db))
    if conn is None:
        return 0
    try:
        if collection:
            row = conn.execute(
                "SELECT COUNT(*) FROM knowledge_chunks WHERE collection = ?",
                (str(collection),),
            ).fetchone()
        else:
            row = conn.execute("SELECT COUNT(*) FROM knowledge_chunks").fetchone()
        return int(row[0]) if row else 0
    except sqlite3.Error as e:
        logger.warning("关键词索引计数失败: %s", e)
        return 0
    finally:
        conn.close()


def status(db: Any = None) -> dict[str, Any]:
    """关键词索引健康状态（控制台展示 / 测试连接用）。"""
    path = db_path(db)
    conn = _connect(path)
    if conn is None:
        return {"healthy": False, "backend": "fts5", "entries": 0}
    try:
        row = conn.execute("SELECT COUNT(*) FROM knowledge_chunks").fetchone()
        return {
            "healthy": True,
            "backend": "fts5",
            "entries": int(row[0]) if row else 0,
        }
    except sqlite3.Error as e:
        logger.warning("关键词索引状态读取失败: %s", e)
        return {"healthy": False, "backend": "fts5", "entries": 0}
    finally:
        conn.close()


def _indexed_docs_by_collection(db: Any) -> dict[str, set[str]]:
    conn = _connect(db_path(db))
    if conn is None:
        return {}
    try:
        rows = conn.execute(
            "SELECT DISTINCT collection, doc_id FROM knowledge_chunks"
        ).fetchall()
    except sqlite3.Error as e:
        logger.warning("关键词索引读取文档列表失败: %s", e)
        return {}
    finally:
        conn.close()
    out: dict[str, set[str]] = {}
    for collection, doc_id in rows:
        out.setdefault(str(collection or ""), set()).add(str(doc_id or ""))
    return out


def ensure_synced(db: Any) -> dict[str, int]:
    """启动时对齐关键词索引与知识库文档：补齐缺失、清理孤儿（幂等）。

    历史文档（升级前已入库）没有关键词索引时按当前切片/正文重建该 collection；
    文档集合一致时跳过，避免每次启动全量重写。
    """
    if _connect(db_path(db)) is None:
        return {"collections": 0, "rebuilt": 0}
    from cangqing_product.runtime.storage.tenant import tenant_collection

    try:
        doc_rows = db.query(
            "SELECT id, tenant_id, employee_id, source, ingest_status "
            "FROM knowledge_document"
        )
    except Exception:  # noqa: BLE001 - 旧库尚未迁移时直接跳过
        logger.warning("关键词索引对齐读取文档失败", exc_info=True)
        return {"collections": 0, "rebuilt": 0}

    expected: dict[str, set[str]] = {}
    owners: dict[str, tuple[str, str]] = {}
    for doc_id, tenant_id, employee_id, source, ingest_status in doc_rows:
        if str(source or "") == "project_file" and str(ingest_status or "") != "ready":
            continue
        tenant = str(tenant_id or "default")
        employee = str(employee_id or "")
        collection = tenant_collection(tenant, employee)
        owners[collection] = (tenant, employee)
        expected.setdefault(collection, set()).add(str(doc_id))

    indexed = _indexed_docs_by_collection(db)
    all_collections = set(expected) | set(indexed)
    # O5 场景 FTS collection 由 knowledge_ingestion 独立维护（格式 tenant:scene:base），
    # 不属于 legacy knowledge_document 对齐范围，必须跳过，避免启动时被当成孤儿误删。
    try:
        scene_rows = db.query("SELECT tenant_id, scene_id, id FROM knowledge_base")
        scene_collections = {
            f"{str(tenant or 'default')}:{str(scene_id)}:{str(base_id)}"
            for tenant, scene_id, base_id in scene_rows
        }
    except Exception:  # noqa: BLE001 - 旧库未迁移/场景表不可读时按格式兜底
        scene_collections = set()
    rebuilt = 0
    for collection in sorted(all_collections):
        if collection in scene_collections or str(collection).count(":") >= 2:
            continue
        if expected.get(collection, set()) == indexed.get(collection, set()):
            continue
        owner = owners.get(collection)
        if owner is None:
            delete_collection(db, collection)
            rebuilt += 1
            continue
        tenant, employee = owner
        from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

        store = KnowledgeStore(db.for_tenant(tenant), tenant_id=tenant)
        store.sync_keyword(employee)
        rebuilt += 1
    return {"collections": len(all_collections), "rebuilt": rebuilt}
