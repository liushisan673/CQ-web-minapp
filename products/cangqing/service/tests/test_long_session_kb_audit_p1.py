"""P1：轻量会话鉴权、历史加载上限、摘要超时/缓存/增量、kb.search 异步去重、审计批量。"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from cangqing_product.bff import create_app
from cangqing_product.runtime.kernel.graph import import_pack, parse_pack_file
from cangqing_product.runtime.kernel.license import LicenseFacade
from cangqing_product.runtime.kernel.llm import embeddings as embeddings_module
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.runner import memory_compact
from cangqing_product.runtime.kernel.runner.audit import (
    AuditRecorder,
    AuditedModel,
    make_audit_ctx,
)
from cangqing_product.runtime.kernel.runner.builtin_tools import _kb_search
from cangqing_product.runtime.kernel.llm.base import ToolCall
from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database

IDENTITY = {"x-cq-user": "admin", "x-cq-role": "admin", "x-cq-tenant-id": "default"}
FIXTURE = Path(__file__).resolve().parents[1] / "tests_legacy" / "fixtures" / "contract-reviewer"


def _init_db(db_url: str, monkeypatch) -> Database:
    monkeypatch.setenv("CQ_DB_URL", db_url)
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    db = Database(tenant_id="default")
    db.init()
    data = parse_pack_file(FIXTURE / "pack.yaml")
    import_pack(
        data, db, content_root=FIXTURE, license_facade=LicenseFacade.load_dev(),
    )
    return db


# ---------------------------------------------------------------- 轻量会话鉴权
async def test_session_meta_and_messages_limit_endpoint(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    db = _init_db(f"sqlite:///{tmp_path}/session-meta.db", monkeypatch)
    store = ProjectStore(db)
    project = store.create(name="P1 项目", employee_id="contract-reviewer", owner_id="admin")
    session = store.create_session(project["id"], "admin")
    sid = session["session_id"]
    for index in range(6):
        store.append_message(sid, "user" if index % 2 == 0 else "assistant", f"msg-{index}")

    app = build_component_app("kernel")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://kernel") as client:
        meta = await client.get(f"/sessions/{sid}/meta", headers=IDENTITY)
        assert meta.status_code == 200, meta.text
        payload = meta.json()
        assert payload["project_id"] == project["id"]
        assert payload["channel"] == "web"
        assert "items" not in payload

        msgs = await client.get(f"/sessions/{sid}/messages", headers=IDENTITY)
        assert msgs.status_code == 200
        body = msgs.json()
        assert len(body["items"]) == 6
        assert body["limit"] == 500

        limited = await client.get(
            f"/sessions/{sid}/messages?limit=2", headers=IDENTITY,
        )
        assert limited.status_code == 200
        items = limited.json()["items"]
        assert [item["content"] for item in items] == ["msg-4", "msg-5"]
        assert limited.json()["limit"] == 2

        # 轻量 meta 接口不得读取消息列表
        original_messages = ProjectStore.messages

        def _forbid(self, session_id, **_kwargs):
            raise AssertionError("session meta 不应读取消息列表")

        monkeypatch.setattr(ProjectStore, "messages", _forbid)
        meta2 = await client.get(f"/sessions/{sid}/meta", headers=IDENTITY)
        assert meta2.status_code == 200
        monkeypatch.setattr(ProjectStore, "messages", original_messages)
    db.close()


async def test_bff_authorize_uses_meta_and_reuses_run_conversation_cache(monkeypatch):
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_RUN_SESSION_CACHE_TTL_SECONDS", "60")
    kernel_calls: list[tuple[str, str]] = []
    core_calls: list[tuple[str, str]] = []

    async def kernel_handler(request: httpx.Request) -> httpx.Response:
        kernel_calls.append((request.method, request.url.path))
        if request.url.path == "/sessions/s1/meta":
            return httpx.Response(200, json={
                "session_id": "s1", "project_id": "p1", "channel": "web",
            })
        if request.url.path == "/sessions/s1/messages":
            return httpx.Response(200, json={
                "session_id": "s1", "project_id": "p1", "channel": "web", "items": [],
            })
        if request.url.path == "/projects/p1":
            return httpx.Response(200, json={
                "project": {"id": "p1", "status": "active"}, "role": "owner",
            })
        return httpx.Response(404, json={"detail": "not found"})

    async def core_handler(request: httpx.Request) -> httpx.Response:
        core_calls.append((request.method, request.url.path))
        if request.method == "POST" and request.url.path == "/v1/runs":
            return httpx.Response(202, json={
                "run_id": "r1", "conversation_id": "s1", "status": "queued",
            })
        if request.method == "GET" and request.url.path == "/v1/runs/r1":
            return httpx.Response(200, json={
                "run_id": "r1", "conversation_id": "s1", "status": "completed",
            })
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "x"}})

    app = create_app(
        jwt_secret="test-secret",
        kernel_transport=httpx.MockTransport(kernel_handler),
        core_transport=httpx.MockTransport(core_handler),
        channel_transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})),
        gateway_transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://bff") as client:
        created = await client.post(
            "/api/runs",
            headers=IDENTITY,
            json={
                "project_id": "p1", "session_id": "s1",
                "employee_id": "emp-1", "message": "你好",
            },
        )
        assert created.status_code == 202, created.text
        assert ("GET", "/sessions/s1/meta") in kernel_calls
        assert ("GET", "/sessions/s1/messages") not in kernel_calls

        # /api/runs/{id} 复用创建 Run 时的会话归属缓存（仅 1 次 core.get_run）
        detail = await client.get("/api/runs/r1", headers=IDENTITY)
        assert detail.status_code == 200, detail.text
        assert [c for c in core_calls if c == ("GET", "/v1/runs/r1")] == [
            ("GET", "/v1/runs/r1"),
        ]


def test_project_messages_limit_returns_recent_in_order(tmp_path, monkeypatch):
    db = _init_db(f"sqlite:///{tmp_path}/msg-limit.db", monkeypatch)
    store = ProjectStore(db)
    project = store.create(name="limit", employee_id="contract-reviewer", owner_id="admin")
    session = store.create_session(project["id"], "admin")
    sid = session["session_id"]
    for i in range(5):
        store.append_message(sid, "user", f"m{i}")
    assert len(store.messages(sid)) == 5
    recent = store.messages(sid, limit=2)
    assert [m["content"] for m in recent] == ["m3", "m4"]
    db.close()


# ---------------------------------------------------------------- 摘要压缩
def _compact_messages(count: int = 6, *, previous: str = "") -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    if previous:
        messages.append({"role": "system", "content": previous})
    for i in range(count):
        messages.append({
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"历史消息 {i}：关键事实 F{i}",
        })
    return messages


async def test_memory_compact_timeout_fallback_preserves_previous(monkeypatch):
    import cangqing_product.runtime.kernel.llm as llm_mod

    monkeypatch.setattr(memory_compact, "TRIGGER_MESSAGES", 4)
    monkeypatch.setattr(memory_compact, "KEEP_MESSAGES", 2)
    monkeypatch.setattr(memory_compact, "ENABLED", True)
    monkeypatch.setenv("CQ_MEMORY_COMPACT_TIMEOUT_SECONDS", "0.05")
    memory_compact.clear_summary_cache()

    class _SlowModel:
        provider = "mock"

        async def ainvoke(self, messages, tools=None):
            await asyncio.sleep(0.3)
            return SimpleNamespace(text="slow")

    monkeypatch.setattr(llm_mod, "get_model", lambda **kwargs: _SlowModel())
    started = time.monotonic()
    result = await memory_compact.compact_messages(
        _compact_messages(previous="[Archived Context Summary]\n旧事实 OLD"),
        employee_id="emp-1",
    )
    elapsed = time.monotonic() - started
    assert elapsed < 0.25  # 超时后快速回退，不等模型
    assert len(result) < 6
    assert "[Archived Context Summary]" in result[0]["content"]
    assert "旧事实 OLD" in result[0]["content"]  # 旧摘要保留
    checkpoint = result[1]["content"]
    assert "[Archived Context Summary]" in checkpoint
    assert "旧事实 OLD" in checkpoint
    assert "较早对话已压缩为原始摘录" in checkpoint
    memory_compact.clear_summary_cache()


async def test_memory_compact_summary_cache_and_incremental_previous(monkeypatch):
    import cangqing_product.runtime.kernel.llm as llm_mod

    monkeypatch.setattr(memory_compact, "TRIGGER_MESSAGES", 4)
    monkeypatch.setattr(memory_compact, "KEEP_MESSAGES", 2)
    monkeypatch.setattr(memory_compact, "ENABLED", True)
    monkeypatch.setenv("CQ_MEMORY_COMPACT_TIMEOUT_SECONDS", "3")
    monkeypatch.setenv("CQ_MEMORY_SUMMARY_CACHE_TTL_SECONDS", "300")
    memory_compact.clear_summary_cache()
    calls = {"n": 0}
    prompts: list[str] = []

    class _FastModel:
        provider = "mock"

        async def ainvoke(self, messages, tools=None):
            calls["n"] += 1
            prompts.append("\n".join(str(m.get("content") or "") for m in messages))
            return SimpleNamespace(text="摘要 NEW-SUMMARY")

    monkeypatch.setattr(llm_mod, "get_model", lambda **kwargs: _FastModel())
    messages = _compact_messages(previous="[Archived Context Summary]\n旧事实 OLD")
    first = await memory_compact.compact_messages(messages, employee_id="emp-1")
    assert calls["n"] == 1
    assert "旧事实 OLD" in prompts[0]  # 已有归档摘要参与本次压缩
    assert "旧事实 OLD" in first[0]["content"]  # 旧摘要仍保留
    assert "NEW-SUMMARY" in first[1]["content"]
    # 相同输入命中摘要缓存，不重复调用模型
    second = await memory_compact.compact_messages(messages, employee_id="emp-1")
    assert calls["n"] == 1
    assert "NEW-SUMMARY" in second[1]["content"]
    memory_compact.clear_summary_cache()


# ---------------------------------------------------------------- 知识库检索
def _kb_hit() -> dict[str, Any]:
    return {
        "file": "付款条款.md", "doc_id": "d1", "chunk": 0, "kind": "text",
        "heading_path": "", "locator": "L1", "score": 0.9,
        "text": "合同验收后 30 日内付款。", "total_chars": 14,
    }


async def test_kb_search_offloads_to_thread_and_dedupes_query(tmp_path, monkeypatch):
    from cangqing_product.runtime.kernel import knowledge

    monkeypatch.setenv("CQ_KB_SEARCH_TO_THREAD_ENABLED", "1")
    db = Database(f"sqlite:///{tmp_path}/kb-async.db")
    db.init()
    calls = {"n": 0}

    def _blocking_search(self, employee_id, query, **kwargs):
        calls["n"] += 1
        time.sleep(0.08)  # 模拟同步检索/嵌入耗时
        return [_kb_hit()]

    monkeypatch.setattr(knowledge.KnowledgeStore, "search", _blocking_search)

    # 事件循环不被阻塞（to_thread 执行）
    ticks = {"n": 0, "done": False}

    async def _ticker():
        while not ticks["done"]:
            ticks["n"] += 1
            await asyncio.sleep(0.01)

    ticker = asyncio.create_task(_ticker())
    try:
        result = await _kb_search(
            db, "emp-1",
            ToolCall(id="kb1", name="kb.search", args={"query": "付款", "top_k": 2}),
            state={"budget": 5000, "used": 0, "seen": set()},
        )
    finally:
        ticks["done"] = True
        await ticker
    assert ticks["n"] >= 2
    assert result and result[0]["chunk"] == 0
    assert calls["n"] == 1

    # 同一轮相同 query/top_k 复用检索结果（不重复检索），chunk 去重语义保持
    state = {"budget": 5000, "used": 0, "seen": set()}
    await _kb_search(
        db, "emp-1",
        ToolCall(id="kb2", name="kb.search", args={"query": "付款", "top_k": 2}),
        state,
    )
    again = await _kb_search(
        db, "emp-1",
        ToolCall(id="kb3", name="kb.search", args={"query": "付款", "top_k": 2}),
        state,
    )
    assert calls["n"] == 2  # 仅首次检索，第二次命中本轮搜索缓存
    assert any(item.get("already_returned") for item in again if item.get("doc_id"))
    db.close()


def test_prewarm_embedding_respects_backend_and_switch(monkeypatch):
    model = embeddings_module.LocalOnnxEmbedding(None)
    loaded = {"called": 0}

    def _load():
        loaded["called"] += 1
        return object(), object()

    monkeypatch.setattr(model, "_load", _load)
    monkeypatch.setattr(embeddings_module, "get_embedding_model", lambda db=None: model)
    monkeypatch.setenv("CQ_KB_PREWARM_ONNX_ENABLED", "1")
    assert embeddings_module.prewarm_embedding(None) is True
    assert loaded["called"] == 1

    monkeypatch.setenv("CQ_KB_PREWARM_ONNX_ENABLED", "0")
    assert embeddings_module.prewarm_embedding(None) is False
    assert loaded["called"] == 1

    monkeypatch.setenv("CQ_KB_PREWARM_ONNX_ENABLED", "1")
    monkeypatch.setattr(embeddings_module, "get_embedding_model", lambda db=None: object())
    assert embeddings_module.prewarm_embedding(None) is False


# ---------------------------------------------------------------- 审计批量
def test_audit_non_critical_batch_and_critical_events_sync(tmp_path, monkeypatch):
    db = Database(f"sqlite:///{tmp_path}/audit-batch.db")
    db.init()
    monkeypatch.setenv("CQ_AUDIT_BATCH_ENABLED", "1")
    monkeypatch.delenv("CQ_AUDIT_BATCH_EVENT_TYPES", raising=False)
    recorder = AuditRecorder(db, tenant_id="default")

    def _count() -> int:
        return int(db.query("SELECT COUNT(*) FROM audit_event")[0][0])

    recorder.emit(employee_id="e1", event_type="model_call", actor="employee:e1",
                  session_id="s1", payload={"turn": 1})
    recorder.emit(employee_id="e1", event_type="prompt_composition", actor="employee:e1",
                  session_id="s1", payload={})
    assert _count() == 0  # 非关键诊断事件暂存批量

    recorder.emit(employee_id="e1", event_type="tool_call", actor="employee:e1",
                  session_id="s1", payload={"tool": "kb.search"})
    recorder.emit(employee_id="e1", event_type="permission_denied", actor="employee:e1",
                  session_id="s1", payload={"tool": "kb.search"})
    assert _count() == 2  # 关键事件实时落库

    recorder.emit(employee_id="e1", event_type="model_thought", actor="employee:e1",
                  session_id="s1", payload={"text": "thinking"})
    assert _count() == 2
    events = recorder.query_events(session_id="s1")
    assert _count() == 5
    assert {item["event_type"] for item in events} == {
        "model_call", "prompt_composition", "tool_call",
        "permission_denied", "model_thought",
    }

    # 开关关闭：全部同步写入
    monkeypatch.setenv("CQ_AUDIT_BATCH_ENABLED", "0")
    recorder.emit(employee_id="e1", event_type="model_call", actor="employee:e1",
                  session_id="s1", payload={})
    assert _count() == 6
    db.close()


def test_model_call_flushes_buffered_audit_events_immediately(tmp_path, monkeypatch):
    """模型调用结束即落库：跨进程审计查询无需等 run 结束才能看到 model_call。"""
    from cangqing_product.runtime.kernel.llm.base import ModelReply

    db = Database(f"sqlite:///{tmp_path}/audit-model-flush.db")
    db.init()
    monkeypatch.setenv("CQ_AUDIT_BATCH_ENABLED", "1")
    monkeypatch.delenv("CQ_AUDIT_BATCH_EVENT_TYPES", raising=False)
    recorder = AuditRecorder(db, tenant_id="default")

    class _FakeModel:
        provider = "fake-provider"

        async def ainvoke(self, messages, tools=None):
            return ModelReply(text="ok", tool_calls=[], usage={"total_tokens": 3})

    import asyncio

    actx = make_audit_ctx(recorder, "e1", "s1", "web")
    model = AuditedModel(_FakeModel(), actx)
    reply = asyncio.run(model.ainvoke([{"role": "user", "content": "hi"}]))
    assert reply.text == "ok"
    # 不调用 query_events（不做读前 flush），模型调用事件也应已落库
    rows = db.query(
        "SELECT event_type FROM audit_event WHERE session_id = ? ORDER BY ts",
        ("s1",),
    )
    assert "model_call" in {str(r[0]) for r in rows}
    db.close()
