"""知识库文档、结构切片与向量重建（M2）。

- 场景包导入时，把 library 文档持久化到 knowledge_document（source=pack）；
- 控制台上传文档（source=upload）；
- 项目会话里超过阈值的大附件自动入库（source=project_file，见 ingest.py）；
- 文档按结构切成 knowledge_chunk，向量按切片粒度写入，检索返回片段与章节路径；
- 重建：删除员工 collection → 从 DB 切片全量重新嵌入/写入；
- 文档正文存 DB，不依赖导入时的临时目录。
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from cangqing_product.runtime.kernel.knowledge import keyword_index, reranker
from cangqing_product.runtime.kernel.knowledge.chunker import (
    Chunk,
    chunk_blocks,
    chunk_blocks_ex,
    load_chunk_config,
)
from cangqing_product.runtime.kernel.knowledge.parsing import (
    Block,
    blocks_from_json,
    parse_content,
)
from cangqing_product.runtime.kernel.knowledge.retrieval import RetrievalSettingsStore
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.knowledge_storage import get_knowledge_storage
from cangqing_product.runtime.storage.jsonutil import json_load  # noqa: F401 - 保持与其他 store 一致
from cangqing_product.runtime.storage.tenant import resolve_tenant_id, tenant_collection
from cangqing_product.runtime.storage.vector import get_vector_store

logger = logging.getLogger("cangqing_product.runtime.kernel.knowledge")

#: 嵌入批大小：Ollama 等外部嵌入一次请求不宜过大
EMBED_BATCH_SIZE = 32

#: RRF 融合常数（score = Σ 1/(k + rank)），沿用经典默认值 60
RRF_K = 60
#: 单路召回的候选数下限：先多召回再融合，避免只取 top_k 时漏掉另一路的互补结果
MIN_CANDIDATES = 10


def rrf_fuse(
    vector_results: list[dict[str, Any]],
    keyword_results: list[dict[str, Any]],
    limit: int,
) -> list[dict[str, Any]]:
    """RRF 融合两路排序结果，按片段去重后取前 limit 条。

    分数归一化到 0~1：两路都命中且排名第一的片段得 1.0，单路命中的上限为 0.5，
    沿用原有「score 越大越相关」的展示语义。
    """
    rankings = [r for r in (vector_results, keyword_results) if r]
    if not rankings:
        return []
    fused: dict[str, dict[str, Any]] = {}
    scores: dict[str, float] = {}
    best_rank: dict[str, int] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            key = _item_key(item)
            # 两路命中同一片段时保留先出现的一路内容（向量在前），只累加融合分
            fused.setdefault(key, dict(item))
            scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank)
            best_rank[key] = min(best_rank.get(key, rank), rank)

    max_score = 2.0 / (RRF_K + 1.0)  # 两路各自排名第一时的融合分上限
    out: list[dict[str, Any]] = []
    for key in sorted(fused, key=lambda k: (-scores[k], best_rank[k])):
        item = fused[key]
        item.pop("score", None)  # 单路原始分不可比，统一改用 RRF 融合分
        item["score"] = round(min(scores[key] / max_score, 1.0), 4)
        out.append(item)
        if len(out) >= limit:
            break
    return out


def _item_key(item: dict[str, Any]) -> str:
    """片段唯一标识：向量点 id（切片为 doc_id:序号，整篇文档为 doc_id）。"""
    item_id = str(item.get("id") or "")
    if item_id:
        return item_id
    return f"content:{item.get('file', '')}:{item.get('chunk')}:{str(item.get('text', ''))[:64]}"


class KnowledgeStore:
    def __init__(self, db: Database, tenant_id: str | None = None) -> None:
        self.db = db
        self.tenant_id = resolve_tenant_id(tenant_id, db)

    def _collection(self, employee_id: str) -> str:
        return tenant_collection(self.tenant_id, employee_id)

    # --------------------------------------------------------------- folders
    def list_folders(self, employee_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id, parent_id, name, depth, created_at, updated_at "
            "FROM knowledge_folder WHERE tenant_id = ? AND employee_id = ? "
            "ORDER BY depth ASC, created_at ASC, id ASC",
            (self.tenant_id, employee_id),
        )
        return [
            {
                "id": str(r[0]),
                "parent_id": str(r[1] or ""),
                "name": str(r[2]),
                "depth": int(r[3] or 1),
                "created_at": r[4].isoformat() if hasattr(r[4], "isoformat") else r[4],
                "updated_at": r[5].isoformat() if hasattr(r[5], "isoformat") else r[5],
            }
            for r in rows
        ]

    def get_folder(self, employee_id: str, folder_id: str) -> dict[str, Any] | None:
        folder_id = str(folder_id or "").strip()
        if not folder_id:
            return None
        rows = self.db.query(
            "SELECT id, parent_id, name, depth, created_at, updated_at "
            "FROM knowledge_folder WHERE tenant_id = ? AND employee_id = ? AND id = ?",
            (self.tenant_id, employee_id, folder_id),
        )
        if not rows:
            return None
        r = rows[0]
        return {
            "id": str(r[0]),
            "parent_id": str(r[1] or ""),
            "name": str(r[2]),
            "depth": int(r[3] or 1),
            "created_at": r[4].isoformat() if hasattr(r[4], "isoformat") else r[4],
            "updated_at": r[5].isoformat() if hasattr(r[5], "isoformat") else r[5],
        }

    def create_folder(
        self, employee_id: str, name: str, parent_id: str = ""
    ) -> dict[str, Any]:
        """新建知识库目录；最多三级（一级分类/二级文件夹/三级子文件夹），同级不允许重名。"""
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError("目录名称不能为空")
        if len(clean_name) > 50:
            raise ValueError("目录名称不能超过 50 个字符")
        if "/" in clean_name or "\\" in clean_name:
            raise ValueError("目录名称不能包含斜杠")
        parent_id = str(parent_id or "").strip()
        depth = 1
        if parent_id:
            parent = self.get_folder(employee_id, parent_id)
            if parent is None:
                raise ValueError("上级目录不存在")
            if int(parent["depth"]) >= 3:
                raise ValueError("最多支持 3 级目录")
            depth = int(parent["depth"]) + 1
        duplicate = self.db.query(
            "SELECT 1 FROM knowledge_folder WHERE tenant_id = ? AND employee_id = ? "
            "AND parent_id = ? AND name = ? LIMIT 1",
            (self.tenant_id, employee_id, parent_id, clean_name),
        )
        if duplicate:
            raise ValueError("同级目录下已存在同名目录")
        folder_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        try:
            self.db.execute(
                "INSERT INTO knowledge_folder "
                "(id, tenant_id, employee_id, parent_id, name, depth, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (
                    folder_id, self.tenant_id, employee_id, parent_id,
                    clean_name, depth, now, now,
                ),
            )
        except Exception as exc:  # noqa: BLE001 - 并发创建同名目录由唯一索引兜底
            text = str(exc).lower()
            if "unique" in text or "duplicate" in text:
                raise ValueError("同级目录下已存在同名目录") from exc
            raise
        return {
            "id": folder_id,
            "parent_id": parent_id,
            "name": clean_name,
            "depth": depth,
            "created_at": now,
            "updated_at": now,
        }

    def delete_folder(self, employee_id: str, folder_id: str) -> dict[str, Any] | None:
        """删除目录及其子目录；目录内文档移动到被删目录的上级目录。"""
        folder = self.get_folder(employee_id, folder_id)
        if folder is None:
            return None
        ids = [folder["id"]]
        frontier = [folder["id"]]
        while frontier:
            parent = frontier.pop()
            rows = self.db.query(
                "SELECT id FROM knowledge_folder WHERE tenant_id = ? AND employee_id = ? "
                "AND parent_id = ?",
                (self.tenant_id, employee_id, parent),
            )
            for (child_id,) in rows:
                child = str(child_id)
                if child not in ids:
                    ids.append(child)
                    frontier.append(child)
        parent_id = str(folder["parent_id"] or "")
        placeholders = ",".join("?" for _ in ids)
        moved_rows = self.db.query(
            "SELECT COUNT(*) FROM knowledge_document WHERE tenant_id = ? AND employee_id = ? "
            f"AND folder_id IN ({placeholders})",
            (self.tenant_id, employee_id, *ids),
        )
        moved = int(moved_rows[0][0]) if moved_rows else 0
        if moved:
            now = datetime.now(timezone.utc).isoformat()
            self.db.execute(
                "UPDATE knowledge_document SET folder_id = ?, updated_at = ? "
                "WHERE tenant_id = ? AND employee_id = ? "
                f"AND folder_id IN ({placeholders})",
                (parent_id, now, self.tenant_id, employee_id, *ids),
            )
        self.db.execute(
            "DELETE FROM knowledge_folder WHERE tenant_id = ? AND employee_id = ? "
            f"AND id IN ({placeholders})",
            (self.tenant_id, employee_id, *ids),
        )
        return {
            "id": folder["id"],
            "parent_id": parent_id,
            "deleted_folders": len(ids),
            "moved_documents": moved,
        }

    def move_document(
        self, employee_id: str, doc_id: str, folder_id: str
    ) -> dict[str, Any] | None:
        """移动知识文档到目标目录（空串表示苍擎根目录），不限制文档来源。"""
        target_folder = str(folder_id or "").strip()
        if target_folder and self.get_folder(employee_id, target_folder) is None:
            raise ValueError("目标目录不存在")
        rows = self.db.query(
            "SELECT filename FROM knowledge_document "
            "WHERE id = ? AND tenant_id = ? AND employee_id = ?",
            (doc_id, self.tenant_id, employee_id),
        )
        if not rows:
            return None
        filename = str(rows[0][0] or "")
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            "UPDATE knowledge_document SET folder_id = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ? AND employee_id = ?",
            (target_folder, now, doc_id, self.tenant_id, employee_id),
        )
        return {"id": doc_id, "filename": filename, "folder_id": target_folder}

    # ------------------------------------------------------------ documents
    @staticmethod
    def _document_dict(r: Any) -> dict[str, Any]:
        content = str(r[3] or "")
        source = str(r[2])
        return {
            "id": str(r[0]),
            "filename": str(r[1]),
            "source": source,
            "chars": len(content),
            "chunk_count": int(r[6] or 0),
            "source_ref": str(r[7] or ""),
            "project_id": str(r[8] or ""),
            "source_path": str(r[9] or ""),
            "created_at": r[4].isoformat() if hasattr(r[4], "isoformat") else r[4],
            "updated_at": r[5].isoformat() if hasattr(r[5], "isoformat") else r[5],
            "folder_id": str(r[11] or ""),
        }

    def list_documents(self, employee_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id, filename, source, content, created_at, updated_at, chunk_count, "
            "source_ref, project_id, source_path, ingest_status, folder_id "
            "FROM knowledge_document WHERE employee_id = ? AND tenant_id = ? "
            "AND ingest_status NOT IN ('failed', 'indexing') "
            "ORDER BY created_at ASC, id ASC",
            (employee_id, self.tenant_id),
        )
        return [self._document_dict(r) for r in rows]

    def _document_where(
        self,
        employee_id: str,
        *,
        folder_id: str | None = None,
        keyword: str = "",
    ) -> tuple[str, tuple[Any, ...]]:
        where = (
            "employee_id = ? AND tenant_id = ? "
            "AND ingest_status NOT IN ('failed', 'indexing')"
        )
        params: list[Any] = [employee_id, self.tenant_id]
        if folder_id is not None:
            where += " AND folder_id = ?"
            params.append(folder_id)
        kw = str(keyword or "").strip()
        if kw:
            where += " AND LOWER(filename) LIKE ?"
            params.append(f"%{kw.lower()}%")
        return where, tuple(params)

    def count_documents(
        self,
        employee_id: str,
        *,
        folder_id: str | None = None,
        keyword: str = "",
    ) -> int:
        where, params = self._document_where(
            employee_id, folder_id=folder_id, keyword=keyword
        )
        rows = self.db.query(
            f"SELECT COUNT(*) FROM knowledge_document WHERE {where}", params
        )
        return int(rows[0][0]) if rows else 0

    def query_documents(
        self,
        employee_id: str,
        *,
        folder_id: str | None = None,
        keyword: str = "",
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        """分页查询文档；folder_id=None 查全部，folder_id='' 查根目录；keyword 按文件名模糊过滤。"""
        page = max(1, int(page or 1))
        page_size = max(1, int(page_size or 20))
        where, params = self._document_where(
            employee_id, folder_id=folder_id, keyword=keyword
        )
        total = self.count_documents(
            employee_id, folder_id=folder_id, keyword=keyword
        )
        rows = self.db.query(
            "SELECT id, filename, source, content, created_at, updated_at, chunk_count, "
            "source_ref, project_id, source_path, ingest_status, folder_id "
            f"FROM knowledge_document WHERE {where} "
            "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (*params, page_size, (page - 1) * page_size),
        )
        return [self._document_dict(r) for r in rows], total

    def get_document(self, doc_id: str) -> dict[str, Any] | None:
        rows = self.db.query(
            "SELECT id, employee_id, filename, source, content, chunk_count, source_ref, "
            "project_id, source_path, content_sha256, structure, ingest_status, ingest_error, "
            "truncated, folder_id, storage_key "
            "FROM knowledge_document WHERE id = ? AND tenant_id = ?",
            (doc_id, self.tenant_id),
        )
        if not rows:
            return None
        r = rows[0]
        return {
            "id": str(r[0]),
            "employee_id": str(r[1]),
            "filename": str(r[2]),
            "source": str(r[3]),
            "content": str(r[4]),
            "chunk_count": int(r[5] or 0),
            "source_ref": str(r[6] or ""),
            "project_id": str(r[7] or ""),
            "source_path": str(r[8] or ""),
            "content_sha256": str(r[9] or ""),
            "structure": str(r[10] or ""),
            "ingest_status": str(r[11] or ""),
            "ingest_error": str(r[12] or ""),
            "truncated": bool(r[13]),
            "folder_id": str(r[14] or ""),
            "storage_key": str(r[15] or ""),
        }

    def find_project_document(
        self, employee_id: str, project_id: str, source_path: str
    ) -> dict[str, Any] | None:
        rows = self.db.query(
            "SELECT id, employee_id, filename, source, content, chunk_count, source_ref, "
            "project_id, source_path, content_sha256, structure, ingest_status, ingest_error, truncated "
            "FROM knowledge_document WHERE tenant_id = ? AND employee_id = ? "
            "AND project_id = ? AND source_path = ? AND source = 'project_file' LIMIT 1",
            (self.tenant_id, employee_id, project_id, source_path),
        )
        if not rows:
            return None
        r = rows[0]
        return {
            "id": str(r[0]),
            "employee_id": str(r[1]),
            "filename": str(r[2]),
            "source": str(r[3]),
            "content": str(r[4]),
            "chunk_count": int(r[5] or 0),
            "source_ref": str(r[6] or ""),
            "project_id": str(r[7] or ""),
            "source_path": str(r[8] or ""),
            "content_sha256": str(r[9] or ""),
            "structure": str(r[10] or ""),
            "ingest_status": str(r[11] or ""),
            "ingest_error": str(r[12] or ""),
            "truncated": bool(r[13]),
        }

    def find_project_document_states(self, project_id: str) -> dict[str, dict[str, Any]]:
        """项目内各附件的入库状态（含 failed/indexing），供控制台上传后状态提示。"""
        rows = self.db.query(
            "SELECT source_path, employee_id, id, chunk_count, ingest_status, ingest_error, "
            "truncated, updated_at FROM knowledge_document "
            "WHERE tenant_id = ? AND project_id = ? AND source = 'project_file' "
            "ORDER BY updated_at ASC, id ASC",
            (self.tenant_id, project_id),
        )
        out: dict[str, dict[str, Any]] = {}
        for source_path, employee_id, doc_id, chunk_count, status, error, truncated, _updated in rows:
            path = str(source_path)
            state = {
                "path": path,
                "employee_id": str(employee_id),
                "doc_id": str(doc_id),
                "chunk_count": int(chunk_count or 0),
                "ingest_status": str(status or ""),
                "ingest_error": str(error or ""),
                "truncated": bool(truncated),
            }
            # 同一路径多员工：ready 优先，否则取较新的记录（按 updated_at 升序覆盖）
            prev = out.get(path)
            if prev is not None and prev["ingest_status"] == "ready" and state["ingest_status"] != "ready":
                continue
            out[path] = state
        return out

    def list_project_documents(
        self, employee_id: str, project_id: str | None = None
    ) -> list[dict[str, Any]]:
        """某员工（可限定项目）已自动入库的附件文档。"""
        if project_id:
            rows = self.db.query(
                "SELECT source_path, chunk_count, id FROM knowledge_document "
                "WHERE tenant_id = ? AND employee_id = ? AND project_id = ? "
                "AND source = 'project_file' AND ingest_status = 'ready' ORDER BY created_at ASC",
                (self.tenant_id, employee_id, project_id),
            )
        else:
            rows = self.db.query(
                "SELECT source_path, chunk_count, id FROM knowledge_document "
                "WHERE tenant_id = ? AND employee_id = ? AND source = 'project_file' "
                "AND ingest_status = 'ready' ORDER BY created_at ASC",
                (self.tenant_id, employee_id),
            )
        return [
            {"path": str(r[0]), "chunk_count": int(r[1] or 0), "doc_id": str(r[2])}
            for r in rows
        ]

    def find_ingested_attachments(
        self, project_id: str, paths: list[str] | None = None
    ) -> dict[str, dict[str, Any]]:
        """按项目查询已入库附件（项目内任意员工）；供读取拦截与工作区标记用。"""
        rows = self.db.query(
            "SELECT source_path, employee_id, id, chunk_count FROM knowledge_document "
            "WHERE tenant_id = ? AND project_id = ? AND source = 'project_file' "
            "AND ingest_status = 'ready' AND chunk_count > 0",
            (self.tenant_id, project_id),
        )
        out: dict[str, dict[str, Any]] = {}
        wanted = set(paths) if paths else None
        for source_path, employee_id, doc_id, chunk_count in rows:
            path = str(source_path)
            if wanted is not None and path not in wanted:
                continue
            out[path] = {
                "path": path,
                "employee_id": str(employee_id),
                "doc_id": str(doc_id),
                "chunk_count": int(chunk_count or 0),
            }
        return out

    def has_project_documents(self, employee_id: str) -> bool:
        rows = self.db.query(
            "SELECT 1 FROM knowledge_document WHERE tenant_id = ? AND employee_id = ? "
            "AND source = 'project_file' AND ingest_status = 'ready' AND chunk_count > 0 LIMIT 1",
            (self.tenant_id, employee_id),
        )
        return bool(rows)

    def add_document(
        self, employee_id: str, filename: str, content: str, source: str = "upload"
    ) -> dict[str, Any]:
        """旧版整篇文档写入（历史数据/兼容用，不切片）。

        新上传与场景包请走 ``add_chunked_document``，与项目附件共用的结构切片管道对齐；
        历史整篇文档在下次重建索引时也会由 ``ensure_chunks`` 自动补齐切片。
        """
        now = datetime.now(timezone.utc).isoformat()
        doc_id = uuid.uuid4().hex
        self.db.execute(
            "INSERT INTO knowledge_document "
            "(id, employee_id, filename, content, source, created_at, updated_at, tenant_id) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (doc_id, employee_id, filename, content, source, now, now, self.tenant_id),
        )
        return {"id": doc_id, "filename": filename, "source": source, "chars": len(content)}

    def add_chunked_document(
        self,
        employee_id: str,
        filename: str,
        content: str,
        *,
        source: str = "upload",
        ingest_status: str = "ready",
        folder_id: str = "",
    ) -> dict[str, Any]:
        """按结构解析 + 切片落库（upload / pack 与 project_file 统一管道）。"""
        parsed = parse_content(filename, content)
        blocks = parsed.blocks
        if not blocks and content.strip():
            blocks = [Block(kind="text", text=content)]
        chunks, chunk_truncated = chunk_blocks_ex(blocks)
        if not chunks and content.strip():
            chunks = chunk_blocks([Block(kind="text", text=content)])
        return self.add_structured_document(
            employee_id,
            filename,
            content,
            blocks,
            source=source,
            chunks=chunks,
            ingest_status=ingest_status,
            truncated=bool(parsed.truncated or chunk_truncated),
            folder_id=folder_id,
        )

    def add_structured_document(
        self,
        employee_id: str,
        filename: str,
        content: str,
        blocks: list[Block],
        *,
        source: str = "project_file",
        source_ref: str = "",
        project_id: str = "",
        source_path: str = "",
        content_sha256: str = "",
        chunks: list[Chunk] | None = None,
        ingest_status: str = "indexing",
        truncated: bool = False,
        folder_id: str = "",
    ) -> dict[str, Any]:
        """落库项目附件文档 + 结构切片（一次 executemany），返回文档信息。"""
        now = datetime.now(timezone.utc).isoformat()
        doc_id = uuid.uuid4().hex
        sha = content_sha256 or hashlib.sha256(content.encode("utf-8")).hexdigest()
        structure = json.dumps(
            [
                {
                    "kind": b.kind, "text": b.text, "heading_path": b.heading_path,
                    "level": b.level, "locator": b.locator,
                }
                for b in blocks
            ],
            ensure_ascii=False,
        ) if blocks else ""
        chunk_list = chunks if chunks is not None else chunk_blocks(blocks)
        object_storage = get_knowledge_storage()
        storage_key = f"{self.tenant_id}/{employee_id}/{doc_id}.txt"
        object_storage.put(storage_key, content.encode("utf-8"), "text/plain; charset=utf-8")
        try:
            self.db.execute(
                "INSERT INTO knowledge_document "
                "(id, employee_id, filename, content, source, created_at, updated_at, tenant_id, "
                "content_sha256, source_ref, project_id, source_path, chunk_count, structure, "
                "ingest_status, truncated, folder_id, storage_key) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    doc_id, employee_id, filename, content, source, now, now, self.tenant_id,
                    sha, source_ref, project_id, source_path, len(chunk_list), structure,
                    ingest_status, 1 if truncated else 0, folder_id, storage_key,
                ),
            )
            self._insert_chunks(doc_id, chunk_list)
        except Exception:
            try:
                object_storage.delete(storage_key)
            except Exception:  # noqa: BLE001 - 保留原始数据库异常
                logger.warning("知识对象回滚清理失败 key=%s", storage_key, exc_info=True)
            raise
        return {
            "id": doc_id,
            "filename": filename,
            "source": source,
            "chars": len(content),
            "chunk_count": len(chunk_list),
            "content_sha256": sha,
            "storage_key": storage_key,
            "truncated": bool(truncated),
        }

    def set_ingest_state(self, doc_id: str, status: str, error: str = "") -> None:
        """更新项目附件入库状态（indexing / ready / failed）。"""
        self.db.execute(
            "UPDATE knowledge_document SET ingest_status = ?, ingest_error = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ?",
            (
                status, str(error or "")[:500], datetime.now(timezone.utc).isoformat(),
                doc_id, self.tenant_id,
            ),
        )

    def mark_project_document_failed(self, doc_id: str, error: str) -> None:
        """入库失败：清掉切片与向量，保留 failed 记录供控制台展示原因。"""
        vector_ids = self._vector_ids_for_docs([doc_id])
        doc = self.get_document(doc_id)
        self._delete_chunk_rows([doc_id])
        self.db.execute(
            "UPDATE knowledge_document SET chunk_count = 0, ingest_status = 'failed', "
            "ingest_error = ?, updated_at = ? WHERE id = ? AND tenant_id = ?",
            (str(error or "")[:500], datetime.now(timezone.utc).isoformat(), doc_id, self.tenant_id),
        )
        if doc is not None:
            self._delete_keyword_document(str(doc["employee_id"]), doc_id)
            if vector_ids:
                store = get_vector_store(db=self.db, tenant_id=self.tenant_id)
                self._delete_vector_ids(
                    store, self._collection(str(doc["employee_id"])), vector_ids
                )

    def delete_project_documents(
        self, project_id: str, source_path: str | None = None
    ) -> int:
        """项目文件删除/覆盖时清理对应切片（跨员工）。"""
        if not project_id:
            return 0
        if source_path is not None:
            rows = self.db.query(
                "SELECT id FROM knowledge_document WHERE tenant_id = ? AND project_id = ? "
                "AND source = 'project_file' AND source_path = ?",
                (self.tenant_id, project_id, source_path),
            )
        else:
            rows = self.db.query(
                "SELECT id FROM knowledge_document WHERE tenant_id = ? AND project_id = ? "
                "AND source = 'project_file'",
                (self.tenant_id, project_id),
            )
        count = 0
        for (doc_id,) in rows:
            if self.delete_document(str(doc_id)) is not None:
                count += 1
        return count

    def _insert_chunks(self, doc_id: str, chunks: list[Chunk]) -> None:
        if not chunks:
            return
        now = datetime.now(timezone.utc).isoformat()
        rows = [
            (
                f"{doc_id}:{chunk.ordinal}",
                self.tenant_id,
                doc_id,
                chunk.ordinal,
                chunk.kind,
                chunk.heading_path,
                chunk.locator,
                chunk.text,
                chunk.char_start,
                chunk.char_end,
                now,
            )
            for chunk in chunks
        ]
        self.db.executemany(
            "INSERT INTO knowledge_chunk "
            "(id, tenant_id, doc_id, ordinal, kind, heading_path, locator, text, "
            "char_start, char_end, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )

    def replace_source(self, employee_id: str, source: str, docs: list[tuple[str, str]]) -> int:
        """整体替换某来源（场景包重新导入时用），返回写入条数。"""
        old_rows = self.db.query(
            "SELECT id, storage_key FROM knowledge_document WHERE employee_id = ? AND source = ? AND tenant_id = ?",
            (employee_id, source, self.tenant_id),
        )
        old_ids = [str(r[0]) for r in old_rows]
        object_keys = [str(row[1]) for row in old_rows if row[1]]
        object_storage = get_knowledge_storage() if object_keys else None
        vector_ids = self._vector_ids_for_docs(old_ids)
        if old_ids:
            self._delete_chunk_rows(old_ids)
        self.db.execute(
            "DELETE FROM knowledge_document WHERE employee_id = ? AND source = ? AND tenant_id = ?",
            (employee_id, source, self.tenant_id),
        )
        if object_storage is not None:
            for object_key in object_keys:
                try:
                    object_storage.delete(object_key)
                except Exception:  # noqa: BLE001 - 孤儿对象由后续清理任务处理
                    logger.warning("知识对象清理失败 key=%s", object_key, exc_info=True)
        if vector_ids:
            store = get_vector_store(db=self.db, tenant_id=self.tenant_id)
            self._delete_vector_ids(store, self._collection(employee_id), vector_ids)
        for old_id in old_ids:
            self._delete_keyword_document(employee_id, old_id)
        for filename, content in docs:
            doc = self.add_chunked_document(
                employee_id, filename, content, source=source, ingest_status="ready"
            )
            try:
                keyword_index.index_document(
                    self.db,
                    self._collection(employee_id),
                    doc["id"],
                    self._keyword_entries_for_doc(
                        doc["id"], filename, str(content)
                    ),
                )
            except Exception:  # noqa: BLE001 - 关键词索引失败不阻断导入
                logger.warning("关键词索引写入失败 doc_id=%s", doc.get("id"), exc_info=True)
        return len(docs)

    def delete_document(self, doc_id: str) -> str | None:
        doc = self.get_document(doc_id)
        if doc is None:
            return None
        vector_ids = self._vector_ids_for_docs([doc_id])
        employee_id = str(doc["employee_id"])
        storage_key = str(doc.get("storage_key") or "")
        self._delete_chunk_rows([doc_id])
        self.db.execute(
            "DELETE FROM knowledge_document WHERE id = ? AND tenant_id = ?",
            (doc_id, self.tenant_id),
        )
        self._delete_keyword_document(employee_id, doc_id)
        if storage_key:
            try:
                get_knowledge_storage().delete(storage_key)
            except Exception:  # noqa: BLE001 - 对象清理失败不回滚已删除的知识记录
                logger.warning("知识对象删除失败 key=%s", storage_key, exc_info=True)
        if vector_ids:
            store = get_vector_store(db=self.db, tenant_id=self.tenant_id)
            self._delete_vector_ids(store, self._collection(employee_id), vector_ids)
        return employee_id

    def _delete_chunk_rows(self, doc_ids: list[str]) -> None:
        for doc_id in doc_ids:
            self.db.execute(
                "DELETE FROM knowledge_chunk WHERE tenant_id = ? AND doc_id = ?",
                (self.tenant_id, doc_id),
            )

    def _vector_ids_for_docs(self, doc_ids: list[str]) -> list[str]:
        """文档对应的向量 id（旧版整篇向量 id=doc_id；切片向量 id=doc_id:序号）。"""
        ids: list[str] = []
        for doc_id in doc_ids:
            ids.append(doc_id)
            rows = self.db.query(
                "SELECT id FROM knowledge_chunk WHERE tenant_id = ? AND doc_id = ?",
                (self.tenant_id, doc_id),
            )
            ids.extend(str(r[0]) for r in rows)
        return list(dict.fromkeys(ids))

    @staticmethod
    def _delete_vector_ids(store: Any, collection: str, ids: list[str]) -> None:
        delete = getattr(store, "delete_ids", None)
        if not callable(delete):
            return
        try:
            delete(collection, list(dict.fromkeys(ids)))
        except Exception:  # noqa: BLE001 - 清理失败不阻断主流程，重建会兜底
            return

    # -------------------------------------------------------------- chunks
    def list_chunks(self, doc_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id, ordinal, kind, heading_path, locator, text, char_start, char_end "
            "FROM knowledge_chunk WHERE tenant_id = ? AND doc_id = ? ORDER BY ordinal ASC",
            (self.tenant_id, doc_id),
        )
        return [
            {
                "id": str(r[0]),
                "ordinal": int(r[1]),
                "kind": str(r[2]),
                "heading_path": str(r[3]),
                "locator": str(r[4]),
                "text": str(r[5]),
                "char_start": int(r[6] or 0),
                "char_end": int(r[7] or 0),
            }
            for r in rows
        ]

    def count_chunks(self, employee_id: str) -> int:
        rows = self.db.query(
            "SELECT COUNT(*) FROM knowledge_chunk c "
            "JOIN knowledge_document d ON d.id = c.doc_id AND d.tenant_id = c.tenant_id "
            "WHERE c.tenant_id = ? AND d.employee_id = ?",
            (self.tenant_id, employee_id),
        )
        return int(rows[0][0]) if rows else 0

    def _ensure_doc_chunks(self, doc_id: str, filename: str, content: str, structure: str) -> None:
        count_rows = self.db.query(
            "SELECT COUNT(*) FROM knowledge_chunk WHERE tenant_id = ? AND doc_id = ?",
            (self.tenant_id, doc_id),
        )
        existing = int(count_rows[0][0]) if count_rows else 0
        if existing > 0:
            return
        blocks = blocks_from_json(structure)
        if not blocks:
            parsed = parse_content(filename, content)
            blocks = parsed.blocks
        if not blocks and content.strip():
            blocks = [Block(kind="text", text=content)]
        chunks, chunk_truncated = chunk_blocks_ex(blocks)
        if not chunks and content.strip():
            chunks = chunk_blocks([Block(kind="text", text=content)])
        if chunks:
            self._insert_chunks(doc_id, chunks)
        truncate_flag = 1 if chunk_truncated else 0
        if structure:
            self.db.execute(
                "UPDATE knowledge_document SET chunk_count = ?, "
                "truncated = CASE WHEN ? = 1 THEN 1 ELSE truncated END, updated_at = ? "
                "WHERE id = ? AND tenant_id = ?",
                (
                    len(chunks), truncate_flag, datetime.now(timezone.utc).isoformat(),
                    doc_id, self.tenant_id,
                ),
            )
        else:
            updated_structure = json.dumps(
                [
                    {
                        "kind": b.kind, "text": b.text, "heading_path": b.heading_path,
                        "level": b.level, "locator": b.locator,
                    }
                    for b in blocks
                ],
                ensure_ascii=False,
            ) if blocks else ""
            self.db.execute(
                "UPDATE knowledge_document SET chunk_count = ?, structure = ?, "
                "truncated = CASE WHEN ? = 1 THEN 1 ELSE truncated END, updated_at = ? "
                "WHERE id = ? AND tenant_id = ?",
                (
                    len(chunks), updated_structure, truncate_flag,
                    datetime.now(timezone.utc).isoformat(), doc_id, self.tenant_id,
                ),
            )

    def ensure_chunks(self, employee_id: str, *, rechunk: bool = False) -> int:
        """为员工全部知识文档补切片；rechunk=True 时按当前配置重切。

        pack / upload / project_file 统一走结构切片；历史整篇文档在首次重建时补齐。
        """
        rows = self.db.query(
            "SELECT id, filename, content, structure FROM knowledge_document "
            "WHERE employee_id = ? AND tenant_id = ? "
            "AND (source <> 'project_file' OR ingest_status = 'ready') "
            "ORDER BY created_at ASC, id ASC",
            (employee_id, self.tenant_id),
        )
        total = 0
        for doc_id, filename, content, structure in rows:
            doc_id, filename, content = str(doc_id), str(filename), str(content or "")
            structure_text = str(structure or "")
            if rechunk:
                self._delete_chunk_rows([doc_id])
                blocks = blocks_from_json(structure_text)
                if not blocks:
                    blocks = parse_content(filename, content).blocks
                if not blocks and content.strip():
                    blocks = [Block(kind="text", text=content)]
                chunks, chunk_truncated = chunk_blocks_ex(blocks)
                if not chunks and content.strip():
                    chunks = chunk_blocks([Block(kind="text", text=content)])
                self._insert_chunks(doc_id, chunks)
                self.db.execute(
                    "UPDATE knowledge_document SET chunk_count = ?, "
                    "truncated = CASE WHEN ? = 1 THEN 1 ELSE truncated END, updated_at = ? "
                    "WHERE id = ? AND tenant_id = ?",
                    (
                        len(chunks), 1 if chunk_truncated else 0,
                        datetime.now(timezone.utc).isoformat(), doc_id, self.tenant_id,
                    ),
                )
            else:
                self._ensure_doc_chunks(doc_id, filename, content, structure_text)
            count_rows = self.db.query(
                "SELECT COUNT(*) FROM knowledge_chunk WHERE tenant_id = ? AND doc_id = ?",
                (self.tenant_id, doc_id),
            )
            total += int(count_rows[0][0]) if count_rows else 0
        return total

    def read_chunks(
        self,
        employee_id: str,
        *,
        doc_id: str = "",
        file: str = "",
        start: int = 0,
        limit: int = 3,
        max_chars: int = 4000,
    ) -> dict[str, Any]:
        """连续读取文档切片（kb.read 工具用）。"""
        doc: dict[str, Any] | None = None
        if doc_id:
            doc = self.get_document(doc_id)
            if doc is not None and doc["employee_id"] != employee_id:
                doc = None
        elif file:
            rows = self.db.query(
                "SELECT id FROM knowledge_document WHERE tenant_id = ? AND employee_id = ? "
                "AND filename = ? ORDER BY updated_at DESC, id DESC LIMIT 1",
                (self.tenant_id, employee_id, file),
            )
            if rows:
                doc = self.get_document(str(rows[0][0]))
        if doc is None or doc["ingest_status"] in ("indexing", "failed"):
            return {"error": "文档不存在、不属于当前员工，或尚未完成入库"}
        if doc["source"] == "project_file" and doc["ingest_status"] != "ready":
            return {"error": "文档尚未完成入库"}
        chunks = self.list_chunks(doc["id"])
        if not chunks:
            return {
                "error": "该文档尚未切片，请先在知识库执行重建索引",
                "doc_id": doc["id"],
                "file": doc["filename"],
            }
        total = len(chunks)
        start_idx = max(0, int(start))
        if start_idx >= total:
            return {
                "doc_id": doc["id"],
                "file": doc["filename"],
                "chunks": [],
                "text": "",
                "next_chunk": None,
                "total_chunks": total,
            }
        picked: list[dict[str, Any]] = []
        used = 0
        max_count = max(1, int(limit))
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
            "file": doc["filename"],
            "chunks": [
                {
                    "ordinal": item["ordinal"],
                    "kind": item["kind"],
                    "heading_path": item["heading_path"],
                    "locator": item["locator"],
                    "text": item["text"],
                }
                for item in picked
            ],
            "text": "\n\n".join(item["text"] for item in picked),
            "next_chunk": next_ordinal if next_ordinal < total else None,
            "total_chunks": total,
            "truncated": bool(doc.get("truncated")),
        }

    # --------------------------------------------------------------- search
    def search(
        self,
        employee_id: str,
        query: str,
        top_k: int = 5,
        max_chars: int = 1200,
        trace: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """知识库检索：向量 + BM25 关键词混合检索（RRF 融合），可选重排。

        向量路负责语义召回，关键词路（FTS5）负责专有名词、型号、精确词召回；
        任一路失败时自动降级为另一路（关键词是增强能力，失败不影响向量检索）；
        两路都失败才抛出向量异常。``trace`` 传入 dict 时写入链路统计。
        """
        started = time.perf_counter()
        t = trace if trace is not None else {}

        def _mark(**values: Any) -> None:
            t.update(values)

        limit = max(1, int(top_k or 5))
        collection = self._collection(employee_id)
        store = get_vector_store(db=self.db, tenant_id=self.tenant_id)
        settings_store = RetrievalSettingsStore(self.db)
        hybrid_enabled = settings_store.hybrid()["enabled"]
        rerank_cfg = settings_store.rerank_internal()

        if not hybrid_enabled:
            results = self._search_vector(store, collection, query, limit, max_chars)
            _mark(
                strategy="vector",
                reason="hybrid_disabled",
                vector_hits=len(results),
                keyword_hits=0,
                fused_hits=0,
                returned=len(results),
                top_k=limit,
                hybrid=False,
                rerank=False,
                rerank_status="disabled",
                elapsed_ms=round((time.perf_counter() - started) * 1000, 2),
            )
            return results

        candidates = max(limit * 2, MIN_CANDIDATES)
        vector_results: list[dict[str, Any]] = []
        keyword_results: list[dict[str, Any]] = []
        vector_error: Exception | None = None
        keyword_error: Exception | None = None
        try:
            vector_results = self._search_vector(
                store, collection, query, candidates, max_chars
            )
        except Exception as exc:  # noqa: BLE001 - 向量路失败时尝试关键词路降级
            vector_error = exc
        try:
            keyword_results = self._search_keyword(
                self.db, collection, query, candidates, max_chars
            )
        except Exception as exc:  # noqa: BLE001 - 关键词索引是增强能力
            keyword_error = exc
            logger.warning("关键词检索失败，本次仅使用向量结果: %s", exc)

        if vector_error is not None and not keyword_results:
            _mark(
                strategy="error",
                reason="vector_error",
                vector_error=str(vector_error),
                vector_hits=0,
                keyword_hits=0,
                fused_hits=0,
                returned=0,
                top_k=limit,
                hybrid=True,
                rerank=False,
                rerank_status="disabled",
                elapsed_ms=round((time.perf_counter() - started) * 1000, 2),
            )
            raise vector_error

        fused = rrf_fuse(vector_results, keyword_results, candidates)
        rerank_active = bool(rerank_cfg["enabled"] and rerank_cfg["api_url"])
        reranked = False
        if fused and rerank_active:
            results = reranker.rerank(
                query,
                fused,
                limit,
                api_url=rerank_cfg["api_url"],
                api_key=rerank_cfg.get("api_key", ""),
                model=rerank_cfg["model"],
                timeout=rerank_cfg["timeout"],
                trace=t,
            )
            reranked = t.get("rerank_status") == "applied"
        else:
            results = fused[:limit]
            _mark(rerank_status="disabled" if not rerank_active else "skipped")

        if vector_error is not None:
            strategy, reason = "keyword", "vector_error"
        elif keyword_error is not None:
            strategy, reason = "vector", "keyword_error"
        else:
            strategy, reason = ("hybrid+rerank" if reranked else "hybrid"), None
        _mark(
            strategy=strategy,
            reason=reason,
            vector_hits=len(vector_results),
            keyword_hits=len(keyword_results),
            fused_hits=len(fused),
            returned=len(results),
            top_k=limit,
            hybrid=True,
            rerank=rerank_active,
            elapsed_ms=round((time.perf_counter() - started) * 1000, 2),
        )
        if vector_error is not None:
            _mark(vector_error=str(vector_error))
        if keyword_error is not None:
            _mark(keyword_error=str(keyword_error))
        return results

    def _search_vector(
        self,
        store: Any,
        collection: str,
        query: str,
        top_k: int,
        max_chars: int,
    ) -> list[dict[str, Any]]:
        """向量路召回：返回统一片段结构（含章节路径/定位），兼容旧版整篇向量。"""
        from cangqing_product.runtime.kernel.llm.embeddings import embed_one

        hits = store.search(collection, embed_one(query, db=self.db), top_k=top_k)
        out: list[dict[str, Any]] = []
        for hit in hits:
            payload = hit.get("payload") or {}
            file = str(payload.get("file") or "")
            doc_id = str(payload.get("doc_id") or "")
            chunk_no = payload.get("chunk")
            kind = str(payload.get("kind") or "text")
            heading = str(payload.get("heading_path") or "")
            locator = str(payload.get("locator") or "")
            text = ""
            if chunk_no is not None:
                rows = self.db.query(
                    "SELECT text, kind, heading_path, locator FROM knowledge_chunk "
                    "WHERE tenant_id = ? AND doc_id = ? AND ordinal = ?",
                    (self.tenant_id, doc_id, int(chunk_no)),
                )
                if rows:
                    text = str(rows[0][0])
                    kind = str(rows[0][1] or kind)
                    heading = str(rows[0][2] or heading)
                    locator = str(rows[0][3] or locator)
            if not text:
                text = str(payload.get("text") or "")
            out.append(
                {
                    "id": str(hit.get("id") or ""),
                    "score": round(float(hit.get("score") or 0.0), 4),
                    "file": file,
                    "doc_id": doc_id if chunk_no is not None else "",
                    "chunk": int(chunk_no) if chunk_no is not None else None,
                    "kind": kind,
                    "heading_path": heading,
                    "locator": locator,
                    "text": text[:max_chars],
                    "total_chars": len(text),
                }
            )
        return out

    @staticmethod
    def _search_keyword(
        db: Any,
        collection: str,
        query: str,
        top_k: int,
        max_chars: int,
    ) -> list[dict[str, Any]]:
        """关键词路召回（BM25）：返回与向量路一致的片段结构。"""
        rows = keyword_index.search(db, collection, query, top_k=top_k)
        out: list[dict[str, Any]] = []
        for row in rows:
            chunk_index = row.get("chunk_index")
            content = str(row.get("content") or "")
            out.append(
                {
                    "id": str(row.get("entry_id") or ""),
                    "score": round(float(row.get("score") or 0.0), 4),
                    "file": str(row.get("filename") or ""),
                    "doc_id": (
                        str(row.get("doc_id") or "")
                        if chunk_index is not None
                        else ""
                    ),
                    "chunk": int(chunk_index) if chunk_index is not None else None,
                    "kind": str(row.get("kind") or "text"),
                    "heading_path": str(row.get("heading_path") or ""),
                    "locator": str(row.get("locator") or ""),
                    "text": content[:max_chars],
                    "total_chars": len(content),
                }
            )
        return out

    # -------------------------------------------------------- keyword index
    def _delete_keyword_document(self, employee_id: str, doc_id: str) -> None:
        try:
            keyword_index.delete_document(
                self.db, self._collection(employee_id), doc_id
            )
        except Exception:  # noqa: BLE001 - 关键词索引清理失败不阻断主流程
            logger.warning("关键词索引删除失败 doc_id=%s", doc_id, exc_info=True)

    def sync_keyword(self, employee_id: str) -> int:
        """按 DB 重建某员工 collection 的关键词索引；失败静默降级为纯向量。"""
        try:
            self.ensure_chunks(employee_id)
            entries = self._keyword_entries(employee_id)
            ok = keyword_index.index_collection(
                self.db, self._collection(employee_id), entries
            )
            return len(entries) if ok else 0
        except Exception:  # noqa: BLE001 - 关键词索引是增强能力
            logger.warning("关键词索引同步失败 employee=%s", employee_id, exc_info=True)
            return 0

    def _keyword_entries_for_doc(
        self, doc_id: str, filename: str, content: str = ""
    ) -> list[dict[str, Any]]:
        entries = [
            {
                "entry_id": chunk["id"],
                "doc_id": doc_id,
                "chunk_index": chunk["ordinal"],
                "filename": filename,
                "kind": chunk["kind"],
                "heading_path": chunk["heading_path"],
                "locator": chunk["locator"],
                "content": chunk["text"],
            }
            for chunk in self.list_chunks(doc_id)
        ]
        if not entries and content.strip():
            entries.append(
                {
                    "entry_id": doc_id,
                    "doc_id": doc_id,
                    "chunk_index": None,
                    "filename": filename,
                    "kind": "text",
                    "heading_path": "",
                    "locator": "",
                    "content": content,
                }
            )
        return entries

    def _keyword_entries(self, employee_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id, filename, content FROM knowledge_document "
            "WHERE tenant_id = ? AND employee_id = ? "
            "AND (source <> 'project_file' OR ingest_status = 'ready') "
            "ORDER BY created_at ASC, id ASC",
            (self.tenant_id, employee_id),
        )
        entries: list[dict[str, Any]] = []
        for doc_id, filename, content in rows:
            entries.extend(
                self._keyword_entries_for_doc(
                    str(doc_id), str(filename or ""), str(content or "")
                )
            )
        return entries

    # -------------------------------------------------------------- vectors
    def index_document_vectors(self, employee_id: str, doc_id: str) -> int:
        """增量索引单篇文档：切片 → 向量 upsert + 关键词索引。

        上传新文档时使用，避免整员工 collection 全量重建导致的多余嵌入开销。
        """
        from cangqing_product.runtime.kernel.llm.embeddings import embed_texts

        rows = self.db.query(
            "SELECT id, filename, content, structure, source, ingest_status "
            "FROM knowledge_document WHERE id = ? AND tenant_id = ? AND employee_id = ?",
            (doc_id, self.tenant_id, employee_id),
        )
        if not rows:
            return 0
        doc_id, filename, content, structure, source, ingest_status = rows[0]
        doc_id = str(doc_id)
        filename = str(filename or "")
        content = str(content or "")
        if str(source or "") == "project_file" and str(ingest_status or "") != "ready":
            return 0
        self._ensure_doc_chunks(doc_id, filename, content, str(structure or ""))
        chunks = self.list_chunks(doc_id)
        if not chunks:
            self._delete_keyword_document(employee_id, doc_id)
            return 0
        texts = [
            _embed_text(
                filename,
                {"heading_path": chunk["heading_path"], "text": chunk["text"]},
            )
            for chunk in chunks
        ]
        vectors: list[list[float]] = []
        for start in range(0, len(texts), EMBED_BATCH_SIZE):
            vectors.extend(embed_texts(texts[start:start + EMBED_BATCH_SIZE], db=self.db))
        collection = self._collection(employee_id)
        store = get_vector_store(db=self.db, tenant_id=self.tenant_id)
        ids = [chunk["id"] for chunk in chunks]
        payloads = [
            {
                "file": filename,
                "doc_id": doc_id,
                "chunk": chunk["ordinal"],
                "kind": chunk["kind"],
                "heading_path": chunk["heading_path"],
                "locator": chunk["locator"],
                "text": chunk["text"],
                "tenant_id": self.tenant_id,
                "employee_id": employee_id,
            }
            for chunk in chunks
        ]
        old_ids = self._vector_ids_for_docs([doc_id])
        if old_ids:
            self._delete_vector_ids(store, collection, old_ids)
        self._upsert_batched(store, collection, ids, vectors, payloads)
        try:
            keyword_index.index_document(
                self.db,
                collection,
                doc_id,
                self._keyword_entries_for_doc(doc_id, filename, content),
            )
        except Exception:  # noqa: BLE001 - 关键词索引是增强能力
            logger.warning("关键词索引写入失败 doc_id=%s", doc_id, exc_info=True)
        return len(chunks)

    def rebuild_vectors(self, employee_id: str, *, rechunk: bool = False) -> int:
        """删除 collection → 按切片全量重建；无文档时只清空。返回文档数。"""
        from cangqing_product.runtime.kernel.llm.embeddings import embed_texts

        rows = self.db.query(
            "SELECT id, filename, content, source, structure FROM knowledge_document "
            "WHERE employee_id = ? AND tenant_id = ? "
            "AND (source <> 'project_file' OR ingest_status = 'ready') "
            "ORDER BY created_at ASC, id ASC",
            (employee_id, self.tenant_id),
        )
        if not rows:
            # 兼容 003 之前导入的旧数据：没有 DB 文档时不要清空已有向量。
            return 0
        self.ensure_chunks(employee_id, rechunk=rechunk)
        collection = self._collection(employee_id)
        store = get_vector_store(db=self.db, tenant_id=self.tenant_id)

        ids: list[str] = []
        texts: list[str] = []
        payloads: list[dict[str, Any]] = []
        for doc_id, filename, content, source, _structure in rows:
            doc_id, filename, content = str(doc_id), str(filename), str(content or "")
            # pack / upload / project_file 统一按切片索引
            for chunk in self.list_chunks(doc_id):
                ids.append(chunk["id"])
                texts.append(
                    _embed_text(
                        filename,
                        {
                            "heading_path": chunk["heading_path"],
                            "text": chunk["text"],
                        },
                    )
                )
                payloads.append(
                    {
                        "file": filename,
                        "doc_id": doc_id,
                        "chunk": chunk["ordinal"],
                        "kind": chunk["kind"],
                        "heading_path": chunk["heading_path"],
                        "locator": chunk["locator"],
                        "text": chunk["text"],
                        "tenant_id": self.tenant_id,
                        "employee_id": employee_id,
                    }
                )
        if not ids:
            return len(rows)
        vectors: list[list[float]] = []
        for start in range(0, len(texts), EMBED_BATCH_SIZE):
            vectors.extend(embed_texts(texts[start:start + EMBED_BATCH_SIZE], db=self.db))
        # 先调用外部嵌入服务，成功后再动旧索引。Ollama/网络故障时保留仍可
        # 检索的旧向量，避免一次失败的重建造成知识检索整体不可用。
        # 全量重建必须先清空旧索引：切换嵌入模型后向量维度可能变化，Qdrant
        # 不能复用旧 collection；删除文档后也不能留下仍可检索的孤儿向量。
        delete = getattr(store, "delete_collection", None)
        if callable(delete):
            delete(collection)
        self._upsert_batched(store, collection, ids, vectors, payloads)
        self.sync_keyword(employee_id)
        return len(rows)

    @staticmethod
    def _upsert_batched(
        store: Any,
        collection: str,
        ids: list[str],
        vectors: list[list[float]],
        payloads: list[dict[str, Any]],
        batch_size: int = 128,
    ) -> None:
        """分批 upsert：Qdrant 单次请求体不宜过大（上千切片会超限）。"""
        for start in range(0, len(ids), batch_size):
            store.upsert(
                collection,
                ids[start:start + batch_size],
                vectors[start:start + batch_size],
                payloads[start:start + batch_size],
            )

    def rebuild_all_vectors(self) -> tuple[int, int]:
        """重建所有有知识文档的员工索引，返回 (员工数, 文档数)。"""
        rows = self.db.query(
            "SELECT DISTINCT employee_id FROM knowledge_document WHERE tenant_id = ?",
            (self.tenant_id,),
        )
        total = 0
        for (employee_id,) in rows:
            total += self.rebuild_vectors(str(employee_id))
        return len(rows), total


def _embed_text(filename: str, chunk: dict[str, Any]) -> str:
    from cangqing_product.runtime.kernel.knowledge.chunker import embed_text_for_chunk

    return embed_text_for_chunk(filename, chunk)


__all__ = ["KnowledgeStore", "chunk_blocks", "load_chunk_config"]
