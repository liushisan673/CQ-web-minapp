"""大附件自动入库：项目工作区文件 → 结构解析 → 切片 → 知识库向量。

触发规则（在发送消息时同步执行，调用方放到线程里避免阻塞事件循环）：
- 文件大小超过阈值（``CQ_KB_AUTO_INGEST_MB``，默认 1MB）→ 抽取文本、按结构切片、
  写入 knowledge_document / knowledge_chunk 与向量库；
- 同一项目路径 + 相同文本哈希 → 复用已有切片，不重复嵌入；
- 文件内容变化 → 覆盖旧文档（清理旧切片与向量）；
- 入库状态：indexing → ready / failed。只有 ready 才会拦截 project.read_file；
  失败时清掉切片与向量并记录原因（不阻断对话，回退为原文件读取）。
- 仅 source='project_file' 走切片；pack / upload 知识文档保持原有整篇向量逻辑。
"""

from __future__ import annotations

import hashlib
import logging
import os
from typing import Any

from cangqing_product.runtime.kernel.knowledge.chunker import (
    chunk_blocks_ex,
    embed_text_for_chunk,
)
from cangqing_product.runtime.kernel.knowledge.parsing import parse_file
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.tenant import resolve_tenant_id, tenant_collection

logger = logging.getLogger("cangqing_product.runtime.kernel.knowledge.ingest")

DEFAULT_AUTO_INGEST_MB = 1.0
_MAX_INGEST_BYTES = 20 * 1024 * 1024
_EMBED_BATCH_SIZE = 32
_ATTACHMENT_MARKER = "[已上传附件]"


class _IngestConflict(RuntimeError):
    """同一路径正在被并发入库；不应把对方的文档标记为失败。"""


def auto_ingest_threshold_bytes() -> int:
    """自动入库阈值（字节）；环境变量 CQ_KB_AUTO_INGEST_MB 可调。"""
    raw = os.environ.get("CQ_KB_AUTO_INGEST_MB", "").strip()
    if not raw:
        return int(DEFAULT_AUTO_INGEST_MB * 1024 * 1024)
    try:
        value = float(raw)
    except ValueError:
        value = DEFAULT_AUTO_INGEST_MB
    return max(0, int(value * 1024 * 1024))


def parse_attachment_paths(message: str) -> list[str]:
    """从消息文本的 ``[已上传附件]`` 清单中解析附件路径（兼容未传结构化字段的客户端）。"""
    lines = str(message or "").splitlines()
    paths: list[str] = []
    index = 0
    while index < len(lines):
        if lines[index].strip() == _ATTACHMENT_MARKER:
            index += 1
            while index < len(lines):
                stripped = lines[index].strip()
                if not stripped:
                    break
                if not stripped.startswith("- "):
                    break
                path = stripped[2:].strip()
                if path:
                    paths.append(path)
                index += 1
            continue
        index += 1
    return list(dict.fromkeys(paths))


def resolve_attachment_paths(
    explicit: list[str] | None, message: str
) -> list[str]:
    if explicit:
        items = [str(item).strip() for item in explicit if str(item).strip()]
        if items:
            return list(dict.fromkeys(items))
    return parse_attachment_paths(message)


def _is_unique_violation(exc: Exception) -> bool:
    text = str(exc).lower()
    return (
        type(exc).__name__ in ("IntegrityError", "UniqueViolation")
        or "unique" in text
        or "duplicate key" in text
    )


def _mark_failed(
    kb: Any,
    *,
    employee_id: str,
    project_id: str,
    rel_path: str,
    content_sha: str,
    error: str,
) -> None:
    """失败时记录 failed 状态（清理切片/向量），不影响下一次重试。"""
    try:
        existing = kb.find_project_document(employee_id, project_id, rel_path)
        if existing is not None:
            kb.mark_project_document_failed(existing["id"], error)
            return
        doc = kb.add_structured_document(
            employee_id,
            rel_path,
            "",
            [],
            source="project_file",
            source_ref=f"project:{project_id}/{rel_path}",
            project_id=project_id,
            source_path=rel_path,
            content_sha256=content_sha,
            chunks=[],
            ingest_status="failed",
        )
        kb.set_ingest_state(doc["id"], "failed", error)
    except Exception:  # noqa: BLE001 - 记录失败状态失败不影响主流程
        logger.exception("记录入库失败状态异常: project=%s path=%s", project_id, rel_path)


def ingest_project_file(
    db: Database,
    *,
    tenant_id: str,
    employee_id: str,
    project_id: str,
    rel_path: str,
) -> dict[str, Any]:
    """把项目工作区里的单个文件入库（同步，调用方负责放线程）。"""
    from cangqing_product.runtime.kernel.knowledge import KnowledgeStore
    from cangqing_product.runtime.kernel.knowledge.chunker import Chunk
    from cangqing_product.runtime.kernel.projects import ProjectStore
    from cangqing_product.runtime.kernel.llm.embeddings import embed_texts
    from cangqing_product.runtime.storage.vector import get_vector_store

    tenant = resolve_tenant_id(tenant_id, db)
    kb = KnowledgeStore(db, tenant_id=tenant)
    content_sha = ""
    try:
        rows = db.query(
            "SELECT size FROM project_file WHERE tenant_id = ? AND project_id = ? AND path = ?",
            (tenant, project_id, rel_path),
        )
        if not rows:
            raise ValueError("附件不存在于项目工作区")
        size = int(rows[0][0] or 0)
        if size > _MAX_INGEST_BYTES:
            raise ValueError("附件超过 20MB，无法解析入库")

        project_store = ProjectStore(db, tenant_id=tenant)
        target = project_store.file_path(project_id, rel_path)
        raw = target.read_bytes()
        parsed = parse_file(rel_path, raw)
        if not parsed.has_content():
            raise ValueError("未抽取到有效文本（可能为扫描件或空白文档）")
        content = parsed.full_text
        content_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()

        existing = kb.find_project_document(employee_id, project_id, rel_path)
        if existing is not None:
            if (
                existing["ingest_status"] == "ready"
                and existing["content_sha256"] == content_sha
                and existing["chunk_count"] > 0
            ):
                chunks = kb.list_chunks(existing["id"])
                if chunks:
                    return {
                        "ok": True,
                        "path": rel_path,
                        "size": size,
                        "doc_id": existing["id"],
                        "chunks": len(chunks),
                        "reused": True,
                        "truncated": bool(existing.get("truncated")),
                    }
            kb.delete_document(existing["id"])

        chunk_list: list[Chunk]
        chunk_list, chunk_truncated = chunk_blocks_ex(parsed.blocks)
        truncated = bool(parsed.truncated or chunk_truncated)
        try:
            doc = kb.add_structured_document(
                employee_id,
                rel_path,
                content,
                parsed.blocks,
                source="project_file",
                source_ref=f"project:{project_id}/{rel_path}",
                project_id=project_id,
                source_path=rel_path,
                content_sha256=content_sha,
                chunks=chunk_list,
                ingest_status="indexing",
                truncated=truncated,
            )
        except Exception as exc:  # noqa: BLE001 - 并发同路径入库
            if _is_unique_violation(exc):
                again = kb.find_project_document(employee_id, project_id, rel_path)
                if (
                    again is not None
                    and again["ingest_status"] == "ready"
                    and again["content_sha256"] == content_sha
                ):
                    chunks_now = kb.list_chunks(again["id"])
                    if chunks_now:
                        return {
                            "ok": True,
                            "path": rel_path,
                            "size": size,
                            "doc_id": again["id"],
                            "chunks": len(chunks_now),
                            "reused": True,
                            "truncated": bool(again.get("truncated")),
                        }
                raise _IngestConflict("该附件正在入库中，请稍后重试") from exc
            raise

        doc_id = str(doc["id"])
        chunks = kb.list_chunks(doc_id)
        if chunks:
            texts = [embed_text_for_chunk(rel_path, chunk) for chunk in chunks]
            vectors: list[list[float]] = []
            for start in range(0, len(texts), _EMBED_BATCH_SIZE):
                vectors.extend(
                    embed_texts(texts[start:start + _EMBED_BATCH_SIZE], db=db)
                )
            ids = [chunk["id"] for chunk in chunks]
            payloads = [
                {
                    "file": rel_path,
                    "doc_id": doc_id,
                    "chunk": chunk["ordinal"],
                    "kind": chunk["kind"],
                    "heading_path": chunk["heading_path"],
                    "locator": chunk["locator"],
                    "text": chunk["text"],
                    "tenant_id": tenant,
                    "employee_id": employee_id,
                }
                for chunk in chunks
            ]
            store = get_vector_store(db=db, tenant_id=tenant)
            kb._upsert_batched(store, kb._collection(employee_id), ids, vectors, payloads)
            try:
                from cangqing_product.runtime.kernel.knowledge import keyword_index

                keyword_index.index_document(
                    db,
                    tenant_collection(tenant, employee_id),
                    doc_id,
                    [
                        {
                            "entry_id": chunk["id"],
                            "doc_id": doc_id,
                            "chunk_index": chunk["ordinal"],
                            "filename": rel_path,
                            "kind": chunk["kind"],
                            "heading_path": chunk["heading_path"],
                            "locator": chunk["locator"],
                            "content": chunk["text"],
                        }
                        for chunk in chunks
                    ],
                )
            except Exception:  # noqa: BLE001 - 关键词索引失败不阻断入库，检索退化为纯向量
                logger.warning("关键词索引写入失败 doc_id=%s", doc_id, exc_info=True)
        kb.set_ingest_state(doc_id, "ready")
        return {
            "ok": True,
            "path": rel_path,
            "size": size,
            "doc_id": doc_id,
            "chunks": len(chunks),
            "reused": False,
            "truncated": truncated,
        }
    except _IngestConflict:
        raise
    except Exception as exc:  # noqa: BLE001 - 失败记录状态后交由上层降级
        _mark_failed(
            kb,
            employee_id=employee_id,
            project_id=project_id,
            rel_path=rel_path,
            content_sha=content_sha,
            error=str(exc)[:200] or type(exc).__name__,
        )
        raise


def prepare_message(
    db: Database,
    *,
    tenant_id: str | None,
    employee_id: str,
    project_id: str,
    message: str,
    attachments: list[str] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """发送消息前：超过阈值的附件同步入库，并在消息末尾追加知识库使用说明。

    返回 ``(新消息文本, 入库结果列表)``；失败不影响主流程。
    """
    if not project_id or not employee_id:
        return message, []
    paths = resolve_attachment_paths(attachments, message)
    if not paths:
        return message, []
    tenant = resolve_tenant_id(tenant_id, db)
    threshold = auto_ingest_threshold_bytes()

    results: list[dict[str, Any]] = []
    for path in paths:
        rows = db.query(
            "SELECT size FROM project_file WHERE tenant_id = ? AND project_id = ? AND path = ?",
            (tenant, project_id, path),
        )
        if not rows:
            continue
        size = int(rows[0][0] or 0)
        if size <= threshold or size <= 0:
            continue
        try:
            result = ingest_project_file(
                db,
                tenant_id=tenant,
                employee_id=employee_id,
                project_id=project_id,
                rel_path=path,
            )
        except Exception as exc:  # noqa: BLE001 - 入库失败不阻断对话
            logger.exception("附件自动入库失败: project=%s path=%s", project_id, path)
            results.append(
                {"ok": False, "path": path, "size": size, "error": str(exc)[:200]}
            )
            continue
        results.append(result)

    if not results:
        return message, []
    lines: list[str] = []
    for item in results:
        megabytes = item["size"] / (1024 * 1024)
        if item.get("ok"):
            reused = "（内容未变，复用已有切片）" if item.get("reused") else ""
            truncated = (
                "；注意：原文超出解析上限，仅索引了前面部分内容"
                if item.get("truncated") else ""
            )
            lines.append(
                f"- {item['path']}（{megabytes:.1f}MB，已切片存入知识库共 {item['chunks']} 段{reused}{truncated}）："
                "请用 kb.search 按问题检索相关片段，不要整篇读取；"
                "需要连续内容时用 kb.read 读取指定片段；引用时请标注来源（文件名 > 章节路径）。"
            )
        else:
            lines.append(
                f"- {item['path']}（{megabytes:.1f}MB，自动入库失败：{item.get('error') or '未知错误'}）："
                "本轮可按原方式用 project.read_file 读取。"
            )
    note = "\n\n[知识库附件说明]\n" + "\n".join(lines)
    return f"{message}{note}", results
