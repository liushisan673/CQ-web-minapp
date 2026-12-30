"""内置工具集（M1 内核自测用；真实连接器为 M2 条件挂起任务）。

- ``kb.search``：资料库检索（knowledge.library 灌入的向量库，
  Qdrant 优先/内存降级，嵌入当前为 hash 降级实现）；
- ``crm.customer_search``：CRM 客户查询 **mock**（ canned 数据模拟
  只读连接器出口；M2 替换为 MCP 客户端池调用，出口白名单 + 权限过滤）；
- ``contract.confirm``：人工确认类工具（演示 langgraph interrupt 中断
  恢复：执行前挂起等 human resume，§3.1 runner 中断恢复能力）。

场景包 tools.allowed 是白名单（§2.1）——runner 只装配白名单内的工具。
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any, Awaitable, Callable

from cangqing_product.runtime.kernel.llm.base import ToolCall, ToolSpec
from cangqing_product.runtime.observability.metrics import record_connector_resident
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.jsonutil import json_load
from cangqing_product.runtime.storage.tenant import resolve_tenant_id

logger = logging.getLogger("cangqing_product.runtime.kernel.tools")

#: project.read_file 单次返回上限；避免整篇文档塞进上下文导致请求过慢/超时
PROJECT_READ_CHUNK_CHARS = 16_000

#: 内置工具声明（name → ToolSpec；连接器工具 M2 经 manifest 注入同形态）
BUILTIN_TOOL_SPECS: dict[str, ToolSpec] = {
    "kb.search": ToolSpec(
        name="kb.search",
        description=(
            "检索知识库与已切片入库的大附件（PDF/Word/Excel/表格/文档），输入检索关键词。"
            "返回命中片段正文、所属章节路径与定位（页码/工作表/行号）。"
            "大附件请用本工具检索，不要整篇读取；回答时请标注来源（文件名 > 章节路径）。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索关键词或问题"},
                "top_k": {"type": "integer", "description": "返回条数，默认 5"},
            },
            "required": ["query"],
        },
    ),
    "kb.read": ToolSpec(
        name="kb.read",
        description=(
            "按切片顺序连续读取知识库文档（含已入库的大附件）。"
            "从 kb.search 结果拿到 doc_id 后使用；start 为起始切片序号（默认 0），"
            "count 为连续读取片数（默认 3，最多 8）。用于需要上下文连贯内容的场景。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "doc_id": {"type": "string", "description": "文档 id（来自 kb.search 结果）"},
                "file": {"type": "string", "description": "文档名；没有 doc_id 时按文件名查找"},
                "start": {"type": "integer", "description": "起始切片序号，默认 0", "minimum": 0},
                "count": {"type": "integer", "description": "连续读取片数，默认 3", "minimum": 1, "maximum": 8},
            },
        },
    ),
    "crm.customer_search": ToolSpec(
        name="crm.customer_search",
        description="按名称模糊查询客户主数据（CRM 只读连接器）。",
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "客户名称关键词"}
            },
            "required": ["name"],
        },
    ),
    "contract.confirm": ToolSpec(
        name="contract.confirm",
        description="输出风险结论前的人工确认（需要用户回复确认后继续）。",
        parameters={
            "type": "object",
            "properties": {
                "risk_summary": {"type": "string", "description": "待确认的风险摘要"}
            },
            "required": ["risk_summary"],
        },
    ),
    "human_review.ask": ToolSpec(
        name="human_review.ask",
        description=(
            "发起人工审核（进入审核队列并暂停等待答复）。适用于需要人工选择方案、"
            "确认高危操作或逐项审批的场景；可单选/多选并允许「其他」自由输入。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "审核标题（简短说明）"},
                "question": {"type": "string", "description": "向审核人提出的问题"},
                "options": {
                    "type": "array",
                    "description": "可选项列表；字符串或 {label,value}",
                    "items": {"type": "string"},
                },
                "allow_other": {"type": "boolean", "description": "是否允许自由输入「其他」"},
                "multiple": {"type": "boolean", "description": "是否多选"},
                "items": {
                    "type": "array",
                    "description": "多问题审批表；每项含 question/options/allow_other/multiple",
                    "items": {"type": "object"},
                },
            },
            "required": ["question"],
        },
    ),
    "memory.remember": ToolSpec(
        name="memory.remember",
        description=(
            "把值得长期记住的信息写入记忆：用户偏好/已确认结论用 scope=user，"
            "可复用的工作经验用 scope=learned。不要记录临时任务细节或敏感凭据。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["user", "learned"]},
                "key": {"type": "string", "description": "稳定的短键，如 reply_style"},
                "value": {"type": "string", "description": "要记住的内容（≤2000 字）"},
            },
            "required": ["scope", "key", "value"],
        },
    ),
    "memory.recall": ToolSpec(
        name="memory.recall",
        description="按 key 精确读取，或按关键词检索长期记忆（user/learned）。",
        parameters={
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["user", "learned"]},
                "key": {"type": "string", "description": "精确键；与 query 二选一"},
                "query": {"type": "string", "description": "检索关键词"},
            },
            "required": ["scope"],
        },
    ),
    "skill.read": ToolSpec(
        name="skill.read",
        description=(
            "读取当前员工已启用技能的完整说明。技能目录只含名称与简介；"
            "当你判断需要某技能的具体步骤、规则或模板时调用。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "技能名称；与 skill_id 二选一"},
                "skill_id": {"type": "string", "description": "技能 ID；优先于 name"},
            },
        },
    ),
    "memory.forget": ToolSpec(
        name="memory.forget",
        description="删除一条不再适用的长期记忆（仅限当前员工与当前用户）。",
        parameters={
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["user", "learned"]},
                "key": {"type": "string"},
            },
            "required": ["scope", "key"],
        },
    ),
    "asset.search": ToolSpec(
        name="asset.search",
        description=(
            "统一资产检索（需 Agent 已绑定启用中的知识场景并获授权资产类型）："
            "kind 支持 document（教材/文档切片，需知识访问模式 scene/hybrid）、standard（已发布生效标准）、"
            "image（已发布图片素材）、question（已发布试题）、exam_paper（已发布试卷）、"
            "knowledge_point/graph（已发布知识点/图谱实体）。返回结果均带统一来源（asset_type/asset_id/scene_id）"
            "与定位，未授权/未发布/跨场景资产不返回且不隐式回退。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索关键词或问题"},
                "kind": {
                    "type": "string",
                    "enum": [
                        "document", "standard", "image", "question",
                        "exam_paper", "knowledge_point", "graph",
                    ],
                    "description": "资产类型，默认 document",
                },
                "top_k": {"type": "integer", "description": "返回条数，默认 5（最多 20）"},
            },
            "required": ["query"],
        },
    ),
    "asset.read": ToolSpec(
        name="asset.read",
        description=(
            "读取统一资产详情/内容（需已授权且资产已发布）：kind=document 用 doc_id/file 读取切片；"
            "kind=image/question/exam_paper/standard/knowledge_point/graph 用 asset_id 读取详情与来源；"
            "不返回对象存储 blob_key；未授权/未发布/跨场景返回明确错误。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": [
                        "document", "standard", "image", "question",
                        "exam_paper", "knowledge_point", "graph",
                    ],
                    "description": "资产类型",
                },
                "asset_id": {"type": "string", "description": "资产/业务 ID（document 时即 doc_id）"},
                "doc_id": {"type": "string", "description": "kind=document 时文档 ID"},
                "file": {"type": "string", "description": "kind=document 时文件名（无 doc_id 时）"},
                "start": {"type": "integer", "description": "document 起始切片序号，默认 0", "minimum": 0},
                "count": {"type": "integer", "description": "document 连续读取片数，默认 3（最多 8）", "minimum": 1, "maximum": 8},
                "max_chars": {"type": "integer", "description": "document 单次返回字符上限，默认 4000"},
            },
            "required": ["kind"],
        },
    ),
    "asset.materialize": ToolSpec(
        name="asset.materialize",
        description=(
            "将已授权且已发布的教材图片素材复制到当前项目工作区（生成待审查图片文件，不暴露对象存储路径）。"
            "返回 path（项目相对路径，可直接填 exam-word 的 figure 字段）与 work_path"
            "（/work/... 仅用于 skill.exec 命令行参数）；实现真实教材配图进入交付文档。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "image_id": {"type": "string", "description": "已发布图片素材 ID"},
                "path": {"type": "string", "description": "项目内路径，默认 教材图片/<image_id>.<ext>"},
                "project_id": {"type": "string", "description": "可选项目 ID，默认会话项目"},
            },
            "required": ["image_id"],
        },
    ),
    "asset.export": ToolSpec(
        name="asset.export",
        description=(
            "组合收集教材片段/标准/试题/试卷/知识点/图片，生成带真实内嵌图片的 Word（docx）待审查文件变更，"
            "写入当前项目工作区（接受后成为正式文件，可回收站/版本管理）。blocks 支持 "
            "heading/paragraph/image/question/exam_paper/standard/knowledge_point/document_excerpt；"
            "图片与资产会逐一校验授权与发布状态，未授权图片跳过并告警（显式 image 块直接拒绝）。"
            "PDF 暂未开通（format 仅支持 docx）。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "文档标题"},
                "format": {"type": "string", "enum": ["docx"], "description": "导出格式，当前仅 docx"},
                "filename": {"type": "string", "description": "项目内相对路径，默认 交付/<标题>.docx"},
                "blocks": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "内容块数组（heading/paragraph/image/question/exam_paper/standard/knowledge_point/document_excerpt）",
                },
                "project_id": {"type": "string", "description": "可选项目 ID；默认取当前会话项目"},
            },
            "required": ["title", "blocks"],
        },
    ),
}

#: 记忆条目上限（docs/42 §6.3 M3）
MEMORY_VALUE_MAX_CHARS = 2000
MEMORY_LIMITS = {"user": 100, "learned": 200}

#: mock CRM 数据（M2 换 MCP 真实连接器；read-only first，§4）
_MOCK_CRM_ROWS = [
    {"cust_id": 1024, "name": "西安某软件科技有限公司", "region": "西北", "level": "A"},
    {"cust_id": 2048, "name": "北京某数据集团", "region": "华北", "level": "B"},
    {"cust_id": 4096, "name": "上海某智能装备公司", "region": "华东", "level": "A"},
]

ToolFn = Callable[[ToolCall], Awaitable[Any]]


def _kb_hit_chars() -> int:
    raw = os.environ.get("CQ_KB_HIT_CHARS", "").strip()
    try:
        return max(200, int(raw)) if raw else 1200
    except ValueError:
        return 1200


def _kb_read_chars() -> int:
    raw = os.environ.get("CQ_KB_READ_MAX_CHARS", "").strip()
    try:
        return max(500, int(raw)) if raw else 4000
    except ValueError:
        return 4000


def _kb_turn_budget() -> int:
    """单轮检索（kb.search + kb.read）累计返回字符上限。"""
    raw = os.environ.get("CQ_KB_TURN_BUDGET_CHARS", "").strip()
    try:
        return max(1000, int(raw)) if raw else 12000
    except ValueError:
        return 12000


def _kb_budget_state() -> dict[str, Any]:
    return {"budget": _kb_turn_budget(), "used": 0, "seen": set()}


def _consume_kb_budget(state: dict[str, Any] | None, text: str) -> tuple[str, bool]:
    """按本轮字符预算截断返回文本；state=None 时不限制。"""
    if state is None:
        return text, False
    remaining = max(0, int(state.get("budget") or 0) - int(state.get("used") or 0))
    if len(text) <= remaining:
        state["used"] = int(state.get("used") or 0) + len(text)
        return text, False
    piece = text[:remaining]
    state["used"] = int(state.get("used") or 0) + len(piece)
    return piece, True


def _kb_chunk_key(hit: dict[str, Any]) -> str:
    if hit.get("chunk_id"):
        return f"{hit.get('access_path') or 'scene'}:{hit['chunk_id']}"
    if hit.get("doc_id") and hit.get("chunk") is not None:
        return f"legacy:{hit['doc_id']}:{hit['chunk']}"
    return str(hit.get("id") or f"{hit.get('file')}:{hit.get('heading_path')}:{hit.get('locator')}")


async def _kb_offload(func: Any, *args: Any, **kwargs: Any) -> Any:
    """P1：知识库检索/读取迁入线程池，避免阻塞事件循环（可配置回退）。"""
    raw = str(os.environ.get("CQ_KB_SEARCH_TO_THREAD_ENABLED", "1") or "").strip().lower()
    if raw in ("0", "false", "off", "no"):
        return func(*args, **kwargs)
    return await asyncio.to_thread(func, *args, **kwargs)


async def _kb_search(
    db: Database, employee_id: str, tool_call: ToolCall,
    state: dict[str, Any] | None = None,
) -> Any:
    query = str(tool_call.args.get("query", "") or "").strip()
    if not query:
        return {"error": "query 不能为空"}
    top_k = int(tool_call.args.get("top_k", 5) or 5)
    top_k = max(1, min(top_k, 20))
    from cangqing_product.knowledge_runtime import (
        get_employee_access_mode,
        search_for_agent,
    )
    from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

    tenant_id = resolve_tenant_id(db=db)
    access_mode = get_employee_access_mode(db, tenant_id, employee_id)
    search_cache = state.setdefault("search_cache", {}) if state is not None else None
    cache_key = (access_mode, query, top_k)
    hits = search_cache.get(cache_key) if search_cache is not None else None
    if hits is None:
        if access_mode == "legacy":
            hits = await _kb_offload(
                KnowledgeStore(db).search,
                employee_id,
                query,
                top_k=top_k,
                max_chars=_kb_hit_chars(),
            )
        else:
            runtime_trace: dict[str, Any] = {}
            try:
                raw_hits = await _kb_offload(
                    search_for_agent,
                    db, tenant_id, employee_id, query,
                    top_k=top_k,
                    trace=runtime_trace,
                )
            except Exception as exc:  # noqa: BLE001 - 不隐式回退 legacy
                code = str(getattr(exc, "code", "KNOWLEDGE_RETRIEVAL_FAILED"))
                message = str(getattr(exc, "message", str(exc)))
                return {
                    "error": code,
                    "message": message,
                    "access_mode": access_mode,
                    "details": getattr(exc, "details", {}) or {},
                }
            if state is not None:
                state["knowledge_trace"] = runtime_trace
            normalized: list[dict[str, Any]] = []
            for hit in raw_hits or []:
                if not isinstance(hit, dict):
                    continue
                if hit.get("source"):
                    source = hit.get("source") or {}
                    text = str(hit.get("text") or "")
                    normalized.append({
                        "id": str(hit.get("chunk_id") or ""),
                        "chunk_id": str(hit.get("chunk_id") or ""),
                        "file": str(source.get("file_name") or ""),
                        "doc_id": str(source.get("document_id") or ""),
                        "chunk": source.get("chunk_no"),
                        "kind": str(source.get("kind") or "text"),
                        "heading_path": str(source.get("heading_path") or ""),
                        "locator": str(source.get("locator") or ""),
                        "score": float(hit.get("score") or 0.0),
                        "text": text,
                        "total_chars": len(text),
                        "source": source,
                        "access_path": str(hit.get("access_path") or "scene"),
                    })
                else:
                    entry = dict(hit)
                    entry.setdefault("access_path", "legacy")
                    normalized.append(entry)
            hits = normalized
        if search_cache is not None:
            search_cache[cache_key] = hits
    seen = state.setdefault("seen", set()) if state is not None else None
    out: list[dict[str, Any]] = []
    for hit in hits:
        entry: dict[str, Any] = {
            "file": hit["file"],
            "doc_id": hit["doc_id"],
            "chunk": hit["chunk"],
            "kind": hit["kind"],
            "heading_path": hit["heading_path"],
            "locator": hit["locator"],
            "score": hit["score"],
            "text": hit["text"],
            "total_chars": hit["total_chars"],
        }
        if hit.get("source"):
            entry["source"] = hit["source"]
            entry["chunk_id"] = hit.get("chunk_id", "")
            entry["access_path"] = hit.get("access_path", "scene")
        elif hit.get("access_path"):
            entry["access_path"] = hit.get("access_path")
        key = _kb_chunk_key(hit)
        if seen is not None and key in seen:
            entry["text"] = ""
            entry["already_returned"] = True
        else:
            text, cut = _consume_kb_budget(state, hit["text"])
            entry["text"] = text
            if cut:
                entry["truncated"] = True
            elif seen is not None:
                seen.add(key)
        out.append(entry)
    if (
        state is not None
        and int(state.get("budget") or 0) > 0
        and int(state.get("used") or 0) >= int(state.get("budget") or 0)
    ):
        out.append({
            "note": "本轮知识库检索返回字数已达上限，请基于已返回片段作答，或请用户缩小问题范围",
        })
    return out


async def _kb_read(
    db: Database, employee_id: str, tool_call: ToolCall,
    state: dict[str, Any] | None = None,
) -> Any:
    from cangqing_product.knowledge_runtime import (
        get_employee_access_mode,
        read_agent_chunks,
    )
    from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

    doc_id = str(tool_call.args.get("doc_id", "") or "").strip()
    file = str(tool_call.args.get("file", "") or "").strip()
    if not doc_id and not file:
        return {"error": "需要提供 doc_id 或 file"}
    start = int(tool_call.args.get("start", 0) or 0)
    count = int(tool_call.args.get("count", 3) or 3)
    count = max(1, min(count, 8))
    tenant_id = resolve_tenant_id(db=db)
    access_mode = get_employee_access_mode(db, tenant_id, employee_id)
    if access_mode == "legacy":
        result = await _kb_offload(
            KnowledgeStore(db).read_chunks,
            employee_id,
            doc_id=doc_id,
            file=file,
            start=max(0, start),
            limit=count,
            max_chars=_kb_read_chars(),
        )
    else:
        try:
            result = await _kb_offload(
                read_agent_chunks,
                db, tenant_id, employee_id,
                doc_id=doc_id,
                file=file,
                start=max(0, start),
                limit=count,
                max_chars=_kb_read_chars(),
            )
        except Exception as exc:  # noqa: BLE001
            return {
                "error": str(getattr(exc, "code", "KNOWLEDGE_READ_FAILED")),
                "message": str(getattr(exc, "message", str(exc))),
                "access_mode": access_mode,
            }
    if "error" in result or state is None:
        return result
    seen = state.setdefault("seen", set())
    resolved_doc = str(result.get("doc_id") or "")
    pieces: list[str] = []
    items: list[dict[str, Any]] = []
    for chunk in result.get("chunks") or []:
        item = dict(chunk)
        key = f"{resolved_doc}:{chunk.get('ordinal')}"
        if key in seen:
            item["text"] = ""
            item["already_returned"] = True
        else:
            text, cut = _consume_kb_budget(state, str(chunk.get("text") or ""))
            item["text"] = text
            if cut:
                item["truncated"] = True
            else:
                seen.add(key)
        items.append(item)
        if item.get("text"):
            pieces.append(str(item["text"]))
    result = dict(result)
    result["chunks"] = items
    result["text"] = "\n\n".join(pieces)
    if int(state.get("used") or 0) >= int(state.get("budget") or 0):
        result["budget_note"] = "本轮知识库返回字数已达上限，请基于已返回片段作答，或请用户缩小问题范围"
    return result


async def _crm_customer_search(tool_call: ToolCall) -> Any:
    name = str(tool_call.args.get("name", ""))
    rows = [r for r in _MOCK_CRM_ROWS if name and name in r["name"]] or _MOCK_CRM_ROWS[:1]
    return {"matched": len(rows), "rows": rows, "source": "mock-crm(M2→MCP)"}


def _memory_subject(zone: str, employee_id: str, user_id: str | None) -> str:
    """user 区按用户隔离；learned 区按员工（docs/42 §6.3）。"""
    return user_id or employee_id if zone == "user" else employee_id


async def _memory_remember(
    db: Database, employee_id: str, user_id: str | None, tool_call: ToolCall,
) -> Any:
    from cangqing_product.runtime.kernel.memory.zones import MemoryZones

    scope = str(tool_call.args.get("scope") or "")
    key = str(tool_call.args.get("key") or "").strip()
    value = str(tool_call.args.get("value") or "").strip()
    if scope not in MEMORY_LIMITS:
        return {"ok": False, "error": "scope 必须是 user 或 learned"}
    if not key or len(key) > 100:
        return {"ok": False, "error": "key 必填且不超过 100 字"}
    if not value or len(value) > MEMORY_VALUE_MAX_CHARS:
        return {"ok": False, "error": f"value 必填且不超过 {MEMORY_VALUE_MAX_CHARS} 字"}
    zones = MemoryZones(db)
    subject = _memory_subject(scope, employee_id, user_id)
    previous = zones.read(employee_id, scope, key, subject_id=subject)
    if previous is None and zones.count(employee_id, scope, subject) >= MEMORY_LIMITS[scope]:
        return {"ok": False, "error": f"{scope} 区已达 {MEMORY_LIMITS[scope]} 条上限，请先 forget 不再适用的条目"}
    zones.write(employee_id, scope, key, value, subject_id=subject)
    return {
        "ok": True,
        "action": "updated" if previous is not None else "created",
        "scope": scope, "key": key, "previous": previous,
    }


async def _memory_recall(
    db: Database, employee_id: str, user_id: str | None, tool_call: ToolCall,
) -> Any:
    from cangqing_product.runtime.kernel.memory.zones import MemoryZones

    scope = str(tool_call.args.get("scope") or "")
    key = str(tool_call.args.get("key") or "").strip()
    query = str(tool_call.args.get("query") or "").strip()
    if scope not in MEMORY_LIMITS:
        return {"ok": False, "error": "scope 必须是 user 或 learned"}
    zones = MemoryZones(db)
    subject = _memory_subject(scope, employee_id, user_id)
    if key:
        value = zones.read(employee_id, scope, key, subject_id=subject)
        return {"ok": True, "key": key, "found": value is not None, "value": value}
    if not query:
        return {"ok": False, "error": "key 与 query 至少提供一个"}
    items = zones.search(employee_id, scope, query, subject_id=subject)
    return {"ok": True, "items": items, "count": len(items)}


async def _memory_forget(
    db: Database, employee_id: str, user_id: str | None, tool_call: ToolCall,
) -> Any:
    from cangqing_product.runtime.kernel.memory.zones import MemoryZones

    scope = str(tool_call.args.get("scope") or "")
    key = str(tool_call.args.get("key") or "").strip()
    if scope not in MEMORY_LIMITS or not key:
        return {"ok": False, "error": "scope(user|learned) 与 key 必填"}
    zones = MemoryZones(db)
    subject = _memory_subject(scope, employee_id, user_id)
    previous = zones.read(employee_id, scope, key, subject_id=subject)
    if previous is None:
        return {"ok": False, "error": f"记忆不存在: {key}"}
    zones.delete(employee_id, scope, key, subject_id=subject)
    return {"ok": True, "action": "deleted", "scope": scope, "key": key}


async def _skill_read(
    db: Database, employee_id: str, user_id: str | None, tool_call: ToolCall,
) -> Any:
    """读取当前用户视角下已启用技能；遵循 user 启停覆盖。"""
    from cangqing_product.runtime.kernel.skills import SkillStore

    skill_id = str(tool_call.args.get("skill_id") or "").strip()
    name = str(tool_call.args.get("name") or "").strip()
    if not skill_id and not name:
        return {"ok": False, "error": "name 与 skill_id 至少提供一个"}
    skills = SkillStore(db).effective_skills(employee_id, user_id=user_id)
    match = next((s for s in skills if skill_id and s["id"] == skill_id), None)
    if match is None and name:
        match = next((s for s in skills if s["name"] == name), None)
    if match is None:
        return {"ok": False, "error": "技能不存在、未启用或已被当前用户停用"}
    return {
        "ok": True,
        "skill_id": match["id"],
        "name": match["name"],
        "version": match["version"],
        "instruction": match["instruction"],
    }


async def _contract_confirm(tool_call: ToolCall) -> Any:
    from langgraph.types import interrupt

    summary = str(tool_call.args.get("risk_summary", ""))
    answer = interrupt(
        {
            "tool": "contract.confirm",
            "question": "是否确认以下风险摘要并让员工继续输出结论？",
            "risk_summary": summary,
        }
    )
    if answer is None:
        return "（用户未响应确认，工具返回空）"
    return f"人工确认结果: {answer}"


_REVIEW_CANCEL_WORDS = frozenset({
    "取消", "拒绝", "放弃", "不同意", "cancel", "reject", "rejected", "no",
})


def _parse_review_answer(answer: Any) -> dict[str, Any]:
    """把 interrupt resume 值解析成审核决定（字符串/JSON/字典）。"""
    import json as _json

    if isinstance(answer, str):
        text = answer.strip()
        if text.startswith("{"):
            try:
                parsed = _json.loads(text)
                if isinstance(parsed, dict):
                    answer = parsed
            except (TypeError, ValueError):
                pass
    if isinstance(answer, dict):
        decision_raw = str(answer.get("decision") or "").strip().lower()
        if decision_raw in ("reject", "rejected", "cancel", "cancelled", "拒绝", "取消"):
            decision = "rejected"
        else:
            decision = "submitted"
        selected = answer.get("selected")
        if selected is None and "answer" in answer:
            selected = answer.get("answer")
        return {
            "decision": decision,
            "selected": selected,
            "custom_text": str(answer.get("custom_text") or answer.get("text") or ""),
            "comment": str(answer.get("comment") or answer.get("reason") or ""),
            "answers": answer.get("answers") if isinstance(answer.get("answers"), list) else None,
        }
    text = str(answer or "").strip()
    cleaned = "".join(text.split()).lower()
    if cleaned in _REVIEW_CANCEL_WORDS or text in _REVIEW_CANCEL_WORDS:
        return {
            "decision": "rejected", "selected": [], "custom_text": "",
            "comment": text or "用户取消", "answers": None,
        }
    return {
        "decision": "submitted",
        "selected": [text] if text else [],
        "custom_text": "",
        "comment": "",
        "answers": None,
    }


async def _human_review_ask(
    tool_call: ToolCall,
    db: Database,
    employee_id: str,
    session_id: str | None,
    user_id: str | None,
) -> Any:
    """发起人工审核：落 ``human_review`` 队列并 ``interrupt`` 暂停，恢复后回填结果。"""
    import json as _json

    from langgraph.types import interrupt

    from cangqing_product.runtime.observability.trace import current_trace_id
    from cangqing_product.runtime.review import HumanReviewStore, ReviewError

    args = dict(tool_call.args or {})
    call_id = str(getattr(tool_call, "id", "") or "")
    store = HumanReviewStore(db)
    review = store.find_by_source("human_review_tool", call_id) if call_id else None
    if review is None:
        title = str(args.get("title") or "人工审核").strip() or "人工审核"
        question = str(args.get("question") or "").strip()
        items = args.get("items") if isinstance(args.get("items"), list) else None
        if not question and not items:
            return {"ok": False, "error": "question 或 items 必填"}
        try:
            review = store.create(
                title=title,
                question=question,
                options=args.get("options"),
                allow_other=bool(args.get("allow_other", True)),
                multiple=bool(args.get("multiple", False)),
                kind="human_review",
                employee_id=employee_id,
                session_id=session_id or "",
                run_id=current_trace_id() or "",
                source_type="human_review_tool",
                source_id=call_id,
                items=items,
                created_by=user_id or "employee",
            )
        except ReviewError as exc:
            return {"ok": False, "error": str(exc)}
    payload = {
        "tool": "human_review.ask",
        "kind": "human_review",
        "review_id": review["id"],
        "heading": review.get("title") or "人工审核",
        "question": review.get("question") or "请审核",
        "summary": [item.get("question", "") for item in (review.get("items") or [])][:6],
        "options": review.get("options") or [],
        "allow_other": bool(review.get("allow_other")),
        "multiple": bool(review.get("multiple")),
        "items": review.get("items") or [],
    }
    answer = interrupt(payload)
    current = store.get(review["id"]) or review
    if current.get("status") == "pending":
        parsed = _parse_review_answer(answer)
        try:
            current = store.decide(
                current["id"],
                reviewer=user_id or "user",
                decision=parsed["decision"],
                selected=parsed["selected"],
                custom_text=parsed["custom_text"],
                comment=parsed["comment"] or ("用户拒绝" if parsed["decision"] == "rejected" else ""),
                answers=parsed["answers"],
                require_comment=False,
            )
        except ReviewError as exc:
            return {"ok": False, "error": str(exc), "review_id": current["id"]}
    result = {
        "ok": True,
        "review_id": current["id"],
        "status": current.get("status"),
        "selected": current.get("selected") or [],
        "custom_text": current.get("custom_text") or "",
        "comment": current.get("comment") or "",
        "items": [
            {"question": item.get("question"), "answer": item.get("answer")}
            for item in (current.get("items") or [])
        ],
    }
    return _json.dumps(result, ensure_ascii=False)


async def build_builtin_tools(
    db: Database, employee_id: str, allowed: list[str], session_id: str | None = None,
    user_id: str | None = None, channel: str | None = None,
    emit_event: Any | None = None, change_context: Any | None = None,
    effective_skills: list[dict[str, Any]] | None = None,
    runnable_skills: list[dict[str, Any]] | None = None,
    employee_config: dict[str, Any] | None = None,
    session_project_id: str | None = None,
    meta_out: dict[str, Any] | None = None,
    include_external: bool = True,
) -> tuple[list[ToolSpec], dict[str, ToolFn]]:
    """按场景包白名单装配内置工具。

    :return: (暴露给模型的 ToolSpec 列表, name → 工具函数)。
    白名单中无内置对应的工具名（连接器类，M2）记录在返回元组外——
    由 executor 记入 run 结果的 ``skipped_tools``。
    ``effective_skills`` / ``runnable_skills`` / ``employee_config`` /
    ``session_project_id`` 可由上层同轮复用传入，避免重复 DB 查询与目录扫描；
    ``meta_out`` 可带出每轮上下文信息（如企微身份提示，仅注入系统上下文一次）。
    """
    specs: list[ToolSpec] = []
    fns: dict[str, ToolFn] = {}
    external_names: set[str] = set()
    kb_state = _kb_budget_state()
    if runnable_skills is None:
        try:
            from cangqing_product.runtime.kernel.skills.runtime import list_runnable

            runnable_skills = list_runnable(employee_id, db.tenant_id)
        except Exception:  # noqa: BLE001 - 技能运行时不可用不影响提示词装配
            runnable_skills = []
    if effective_skills is None:
        try:
            from cangqing_product.runtime.kernel.skills import SkillStore

            effective_skills = SkillStore(db).effective_skills(
                employee_id, user_id=user_id, runnable=runnable_skills,
            )
        except Exception:  # noqa: BLE001 - 技能配置错误不影响其他内置工具
            logger.exception("有效技能读取失败: employee=%s", employee_id)
            effective_skills = []

    resolved_session_project: str | None = session_project_id

    def _session_project_id() -> str:
        nonlocal resolved_session_project
        if resolved_session_project is not None:
            return resolved_session_project
        if not session_id:
            resolved_session_project = ""
            return ""
        try:
            rows = db.query(
                "SELECT project_id FROM session WHERE id = ? AND tenant_id = ?",
                (session_id, resolve_tenant_id(db=db)),
            )
            resolved_session_project = str(rows[0][0]) if rows and rows[0][0] else ""
        except Exception:  # noqa: BLE001 - 会话项目读取失败按无项目处理
            resolved_session_project = ""
        return resolved_session_project

    for name in allowed:
        spec = BUILTIN_TOOL_SPECS.get(name)
        if spec is None:
            continue  # 连接器工具 M2 装配（§4 MCP 池 + 白名单）
        specs.append(spec)
        if name == "kb.search":
            async def _fn(tc: ToolCall, _eid: str = employee_id) -> Any:
                return await _kb_search(db, _eid, tc, kb_state)
            fns[name] = _fn
        elif name == "kb.read":
            async def _kb_read_fn(tc: ToolCall, _eid: str = employee_id) -> Any:
                return await _kb_read(db, _eid, tc, kb_state)
            fns[name] = _kb_read_fn
        elif name == "crm.customer_search":
            async def _fn2(tc: ToolCall) -> Any:
                return await _crm_customer_search(tc)
            fns[name] = _fn2
        elif name == "contract.confirm":
            fns[name] = _contract_confirm
        elif name == "human_review.ask":
            async def _review_fn(
                tc: ToolCall, _eid: str = employee_id,
                _sid: str | None = session_id, _uid: str | None = user_id,
            ) -> Any:
                return await _human_review_ask(tc, db, _eid, _sid, _uid)
            fns[name] = _review_fn
        elif name == "skill.read":
            async def _skill_read_fn(tc: ToolCall, _eid: str = employee_id,
                                     _uid: str | None = user_id) -> Any:
                return await _skill_read(db, _eid, _uid, tc)
            fns[name] = _skill_read_fn
        elif name == "memory.remember":
            async def _mem_remember(tc: ToolCall, _eid: str = employee_id,
                                    _uid: str | None = user_id) -> Any:
                return await _memory_remember(db, _eid, _uid, tc)
            fns[name] = _mem_remember
        elif name == "memory.recall":
            async def _mem_recall(tc: ToolCall, _eid: str = employee_id,
                                  _uid: str | None = user_id) -> Any:
                return await _memory_recall(db, _eid, _uid, tc)
            fns[name] = _mem_recall
        elif name == "memory.forget":
            async def _mem_forget(tc: ToolCall, _eid: str = employee_id,
                                  _uid: str | None = user_id) -> Any:
                return await _memory_forget(db, _eid, _uid, tc)
            fns[name] = _mem_forget
        elif name == "asset.search":
            async def _asset_search_fn(
                tc: ToolCall, _eid: str = employee_id, _uid: str | None = user_id,
                _sid: str | None = session_id,
            ) -> Any:
                from cangqing_product.knowledge_asset_hub import search_assets
                from cangqing_product.knowledge_scenes import O5Error

                try:
                    return await asyncio.to_thread(
                        search_assets, db, resolve_tenant_id(db=db), _eid,
                        str(tc.args.get("query") or ""),
                        kind=str(tc.args.get("kind") or "document"),
                        top_k=tc.args.get("top_k", 5),
                        user_id=_uid or "", session_id=_sid or "", tool="asset.search",
                    )
                except O5Error as exc:
                    return {"error": exc.code, "message": exc.message, "details": exc.details}
            fns[name] = _asset_search_fn
        elif name == "asset.read":
            async def _asset_read_fn(
                tc: ToolCall, _eid: str = employee_id, _uid: str | None = user_id,
                _sid: str | None = session_id,
            ) -> Any:
                from cangqing_product.knowledge_asset_hub import read_asset
                from cangqing_product.knowledge_scenes import O5Error

                try:
                    return await asyncio.to_thread(
                        read_asset, db, resolve_tenant_id(db=db), _eid,
                        kind=str(tc.args.get("kind") or ""),
                        asset_id=str(tc.args.get("asset_id") or ""),
                        doc_id=str(tc.args.get("doc_id") or ""),
                        file=str(tc.args.get("file") or ""),
                        start=tc.args.get("start", 0),
                        limit=tc.args.get("count", 3),
                        max_chars=tc.args.get("max_chars", 4000),
                        user_id=_uid or "", session_id=_sid or "", tool="asset.read",
                    )
                except O5Error as exc:
                    return {"error": exc.code, "message": exc.message, "details": exc.details}
            fns[name] = _asset_read_fn
        elif name == "asset.materialize":
            async def _asset_materialize_fn(
                tc: ToolCall, _eid: str = employee_id, _uid: str | None = user_id,
                _sid: str | None = session_id,
            ) -> Any:
                from cangqing_product.knowledge_asset_hub import materialize_image
                from cangqing_product.knowledge_scenes import O5Error

                try:
                    return await asyncio.to_thread(
                        materialize_image, db, resolve_tenant_id(db=db), _eid,
                        str(tc.args.get("image_id") or ""),
                        path=str(tc.args.get("path") or ""),
                        project_id=str(tc.args.get("project_id") or _session_project_id()),
                        user_id=_uid or "", session_id=_sid or "", tool="asset.materialize",
                        change_context=change_context,
                    )
                except O5Error as exc:
                    return {"error": exc.code, "message": exc.message, "details": exc.details}
            fns[name] = _asset_materialize_fn
        elif name == "asset.export":
            async def _asset_export_fn(
                tc: ToolCall, _eid: str = employee_id, _uid: str | None = user_id,
                _sid: str | None = session_id,
            ) -> Any:
                from cangqing_product.knowledge_asset_hub import export_document
                from cangqing_product.knowledge_scenes import O5Error

                try:
                    return await asyncio.to_thread(
                        export_document, db, resolve_tenant_id(db=db), _eid,
                        dict(tc.args or {}), user_id=_uid or "", session_id=_sid or "",
                        project_id=_session_project_id(), tool="asset.export",
                    )
                except O5Error as exc:
                    return {"error": exc.code, "message": exc.message, "details": exc.details}
            fns[name] = _asset_export_fn

    # 渐进披露的元工具：只要有启用技能就提供，不要求每个场景包显式声明。
    # 它只读取本员工、当前用户可见的技能正文，不扩大数据访问边界。
    if effective_skills and "skill.read" not in fns:
        specs.append(BUILTIN_TOOL_SPECS["skill.read"])

        async def _auto_skill_read(tc: ToolCall, _eid: str = employee_id,
                                   _uid: str | None = user_id) -> Any:
            return await _skill_read(db, _eid, _uid, tc)

        fns["skill.read"] = _auto_skill_read

    # 场景包声明的连接器：<server>.<tool> → MCP 只读工具。
    # 同名连接器工具覆盖内置 mock（试点接真实 CRM 时用）。
    try:
        declared = (
            _declared_connectors(db, employee_id, employee_config=employee_config)
            if include_external else []
        )
        if declared:
            from cangqing_product.runtime.connectors.acl import ConnectorAclRuntime
            from cangqing_product.runtime.connectors.base import ConnectorRegistry
            from cangqing_product.runtime.connectors.store import ConnectorStore
            from cangqing_product.runtime.connectors.tools import build_connector_tools

            try:
                registry = ConnectorStore(db).registry()
            except Exception:  # noqa: BLE001 - 旧库未迁移时退回 env 配置
                registry = ConnectorRegistry()
            # ACL 执行点：默认空实现（不改参数/结果）；具体口径由
            # CQ_CONNECTOR_ACL_HOOK 注入，拒绝时统一写 permission_denied。
            acl_runtime = ConnectorAclRuntime(
                db=db,
                employee_id=employee_id,
                user_id=user_id,
                session_id=session_id,
                channel=channel,
                emit_event=emit_event,
            )
            connector_specs, connector_fns = await build_connector_tools(
                declared, allowed, registry, acl=acl_runtime,
                tenant_id=resolve_tenant_id(db=db),
            )
            if connector_specs:
                names = {s.name for s in connector_specs}
                specs = [s for s in specs if s.name not in names] + connector_specs
                fns.update(connector_fns)
                external_names.update(connector_fns)
    except Exception:  # noqa: BLE001 - 连接器配置错误不应让所有工具失效
        logger.exception("连接器工具装配失败: employee=%s", employee_id)

    # 企微工具：复用 vendor Node MCP 工具集（按租户惰性启动，苍擎只负责
    # 审批/审计/渠道生命周期）。渠道自建应用账号启用且配置完整时自动暴露。
    if include_external:  # 企微工具进程按渠道账号启用状态惰性装配
        try:
            from cangqing_product.runtime.wecom.mcp_tools import (
                build_wecom_mcp_tools,
                ensure_wecom_mcp_runtime,
            )

            wecom_runtime = await ensure_wecom_mcp_runtime(db)
            if wecom_runtime is not None:
                wecom_specs, wecom_fns = await build_wecom_mcp_tools(
                    wecom_runtime, channel=channel, db=db, user_id=user_id,
                    meta_out=meta_out,
                )
                if wecom_specs:
                    existing = {spec.name for spec in specs}
                    specs.extend(spec for spec in wecom_specs if spec.name not in existing)
                    fns.update(wecom_fns)
                    external_names.update(wecom_fns)
            from cangqing_product.runtime.connectors.manager import (
                get_connector_runtime_manager,
            )

            record_connector_resident(get_connector_runtime_manager().resident_count())
        except Exception:  # noqa: BLE001 - 企微工具错误不影响其他内置工具
            logger.exception("企微 MCP 工具装配失败: employee=%s", employee_id)

    # 项目会话：让员工能看到/读取当前项目工作区里的文件。
    if session_id:
        try:
            project_id = _session_project_id()
            if project_id:
                from cangqing_product.runtime.kernel.projects import ProjectStore
                from cangqing_product.runtime.kernel.projects.changes import (
                    ChangeContext,
                    ChangeService,
                )
                from cangqing_product.runtime.kernel.projects.errors import ChangeError

                store = ProjectStore(db)
                change_service = ChangeService(db, store=store)
                ctx = change_context or ChangeContext(
                    session_id=session_id, employee_id=employee_id,
                    user_id=user_id,
                    origin_type=("web_session" if channel in (None, "web") else "channel_session"),
                    origin_id=session_id or "",
                    turn_key=f"{session_id}:{os.urandom(6).hex()}",
                )
                from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

                kb_store = KnowledgeStore(db)
                list_spec = ToolSpec(
                    name="project.list_files",
                    description=(
                        "列出当前项目工作区中的文件（相对路径、大小、文件身份）。"
                        "当前会话待审查的新增/修改/删除变更以合并视图展示；"
                        "ingested=true 表示该文件已切片存入知识库，需用 kb.search 检索。"
                    ),
                    parameters={"type": "object", "properties": {}},
                )
                read_spec = ToolSpec(
                    name="project.read_file",
                    description=(
                        "读取当前项目工作区中的文件内容；支持 txt/md/json/csv/py/html/svg 等常见文本与代码文件，以及 pdf/docx/xlsx。"
                        f"按字符分段返回，每次最多 {PROJECT_READ_CHUNK_CHARS} 字符，"
                        "返回的 next_offset 可用于继续读取。当前会话待审查的修改会读到待审查版本。"
                        "注意：已切片存入知识库的大附件不能用本工具读取，请改用 kb.search / kb.read。"
                    ),
                    parameters={
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "文件相对路径"},
                            "offset": {
                                "type": "integer",
                                "description": "起始字符偏移，默认 0；用于分段读取长文档",
                                "minimum": 0,
                            },
                        },
                        "required": ["path"],
                    },
                )

                # 已入库大附件：kb.search / kb.read 自动可用，不依赖场景包白名单。
                try:
                    if kb_store.has_project_documents(employee_id):
                        if "kb.search" not in fns:
                            specs.append(BUILTIN_TOOL_SPECS["kb.search"])

                            async def _auto_kb_search(
                                tc: ToolCall, _eid: str = employee_id
                            ) -> Any:
                                return await _kb_search(db, _eid, tc, kb_state)

                            fns["kb.search"] = _auto_kb_search
                        if "kb.read" not in fns:
                            specs.append(BUILTIN_TOOL_SPECS["kb.read"])

                            async def _auto_kb_read(
                                tc: ToolCall, _eid: str = employee_id
                            ) -> Any:
                                return await _kb_read(db, _eid, tc, kb_state)

                            fns["kb.read"] = _auto_kb_read
                except Exception:  # noqa: BLE001 - 知识库工具装配失败不影响项目工具
                    logger.exception("知识库检索工具装配失败: employee=%s", employee_id)
                write_spec = ToolSpec(
                    name="project.write_file",
                    description=(
                        "在当前项目工作区生成待审查的文本文件变更（新增或修改），"
                        "不会直接覆盖正式文件；用户接受后才成为正式版本。"
                        "用于生成 md/txt/json/csv/py/html 等文本文件；"
                        "如需 docx/xlsx/pptx 请用 office.write_* 工具。返回 pending_review=true 与 change_set_id。"
                    ),
                    parameters={
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "文件相对路径，如 交付/方案.md"},
                            "content": {"type": "string", "description": "文件文本内容"},
                        },
                        "required": ["path", "content"],
                    },
                )
                delete_spec = ToolSpec(
                    name="project.delete_file",
                    description=(
                        "提交删除项目文件的待审查变更（接受前正式文件仍存在）。"
                        "path 为项目内相对路径。返回 pending_review=true 与 change_set_id。"
                    ),
                    parameters={
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "要删除的文件相对路径"},
                            "file_id": {"type": "string", "description": "可选：按文件身份删除"},
                        },
                    },
                )
                rename_spec = ToolSpec(
                    name="project.rename_file",
                    description=(
                        "提交重命名/移动项目文件的待审查变更（接受前正式文件不变）。"
                        "path 为原相对路径，new_path 为新相对路径。返回 pending_review=true 与 change_set_id。"
                    ),
                    parameters={
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "原文件相对路径"},
                            "new_path": {"type": "string", "description": "新文件相对路径"},
                            "file_id": {"type": "string", "description": "可选：按文件身份重命名"},
                        },
                        "required": ["new_path"],
                    },
                )
                existing = {s.name for s in specs}
                for spec_item in (list_spec, read_spec, write_spec, delete_spec, rename_spec):
                    if spec_item.name not in existing:
                        specs.append(spec_item)

                async def _list_project(_tc: ToolCall) -> Any:
                    from cangqing_product.runtime.kernel.projects.apply import ensure_file_service_ready
                    from cangqing_product.runtime.kernel.projects.locks import ProjectLock

                    try:
                        store._baseline_if_needed(project_id)
                        ensure_file_service_ready(db, project_id)
                        lease = await ProjectLock(db).acquire_read_async(project_id)
                    except Exception as exc:  # noqa: BLE001
                        if any(c.__name__ in ("ChangeError", "ProjectError") for c in type(exc).__mro__):
                            return {"error": str(exc)}
                        raise
                    try:
                        files = change_service.list_files_effective(project_id, session_id)
                    finally:
                        lease.release()
                    try:
                        ingested = kb_store.find_ingested_attachments(project_id)
                    except Exception:  # noqa: BLE001 - 知识库表异常不影响文件列表
                        ingested = {}
                    for item in files:
                        info = ingested.get(str(item.get("path") or ""))
                        if info and info.get("employee_id") == employee_id:
                            item["ingested"] = True
                            item["chunks"] = info.get("chunk_count", 0)
                        else:
                            item["ingested"] = False
                    return {"files": files}

                async def _read_project(tc: ToolCall) -> Any:
                    from cangqing_product.runtime.kernel.projects.apply import ensure_file_service_ready
                    from cangqing_product.runtime.kernel.projects.locks import ProjectLock

                    path = str(tc.args.get("path") or "")
                    # 已自动切片入库的大附件：禁止整篇读取，引导用检索工具。
                    try:
                        info = kb_store.find_ingested_attachments(project_id, [path]).get(path)
                    except Exception:  # noqa: BLE001 - 知识库查询失败按原逻辑读取
                        info = None
                    if info and info.get("employee_id") == employee_id:
                        return {
                            "error": (
                                f"文件 {path} 已切片存入知识库（共 {info.get('chunk_count', 0)} 段），"
                                "不能整篇读取。请使用 kb.search 检索相关片段，"
                                "或用 kb.read 读取指定切片。"
                            ),
                            "hint": "use_kb_search_or_read",
                            "doc_id": info.get("doc_id", ""),
                            "chunks": info.get("chunk_count", 0),
                        }
                    try:
                        ensure_file_service_ready(db, project_id)
                        lease = await ProjectLock(db).acquire_read_async(project_id)
                    except Exception as exc:  # noqa: BLE001
                        if any(c.__name__ in ("ChangeError", "ProjectError") for c in type(exc).__mro__):
                            return {"error": str(exc), "path": path}
                        raise
                    try:
                        return change_service.extract_text_effective(
                            project_id, path, session_id,
                            max_chars=PROJECT_READ_CHUNK_CHARS,
                            offset=int(tc.args.get("offset") or 0),
                        )
                    except Exception as exc:  # noqa: BLE001
                        if type(exc).__name__ in ("ChangeError", "ProjectError"):
                            return {"error": str(exc), "path": path}
                        raise
                    finally:
                        lease.release()

                async def _write_project(tc: ToolCall) -> Any:
                    try:
                        return change_service.stage_write(
                            project_id,
                            str(tc.args.get("path") or ""),
                            str(tc.args.get("content") or "").encode("utf-8"),
                            "text/plain; charset=utf-8",
                            ctx,
                        )
                    except (ChangeError, Exception) as exc:  # noqa: BLE001
                        if type(exc).__name__ in ("ChangeError", "ProjectError"):
                            return {"ok": False, "error": str(exc)}
                        raise

                async def _delete_project(tc: ToolCall) -> Any:
                    try:
                        return change_service.stage_delete(
                            project_id, str(tc.args.get("path") or "") or None,
                            file_id=str(tc.args.get("file_id") or "") or None,
                            ctx=ctx,
                        )
                    except (ChangeError, Exception) as exc:  # noqa: BLE001
                        if type(exc).__name__ in ("ChangeError", "ProjectError"):
                            return {"ok": False, "error": str(exc)}
                        raise

                async def _rename_project(tc: ToolCall) -> Any:
                    try:
                        return change_service.stage_rename(
                            project_id, str(tc.args.get("path") or "") or None,
                            str(tc.args.get("new_path") or ""),
                            file_id=str(tc.args.get("file_id") or "") or None,
                            ctx=ctx,
                        )
                    except (ChangeError, Exception) as exc:  # noqa: BLE001
                        if type(exc).__name__ in ("ChangeError", "ProjectError"):
                            return {"ok": False, "error": str(exc)}
                        raise

                fns[list_spec.name] = _list_project
                fns[read_spec.name] = _read_project
                fns[write_spec.name] = _write_project
                fns[delete_spec.name] = _delete_project
                fns[rename_spec.name] = _rename_project
        except Exception:  # noqa: BLE001 - 项目文件工具失败不影响其他工具
            logger.exception("项目文件工具装配失败: session=%s", session_id)

        # 办公文件输出：由员工直接在项目工作区生成 docx/xlsx/pptx。
        try:
            if session_id:
                office_project_id = _session_project_id()
                if office_project_id and any(
                    s.get("source") == "builtin:office" for s in effective_skills
                ):
                    from cangqing_product.runtime.kernel.runner.office_tools import build_office_tools

                    office_specs, office_fns = build_office_tools(
                        db, office_project_id,
                        change_context=(
                            change_context
                            or ChangeContext(
                                session_id=session_id, employee_id=employee_id,
                                user_id=user_id,
                                origin_type=("web_session" if channel in (None, "web") else "channel_session"),
                                origin_id=session_id or "",
                                turn_key=f"{session_id}:{os.urandom(6).hex()}",
                            )
                        ),
                    )
                    existing = {s.name for s in specs}
                    specs.extend(s for s in office_specs if s.name not in existing)
                    fns.update(office_fns)
        except Exception:  # noqa: BLE001 - 办公文件工具失败不影响普通对话
            logger.exception("办公文件工具装配失败: session=%s", session_id)

    # 代码技能：提示词与可执行工具使用同一份用户覆盖后的有效技能集。
    try:
        code_skills = [
            s for s in effective_skills if s.get("execution_type") == "code"
        ]
        if code_skills:
            run_spec = ToolSpec(
                name="skill.run",
                description=(
                    "运行当前用户可用的代码型技能（无网络、只读根文件系统沙箱）。"
                    "name 为技能名，input 为通过标准输入传给代码的文本。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "技能名"},
                        "input": {"type": "string", "description": "技能标准输入，可为空"},
                    },
                    "required": ["name"],
                },
            )
            if run_spec.name not in {s.name for s in specs}:
                specs.append(run_spec)

            async def _run_skill(tc: ToolCall) -> Any:
                from cangqing_product.runtime.kernel.sandbox import DockerSandbox

                name = str(tc.args.get("name") or "")
                target = next((s for s in code_skills if s["name"] == name), None)
                if target is None:
                    return {"ok": False, "error": f"没有启用中的代码技能: {name}"}
                result = DockerSandbox().run(
                    target.get("execution_code", ""), 10,
                    input_text=str(tc.args.get("input") or ""),
                )
                return {"skill": name, **result.as_dict()}

            fns[run_spec.name] = _run_skill
    except Exception:  # noqa: BLE001 - 技能装配失败不影响普通工具
        logger.exception("代码技能工具装配失败: employee=%s", employee_id)

    # 已安装的本地技能（场景包/导入落盘）：P0-D 经 SkillIsolation 在隔离沙箱执行，
    # 工作副本来自 staging，执行后差异经 ChangeService 登记为待审查提案。
    try:
        from cangqing_product.runtime.kernel.skills.runtime import list_runnable
        from cangqing_product.runtime.kernel.skills import isolation as skill_isolation

        runnable = runnable_skills or []
        skill_project_id = ""
        if runnable and session_id:
            skill_project_id = _session_project_id()
        if skill_isolation.skill_exec_tool_enabled() and runnable and skill_project_id:
            from cangqing_product.runtime.kernel.projects import ProjectStore
            from cangqing_product.runtime.kernel.projects.changes import (
                ChangeContext,
                ChangeService,
            )
            from cangqing_product.runtime.kernel.projects.errors import ChangeError

            project_store = ProjectStore(db)
            change_service_skill = ChangeService(db, store=project_store)
            skill_ctx = change_context or ChangeContext(
                session_id=session_id, employee_id=employee_id, user_id=user_id,
                origin_type=("web_session" if channel in (None, "web") else "channel_session"),
                origin_id=session_id or "",
                turn_key=f"{session_id}:{os.urandom(6).hex()}",
            )
            lines = [
                "运行已安装的技能脚本（受控隔离沙箱；脚本只看到 /skill 只读技能目录与"
                " /work 可写工作副本，参数中的 /work 与 /skill 对应这两个目录）。",
                "执行后工作副本差异会登记为待审查文件变更，不会直接写入正式文件；"
                "用户接受后才成为正式版本。",
                "需要 Word 原生公式（OMML）、电路图等脚本产出时，必须用本工具，"
                "不要用 office.write_docx 代替。",
                "可用技能：",
            ]
            for item in runnable:
                lines.append(f"- {item['name']}：入口 {', '.join(item.get('entrypoints') or [])}")
                if item.get("usage"):
                    lines.append(f"  用法：{item['usage']}")
            spec = ToolSpec(
                name="skill.exec",
                description="\n".join(lines),
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "技能名"},
                        "entrypoint": {
                            "type": "string",
                            "description": "技能目录内的入口脚本相对路径，默认用清单入口",
                        },
                        "args": {
                            "type": "array", "items": {"type": "string"},
                            "description": "传给入口脚本的命令行参数",
                        },
                        "input": {"type": "string", "description": "通过标准输入传入的文本"},
                        "timeout_seconds": {
                            "type": "integer", "description": "超时秒数，默认 120，最大 300",
                        },
                    },
                    "required": ["name"],
                },
            )
            if spec.name not in {s.name for s in specs}:
                specs.append(spec)

            async def _exec_skill(tc: ToolCall) -> Any:
                from cangqing_product.runtime.kernel.projects.changes import (
                    FINAL_DELIVERABLE_EXTS,
                    record_audit,
                )
                from cangqing_product.runtime.kernel.skills import isolation as iso

                name = str(tc.args.get("name") or "")
                target = next((s for s in runnable if s["name"] == name), None)
                if target is None:
                    return {"ok": False, "error": f"没有可执行的本地技能: {name}"}
                writes_files = bool(target.get("writes_files", True))
                entrypoint = str(tc.args.get("entrypoint") or target.get("entrypoint") or "")
                raw_args = tc.args.get("args") or []
                if not isinstance(raw_args, list):
                    return {"ok": False, "error": "args 必须是字符串数组"}
                args = [str(item) for item in raw_args]
                try:
                    timeout = max(1, min(int(tc.args.get("timeout_seconds") or 120), 300))
                except (TypeError, ValueError):
                    timeout = 120
                if not iso.isolation_available():
                    message = iso.isolation_unavailable_message(writes_files)
                    record_audit(
                        db, action="agent_file_write_denied", target=skill_project_id,
                        actor="system",
                        detail={
                            "reason": "skill_isolation_unavailable",
                            "skill": name, "writes_files": writes_files,
                            "origin_type": skill_ctx.origin_type,
                            "origin_id": skill_ctx.origin_id,
                        },
                        employee_id=employee_id, session_id=session_id,
                    )
                    return {
                        "ok": False, "error": message,
                        "code": "skill_isolation_unavailable",
                        "skill": name, "files": [],
                    }
                try:
                    cs_id, _ = change_service_skill._get_or_create_change_set(
                        skill_project_id, skill_ctx,
                    )
                    items = change_service_skill._get_items(cs_id)
                    work_dir = iso.materialize_workcopy(
                        project_store, project_store.blobs, skill_project_id,
                        cs_id, items,
                    )
                    before = iso.scan_workcopy(work_dir)
                    # 技能参数中引用的 /work/... 既有输入文件视为中间产物
                    # （如 exam-content.json、circuit.py），成功后从文件变更展示/统计中排除。
                    # 输出参数（--output 等）与正式交付文档（docx 等）绝不视为中间产物。
                    work_input_paths: list[str] = []
                    output_flags = {"--output", "-o", "--out", "--dest", "--target", "--save"}
                    skip_next = False
                    for raw_arg in args:
                        text_arg = str(raw_arg)
                        if skip_next:
                            skip_next = False
                            continue
                        if text_arg in output_flags:
                            skip_next = True
                            continue
                        if any(text_arg.startswith(f"{flag}=") for flag in output_flags):
                            continue
                        normalized = text_arg.replace("\\", "/")
                        if "/work/" not in normalized:
                            continue
                        rel_arg = normalized.split("/work/", 1)[1].lstrip("/")
                        ext = rel_arg.rsplit(".", 1)[-1].lower() if "." in rel_arg else ""
                        if (
                            rel_arg
                            and ".." not in rel_arg.split("/")
                            and rel_arg in before
                            and ext not in FINAL_DELIVERABLE_EXTS
                        ):
                            work_input_paths.append(rel_arg)
                    result = await asyncio.to_thread(
                        iso.run_skill_isolated,
                        skill_dir=Path(target["dir"]), entrypoint=entrypoint,
                        args=args, work_dir=work_dir, timeout_seconds=timeout,
                        input_text=str(tc.args.get("input") or ""),
                        session_id=str(session_id or ""), writes_files=writes_files,
                    )
                    files: list[dict[str, Any]] = []
                    diff_counts = {"added": 0, "modified": 0, "deleted": 0, "renamed": 0}
                    if result.ok:
                        after = iso.scan_workcopy(work_dir)
                        diff = iso.diff_snapshots(before, after)
                        if any(
                            diff[key] for key in ("added", "modified", "deleted", "renamed")
                        ):
                            registered = iso.register_workcopy_diff(
                                change_service_skill, skill_project_id,
                                work_dir, skill_ctx, diff,
                            )
                            files = registered["files"]
                            diff_counts = registered["counts"]
                        change_set_id = cs_id if files else None
                        if work_input_paths:
                            try:
                                marked = change_service_skill.mark_intermediate(
                                    skill_project_id, cs_id, work_input_paths,
                                )
                                if marked:
                                    logger.debug(
                                        "技能中间产物已不计入文件变更: skill=%s paths=%s",
                                        name, marked,
                                    )
                            except Exception:  # noqa: BLE001 - 标记失败不影响技能执行
                                logger.debug("技能中间产物标记失败", exc_info=True)
                    else:
                        change_set_id = None
                except Exception as exc:  # noqa: BLE001
                    if any(c.__name__ in ("IsolationError", "ChangeError", "ProjectError")
                           for c in type(exc).__mro__):
                        return {"ok": False, "error": str(exc), "skill": name, "files": []}
                    logger.exception("技能隔离执行失败: employee=%s skill=%s", employee_id, name)
                    return {
                        "ok": False, "error": f"技能执行失败: {type(exc).__name__}",
                        "skill": name, "files": [],
                    }
                try:
                    from cangqing_product.runtime.kernel.skills import SkillStore
                    from cangqing_product.runtime.kernel.skills.events import emit_skill_event

                    store = SkillStore(db)
                    record = next(
                        (s for s in store.list(employee_id) if s["name"] == name), None
                    )
                    status = "completed" if result.ok else (
                        "timeout" if "超时" in (result.error or "") else "failed"
                    )
                    if record is not None:
                        store.record_run(
                            employee_id, record["id"], session_id=str(session_id or ""),
                            entrypoint=entrypoint, args=args, exit_code=result.exit_code,
                            duration_ms=result.duration_ms, stdout=result.stdout,
                            stderr=result.stderr, output_files=files, status=status,
                            error=result.error, executor=result.executor,
                            limit_reason=result.limit_reason, limits=result.limits,
                        )
                        emit_skill_event(
                            db, employee_id=employee_id, event_type="skill_run",
                            session_id=str(session_id) if session_id else None,
                            payload={
                                "skill_id": record["id"], "skill_name": name,
                                "entrypoint": entrypoint, "status": status,
                                "exit_code": result.exit_code,
                                "duration_ms": result.duration_ms,
                                "output_count": len(files),
                                "error_tail": (result.error or "")[-500:],
                                "executor": result.executor,
                                "limit_reason": result.limit_reason,
                                "limits": result.limits,
                            },
                        )
                except Exception:  # noqa: BLE001 - 留痕失败不影响执行结果
                    logger.exception("技能执行留痕失败: employee=%s skill=%s", employee_id, name)
                return {
                    "skill": name, "files": files,
                    "pending_review": bool(files),
                    "change_set_id": change_set_id if result.ok and files else None,
                    "changes": diff_counts,
                    **result.as_dict(),
                }

            fns["skill.exec"] = _exec_skill
    except Exception:  # noqa: BLE001 - 本地技能工具失败不影响普通对话
        logger.exception("本地技能工具装配失败: employee=%s", employee_id)

    # 联网搜索/访问：只有后台开启「联网能力」后才暴露给模型。
    try:
        from cangqing_product.runtime.kernel.web import WebSettingsStore

        if WebSettingsStore(db).get()["enabled"]:
            search_spec = ToolSpec(
                name="web.search",
                description="联网搜索互联网；返回标题、URL、摘要。适合最新信息、外部资料。",
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "搜索关键词"},
                        "count": {"type": "integer", "description": "结果数量，1-10"},
                    },
                    "required": ["query"],
                },
            )
            fetch_spec = ToolSpec(
                name="web.fetch",
                description="打开一个 http/https 网页并提取正文，适合阅读搜索结果。",
                parameters={
                    "type": "object",
                    "properties": {"url": {"type": "string", "description": "网页 URL"}},
                    "required": ["url"],
                },
            )
            specs.extend([search_spec, fetch_spec])

            async def _web_search(tc: ToolCall) -> Any:
                from cangqing_product.runtime.kernel.web import search

                return await search(db, str(tc.args.get("query") or ""), tc.args.get("count"))

            async def _web_fetch(tc: ToolCall) -> Any:
                from cangqing_product.runtime.kernel.web import fetch

                return await fetch(db, str(tc.args.get("url") or ""))

            fns["web.search"] = _web_search
            fns["web.fetch"] = _web_fetch
    except Exception:  # noqa: BLE001 - 联网工具失败不影响本地工具
        logger.exception("联网工具装配失败: employee=%s", employee_id)
    # 统一 Tool Registry：登记内部工具稳定元数据（外部连接器元数据由 Manager 同步）
    try:
        from cangqing_product.runtime.connectors.registry import get_tool_registry

        internal_specs = [spec for spec in specs if spec.name not in external_names]
        get_tool_registry().sync_internal_specs(internal_specs)
    except Exception:  # noqa: BLE001 - 元数据登记失败不影响工具装配
        logger.debug("内部工具元数据登记失败", exc_info=True)
    return specs, fns


def _declared_connectors(
    db: Database, employee_id: str, *, employee_config: dict[str, Any] | None = None,
):
    if employee_config is not None:
        config = employee_config
    else:
        rows = db.query(
            "SELECT config FROM employee WHERE id = ? AND tenant_id = ?",
            (employee_id, resolve_tenant_id(db=db)),
        )
        if not rows:
            return []
        config = json_load(rows[0][0], {})
    pack = config.get("pack") if isinstance(config, dict) else None
    tools = pack.get("tools") if isinstance(pack, dict) else None
    raw = tools.get("connectors") if isinstance(tools, dict) else None
    if not isinstance(raw, list):
        return []
    from cangqing_product.runtime.pack.models import ConnectorDecl

    out = []
    for item in raw:
        try:
            out.append(ConnectorDecl.model_validate(item))
        except Exception:  # noqa: BLE001 - 跳过非法声明，导入校验负责报错
            continue
    return out
