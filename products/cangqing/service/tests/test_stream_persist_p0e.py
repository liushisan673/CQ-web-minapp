"""P0-E：模型 delta 合并、边界 flush、取消/异常不丢文本、消息一致性与观测异步写入。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from cangqing_product.runtime.observability.metrics import RunMetrics
from cangqing_product.runtime.observability.observation_writer import (
    ObservationWriter,
    drain_observations,
    reset_observations,
)
from cangqing_product.runtime.services.cangqing_executor import CangqingKernelExecutor
from cangqing_product.runtime.services.stream_delta import DeltaMerger


# ---------------------------------------------------------------- DeltaMerger
async def test_delta_merger_first_immediate_window_and_flush():
    emits: list[tuple[str, int]] = []
    emitted_count = {"n": 0}
    clock = {"t": 0.0}

    async def _emit(text: str, turn: int) -> None:
        emits.append((text, turn))

    def _on_emit() -> None:
        emitted_count["n"] += 1

    merger = DeltaMerger(
        _emit, interval_ms=50, char_window=10,
        on_emit=_on_emit, now_fn=lambda: clock["t"],
    )
    await merger.add("你", 1)
    assert emits == [("你", 1)]  # 首个 delta 立即发送
    assert emitted_count["n"] == 1
    assert merger.pending == ""

    # 时间窗内的小 chunk 应聚合
    clock["t"] = 0.01
    await merger.add("好", 1)
    clock["t"] = 0.02
    await merger.add("，", 1)
    assert emits == [("你", 1)]
    assert merger.pending == "好，"

    # 时间窗到达后，下一个 chunk 到来时立即 flush（包含本次 chunk）
    clock["t"] = 0.07
    await merger.add("世", 1)
    assert emits == [("你", 1), ("好，世", 1)]

    # 显式 flush 边界
    clock["t"] = 0.08
    await merger.add("界", 1)
    assert merger.pending == "界"
    await merger.flush()
    assert emits == [("你", 1), ("好，世", 1), ("界", 1)]
    await merger.flush()  # 幂等
    assert len(emits) == 3


async def test_delta_merger_char_window_turn_change_and_disabled():
    emits: list[tuple[str, int]] = []

    async def _emit(text: str, turn: int) -> None:
        emits.append((text, turn))

    merger = DeltaMerger(_emit, enabled=True, interval_ms=1000, char_window=3)
    await merger.add("a", 1)
    assert emits == [("a", 1)]
    await merger.add("b", 1)
    assert emits == [("a", 1)]
    await merger.add("c", 1)
    await merger.add("d", 1)
    assert emits == [("a", 1), ("bcd", 1)]  # 字数窗触发

    # turn 切换时先 flush 旧 turn 缓冲，再直发新 turn 首个 delta
    await merger.add("e", 1)  # pending -> flushed on turn change
    await merger.add("f", 2)
    await merger.flush()
    assert emits == [("a", 1), ("bcd", 1), ("e", 1), ("f", 2)]

    emits.clear()
    disabled = DeltaMerger(_emit, enabled=False, interval_ms=50, char_window=100)
    await disabled.add("x", 1)
    await disabled.add("y", 1)
    await disabled.add("z", 1)
    assert emits == [("x", 1), ("y", 1), ("z", 1)]
    assert disabled.pending == ""


async def test_delta_merger_reads_env_config(monkeypatch):
    monkeypatch.setenv("CQ_STREAM_DELTA_MERGE_ENABLED", "0")
    emits: list[tuple[str, int]] = []

    async def _emit(text: str, turn: int) -> None:
        emits.append((text, turn))

    merger = DeltaMerger(_emit)
    await merger.add("a", 1)
    await merger.add("b", 1)
    assert emits == [("a", 1), ("b", 1)]

    monkeypatch.delenv("CQ_STREAM_DELTA_MERGE_ENABLED")
    monkeypatch.setenv("CQ_STREAM_DELTA_FLUSH_INTERVAL_MS", "25")
    monkeypatch.setenv("CQ_STREAM_DELTA_FLUSH_CHARS", "4")
    configured = DeltaMerger(_emit)
    assert configured._interval_ms == 25.0
    assert configured._char_window == 4


# ---------------------------------------------------------------- 执行器集成
class _Sink:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    async def emit(self, event_type: str, data: dict[str, Any] | None = None) -> None:
        self.events.append((event_type, dict(data or {})))

    async def artifact(self, **kwargs: Any) -> None:
        self.events.append(("artifact", dict(kwargs)))


class _MessageStore:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str, str, dict[str, Any] | None]] = []

    def append_message(self, session_id: str, role: str, content: str, meta=None) -> None:
        self.messages.append((session_id, role, content, meta))


class _FakeRunner:
    db = None
    tenant_id = "default"
    recorder = None

    def __init__(self, script: Any, final_text: str) -> None:
        self.script = script
        self.final_text = final_text

    async def run(self, employee_id: str, message: str, **kwargs: Any):
        await self.script(
            kwargs.get("model_observer"), kwargs.get("tool_observer"),
        )
        return SimpleNamespace(
            session_id=kwargs.get("session_id") or "sess-1",
            interrupts=[],
            status="completed",
            final_text=self.final_text,
            event_ids=[],
            meta={},
        )

    async def pending_interrupts(self, session_id: str):
        return []


def _context(cancel_event: asyncio.Event | None = None) -> Any:
    request = SimpleNamespace(
        conversation_id="sess-1",
        tenant_id="tenant-1",
        run_id="run-1",
        actor=SimpleNamespace(id="alice", display_name="Alice"),
        agent=SimpleNamespace(id="agent-1"),
        input=SimpleNamespace(message="你好"),
        metadata={"employee_id": "emp-1", "project_id": "proj-1", "session_id": "sess-1"},
    )
    return SimpleNamespace(
        request=request,
        cancel_event=cancel_event or asyncio.Event(),
        resume=None,
        run_id="run-1",
        services={},
    )


async def test_executor_merges_deltas_flushes_at_end_and_keeps_messages(monkeypatch):
    monkeypatch.setenv("CQ_STREAM_DELTA_MERGE_ENABLED", "1")
    monkeypatch.setenv("CQ_STREAM_DELTA_FLUSH_INTERVAL_MS", "5000")
    monkeypatch.setenv("CQ_STREAM_DELTA_FLUSH_CHARS", "200")

    async def script(model_observer, _tool_observer):
        await model_observer({"phase": "start"})
        for piece in ["你", "好", "，", "世", "界"]:
            await model_observer({"text": piece})

    sink = _Sink()
    store = _MessageStore()
    context = _context()
    metrics = RunMetrics(run_id="run-1", session_id="sess-1", employee_id="emp-1")
    executor = CangqingKernelExecutor(_FakeRunner(script, "你好，世界"), message_store=store)
    await executor._execute(context, sink, metrics)

    deltas = [data["text"] for event, data in sink.events if event == "model_delta"]
    assert deltas == ["你", "好，世界"]  # 首个直发 + 其余合并
    assert "".join(deltas) == "你好，世界"
    messages = [data["text"] for event, data in sink.events if event == "model_message"]
    assert messages == ["你好，世界"]
    event_types = [event for event, _ in sink.events]
    assert event_types[0] == "run_started"
    assert event_types.index("model_message") < len(event_types)
    assert event_types[-1] == "run_finished"
    # 模型流式先于 model_message
    last_delta_index = max(i for i, item in enumerate(sink.events) if item[0] == "model_delta")
    model_message_index = event_types.index("model_message")
    assert last_delta_index < model_message_index
    # 用户消息与最终助手消息完整落库（assistant 不重复）
    assert [m[1:3] for m in store.messages] == [("user", "你好"), ("assistant", "你好，世界")]


async def test_executor_flushes_delta_before_tool_events_and_turn_switch(monkeypatch):
    monkeypatch.setenv("CQ_STREAM_DELTA_MERGE_ENABLED", "1")
    monkeypatch.setenv("CQ_STREAM_DELTA_FLUSH_INTERVAL_MS", "5000")
    monkeypatch.setenv("CQ_STREAM_DELTA_FLUSH_CHARS", "200")

    async def script(model_observer, tool_observer):
        await model_observer({"phase": "start"})
        await model_observer({"text": "分析"})
        await model_observer({"text": "中"})
        await tool_observer({"phase": "started", "tool": "kb.search"})
        await tool_observer({"phase": "finished", "tool": "kb.search", "duration_ms": 3})
        await model_observer({"phase": "start"})
        await model_observer({"text": "结论"})

    sink = _Sink()
    context = _context()
    executor = CangqingKernelExecutor(
        _FakeRunner(script, "分析中结论"), message_store=_MessageStore(),
    )
    await executor._execute(context, sink, None)
    indexed = list(enumerate(sink.events))
    def index_of(predicate):
        return next(i for i, (_e, data) in indexed if predicate(data))
    # 工具事件之前已 flush 第一轮剩余缓冲
    tool_start_idx = next(i for i, (e, _d) in enumerate(sink.events) if e == "tool_call_started")
    deltas_before_tool = [
        data for event, data in sink.events[:tool_start_idx] if event == "model_delta"
    ]
    assert [item["text"] for item in deltas_before_tool] == ["分析", "中"]
    assert all(item["turn"] == 1 for item in deltas_before_tool)
    # 第二轮首个 delta 立即发送且 turn=2
    deltas_after_tool = [
        data for event, data in sink.events[tool_start_idx:] if event == "model_delta"
    ]
    assert [(item["text"], item["turn"]) for item in deltas_after_tool] == [("结论", 2)]
    assert "".join(item["text"] for event, data in sink.events if event == "model_delta" for item in [data]) == "分析中结论"


async def test_executor_persists_intermediate_text_and_turn_for_tool_events(monkeypatch):
    monkeypatch.setenv("CQ_STREAM_DELTA_MERGE_ENABLED", "1")
    monkeypatch.setenv("CQ_STREAM_DELTA_FLUSH_INTERVAL_MS", "5000")
    monkeypatch.setenv("CQ_STREAM_DELTA_FLUSH_CHARS", "200")

    async def script(model_observer, tool_observer):
        await model_observer({"phase": "start"})
        await model_observer({"text": "分析"})
        await tool_observer({"phase": "started", "tool": "kb.search"})
        await tool_observer({"phase": "finished", "tool": "kb.search", "duration_ms": 3})
        await model_observer({"phase": "start"})
        await model_observer({"text": "结论"})

    sink = _Sink()
    store = _MessageStore()
    executor = CangqingKernelExecutor(
        _FakeRunner(script, "结论"), message_store=store,
    )
    await executor._execute(_context(), sink, None)
    assert [(m[1], m[2]) for m in store.messages] == [
        ("user", "你好"), ("assistant", "分析"), ("assistant", "结论"),
    ]
    intermediate_meta = store.messages[1][3] or {}
    assert intermediate_meta["intermediate"] is True
    assert intermediate_meta["turn"] == 1
    assert intermediate_meta["round_id"] == "run-1"
    final_meta = store.messages[2][3] or {}
    assert final_meta["turn"] == 2
    assert "intermediate" not in final_meta
    tool_events = [
        data for event, data in sink.events if event in ("tool_call_started", "tool_result")
    ]
    assert tool_events and all(item["turn"] == 1 for item in tool_events)


async def test_executor_flushes_pending_delta_on_exception(monkeypatch):
    monkeypatch.setenv("CQ_STREAM_DELTA_MERGE_ENABLED", "1")
    monkeypatch.setenv("CQ_STREAM_DELTA_FLUSH_INTERVAL_MS", "5000")
    monkeypatch.setenv("CQ_STREAM_DELTA_FLUSH_CHARS", "200")

    async def script(model_observer, _tool_observer):
        await model_observer({"phase": "start"})
        await model_observer({"text": "半"})
        await model_observer({"text": "截断"})
        raise RuntimeError("model boom")

    sink = _Sink()
    executor = CangqingKernelExecutor(_FakeRunner(script, ""), message_store=_MessageStore())
    with pytest.raises(RuntimeError):
        await executor._execute(_context(), sink, None)
    deltas = [data["text"] for event, data in sink.events if event == "model_delta"]
    assert "".join(deltas) == "半截断"
    assert not any(event == "model_message" for event, _ in sink.events)


async def test_executor_flushes_pending_delta_on_cancel(monkeypatch):
    monkeypatch.setenv("CQ_STREAM_DELTA_MERGE_ENABLED", "1")
    monkeypatch.setenv("CQ_STREAM_DELTA_FLUSH_INTERVAL_MS", "5000")
    monkeypatch.setenv("CQ_STREAM_DELTA_FLUSH_CHARS", "200")

    async def script(model_observer, _tool_observer):
        await model_observer({"phase": "start"})
        await model_observer({"text": "部分"})
        await model_observer({"text": "内容"})
        await asyncio.sleep(10)

    cancel_event = asyncio.Event()
    sink = _Sink()
    context = _context(cancel_event)
    executor = CangqingKernelExecutor(_FakeRunner(script, ""), message_store=_MessageStore())

    async def trigger_cancel():
        await asyncio.sleep(0.02)
        cancel_event.set()

    cancel_task = asyncio.create_task(trigger_cancel())
    try:
        with pytest.raises(asyncio.CancelledError):
            await executor._execute(context, sink, None)
    finally:
        if not cancel_task.done():
            cancel_task.cancel()
        await asyncio.gather(cancel_task, return_exceptions=True)
    deltas = [data["text"] for event, data in sink.events if event == "model_delta"]
    assert "".join(deltas) == "部分内容"
    assert not any(event == "run_finished" for event, _ in sink.events)


# ---------------------------------------------------------------- 观测异步写入
def test_observation_writer_batches_and_flushes(monkeypatch):
    monkeypatch.setenv("CQ_OBSERVATION_ASYNC_ENABLED", "1")
    monkeypatch.setenv("CQ_OBSERVATION_BATCH_WINDOW_MS", "10")
    writer = ObservationWriter()
    calls: list[str] = []

    async def scenario():
        writer.submit(lambda: calls.append("a"))
        writer.submit(lambda: calls.append("b"))
        assert calls == []  # 窗口内不立即同步执行
        await writer.drain()
        assert calls == ["a", "b"]
        assert writer.flushed_items == 2

    asyncio.run(scenario())


def test_observation_writer_sync_fallback_and_failure_isolation(monkeypatch):
    monkeypatch.setenv("CQ_OBSERVATION_ASYNC_ENABLED", "0")
    writer = ObservationWriter()
    calls: list[str] = []
    writer.submit(lambda: calls.append("x"))
    assert calls == ["x"]

    def _broken():
        raise RuntimeError("db down")

    writer.submit(_broken)
    assert writer.failed_items == 1


async def test_submit_observation_global_drains(monkeypatch):
    monkeypatch.setenv("CQ_OBSERVATION_ASYNC_ENABLED", "1")
    monkeypatch.setenv("CQ_OBSERVATION_BATCH_WINDOW_MS", "5")
    reset_observations()
    calls: list[int] = []
    from cangqing_product.runtime.observability.observation_writer import submit_observation

    submit_observation(lambda: calls.append(1))
    await drain_observations()
    assert calls == [1]
    reset_observations()
