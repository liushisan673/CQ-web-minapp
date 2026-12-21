"""会话执行链路事件：call_id / round_id / result_preview / human_confirm / 事件类型过滤。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from cangqing_product.runtime.audit.query import AuditQuery
from cangqing_product.runtime.kernel.llm.base import ModelReply, ToolCall
from cangqing_product.runtime.kernel.runner.audit import (
    AuditRecorder,
    AuditedModel,
    AuditedTool,
    make_audit_ctx,
    reset_audit_round_id,
    set_audit_round_id,
)
from cangqing_product.runtime.services.cangqing_executor import CangqingKernelExecutor
from cangqing_core.executor import ExecutionContext
from cangqing_core.schemas import CoreRequest
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path):
    database = Database(f"sqlite:///{tmp_path}/execution-chain.db")
    database.init()
    return database


def test_audited_tool_records_call_id_round_id_and_result_preview(db):
    seen: list[dict] = []

    async def inner(_tool_call):
        return {"ok": True, "path": "交付/报告.md"}

    actx = make_audit_ctx(
        AuditRecorder(db, tenant_id="default"), "emp-1", "session-1", "web",
    )
    tool = AuditedTool(
        "project.read_file", inner, actx, observer=lambda event: seen.append(event),
    )
    token = set_audit_round_id("run-1")
    try:
        asyncio.run(tool(ToolCall(id="call-1", name="project.read_file", args={"path": "a.md"})))
    finally:
        reset_audit_round_id(token)
    page = AuditQuery(db, tenant_id="default").search(session_id="session-1")
    assert len(page.items) == 1
    payload = page.items[0]["payload"]
    assert payload["call_id"] == "call-1"
    assert payload["round_id"] == "run-1"
    assert "交付/报告.md" in payload["result_preview"]
    assert seen[0]["phase"] == "started" and seen[0]["call_id"] == "call-1"
    assert seen[1]["phase"] == "finished" and seen[1]["call_id"] == "call-1"


def test_model_thought_and_tool_events_share_model_turn(db):
    class FakeModel:
        provider = "fake"

        async def ainvoke(self, messages, tools=None):
            return ModelReply(text="回答", model="fake")

    async def inner(_tool_call):
        return {"ok": True}

    actx = make_audit_ctx(
        AuditRecorder(db, tenant_id="default"), "emp-1", "session-2", "web",
    )
    model = AuditedModel(FakeModel(), actx)
    tool = AuditedTool("kb_search", inner, actx)
    asyncio.run(model.ainvoke([{"role": "user", "content": "一"}]))
    asyncio.run(model.ainvoke([
        {"role": "assistant", "content": "回答"},
        {"role": "user", "content": "二"},
    ]))
    asyncio.run(tool(ToolCall(id="call-2", name="kb_search", args={})))
    items = AuditQuery(db, tenant_id="default").search(session_id="session-2").items
    model_turns = [
        item["payload"].get("turn") for item in items if item["event_type"] == "model_call"
    ]
    tool_payload = next(
        item["payload"] for item in items if item["event_type"] == "tool_call"
    )
    assert model_turns == [0, 1]
    # 工具调用发生在第二轮模型调用之后，应携带同一 0-based 轮次
    assert tool_payload["turn"] == 1


def test_audit_query_filters_multiple_event_types(db):
    recorder = AuditRecorder(db, tenant_id="default")
    recorder.emit(
        employee_id="emp-1", event_type="message_in", actor="human:u",
        session_id="session-1", channel="web", payload={"text_preview": "hi"},
    )
    recorder.emit(
        employee_id="emp-1", event_type="model_call", actor="employee:emp-1",
        session_id="session-1", channel="web", payload={"turn": 1},
    )
    recorder.emit(
        employee_id="emp-1", event_type="tool_call", actor="employee:emp-1",
        session_id="session-1", channel="web", payload={"tool": "kb_search"},
    )
    page = AuditQuery(db, tenant_id="default").search(
        session_id="session-1",
        event_types=["model_call", "tool_call"],
    )
    assert sorted(item["event_type"] for item in page.items) == ["model_call", "tool_call"]


@pytest.mark.asyncio
async def test_executor_resume_records_human_confirm_and_round_metadata(db):
    appended: list[dict] = []

    class Store:
        def append_message(self, session_id, role, content, meta=None):
            appended.append({"session_id": session_id, "role": role, "meta": meta or {}})

    class Runner:
        def __init__(self) -> None:
            self.recorder = AuditRecorder(db, tenant_id="default")
            self.calls: list[tuple] = []

        async def resume(self, *args, **kwargs):
            self.calls.append(("resume", args, kwargs))
            return SimpleNamespace(
                session_id="session-1", status="completed", final_text="已完成",
                interrupts=[], event_ids=[], meta={},
            )

        async def run(self, *args, **kwargs):
            self.calls.append(("run", args, kwargs))
            return SimpleNamespace(
                session_id="session-1", status="completed", final_text="已完成",
                interrupts=[], event_ids=[], meta={},
            )

    class Sink:
        async def emit(self, *args, **kwargs):
            return None

        async def artifact(self, **kwargs):
            return None

    request = CoreRequest.model_validate({
        "tenant_id": "00000000-0000-4000-8000-000000000001",
        "actor": {"type": "user", "id": "alice"},
        "permission_context": {"roles": ["member"]},
        "agent": {
            "id": "cangqing_product.runtime.employee.e_demo",
            "version": "current",
            "prompt_ref": "cangqing://employees/demo/prompt/current",
            "tools": [],
            "capabilities": ["chat"],
        },
        "conversation_id": "session-1",
        "input": {"message": "继续"},
        "metadata": {"employee_id": "emp-1", "project_id": "project-1"},
    })
    context = ExecutionContext(
        run_id="run-9",
        request=request,
        cancel_event=asyncio.Event(),
        resume={"approval_id": "a-1", "decision": "approved", "input": {}, "actor_id": "bob"},
    )
    runner = Runner()
    await CangqingKernelExecutor(runner, message_store=Store()).execute(context, Sink())

    operation, _args, kwargs = runner.calls[0]
    assert operation == "resume"
    assert kwargs["round_id"] == "run-9"
    assert appended[-1]["meta"]["round_id"] == "run-9"

    page = AuditQuery(db, tenant_id="default").search(
        session_id="session-1", event_types=["human_confirm"],
    )
    assert len(page.items) == 1
    payload = page.items[0]["payload"]
    assert payload["decision"] == "confirm"
    assert payload["round_id"] == "run-9"
    assert page.items[0]["actor"] == "human:bob"
