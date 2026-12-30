"""上下文投影瘦身 + 单轮模型调用硬上限回归。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from cangqing_product.runtime.kernel.graph.limits import resolve_max_turns
from cangqing_product.runtime.kernel.graph.nodes import generate_node
from cangqing_product.runtime.kernel.llm.base import ModelReply, ToolCall, ToolSpec
from cangqing_product.runtime.kernel.llm.history_compact import (
    compact_messages_for_model,
)


# --------------------------------------------------------- 解析硬上限
def test_resolve_max_turns_env_is_ceiling(monkeypatch):
    monkeypatch.delenv("CQ_MAX_TURNS", raising=False)
    assert resolve_max_turns(200, 30) == 30
    assert resolve_max_turns(200, None) == 30
    assert resolve_max_turns(4, None) == 4
    assert resolve_max_turns(None, 10) == 10

    monkeypatch.setenv("CQ_MAX_TURNS", "25")
    assert resolve_max_turns(200, 30) == 25
    assert resolve_max_turns(4, 30) == 4

    monkeypatch.setenv("CQ_MAX_TURNS", "bad")
    assert resolve_max_turns(200, None) == 30


def test_chat_run_request_default_max_turns_follows_env(monkeypatch):
    from cangqing_product.runs import ChatRunRequest

    monkeypatch.setenv("CQ_MAX_TURNS", "25")
    req = ChatRunRequest(
        employee_id="e1", message="hi", actor_id="u1", project_id="p1",
    )
    assert req.to_core()["agent"]["model_policy"]["max_turns"] == 25

    monkeypatch.delenv("CQ_MAX_TURNS", raising=False)
    req2 = ChatRunRequest(
        employee_id="e1", message="hi", actor_id="u1", project_id="p1",
    )
    assert req2.to_core()["agent"]["model_policy"]["max_turns"] == 30


# --------------------------------------------------------- 上下文投影压缩
def test_compact_trims_long_tool_call_args_and_preserves_structure():
    long_content = "A" * 5000
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "写一道电路题"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "c1",
                "name": "project.write_file",
                "args": {"path": "交付/circuit.py", "content": long_content},
            }],
        },
        {"role": "tool", "tool_call_id": "c1", "name": "project.write_file", "content": "{\"ok\": true}"},
    ]
    compacted = compact_messages_for_model(
        messages,
        max_tool_args_chars=800,
        args_head_chars=200,
        keep_recent_tool_results=8,
    )
    assert [m["role"] for m in compacted] == [m["role"] for m in messages]
    args = compacted[2]["tool_calls"][0]["args"]
    assert args["path"] == "交付/circuit.py"
    assert "历史内容已压缩" in args["content"]
    assert len(args["content"]) < 5000
    assert compacted[2]["tool_calls"][0]["id"] == "c1"
    # 原始消息不被修改
    assert messages[2]["tool_calls"][0]["args"]["content"] == long_content


def test_compact_string_json_arguments_remain_valid_json():
    raw_args = json.dumps({
        "path": "交付/exam-content.json",
        "content": "{\"questions\": []}" + "B" * 3000,
    }, ensure_ascii=False)
    messages = [
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c2", "name": "project.write_file", "function": {"name": "project.write_file", "arguments": raw_args}},
        ]},
    ]
    compacted = compact_messages_for_model(
        messages, max_tool_args_chars=600, args_head_chars=120,
        keep_recent_tool_results=4,
    )
    out_args = compacted[0]["tool_calls"][0]["function"]["arguments"]
    parsed = json.loads(out_args)
    assert parsed["path"] == "交付/exam-content.json"
    assert "历史内容已压缩" in parsed["content"]
    assert len(out_args) < len(raw_args)


def test_compact_truncates_only_old_tool_results():
    big_old = "旧结果" * 1000
    big_recent = "新结果" * 1000
    messages = [
        {"role": "user", "content": "x"},
        {"role": "tool", "tool_call_id": "old", "name": "kb.read", "content": big_old},
        {"role": "assistant", "content": "中间"},
        {"role": "tool", "tool_call_id": "new", "name": "kb.read", "content": big_recent},
    ]
    compacted = compact_messages_for_model(
        messages,
        keep_recent_tool_results=2,
        tool_result_max_chars=500,
        tool_result_head_chars=100,
    )
    assert "历史内容已压缩" in compacted[1]["content"]
    assert compacted[1]["content"].startswith(big_old[:100])
    assert compacted[3]["content"] == big_recent
    assert messages[1]["content"] == big_old


def test_compact_disabled_returns_messages_unchanged(monkeypatch):
    monkeypatch.setenv("CQ_CONTEXT_TRIM_ENABLED", "0")
    messages = [
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "name": "project.write_file", "args": {"content": "C" * 5000}},
        ]},
    ]
    compacted = compact_messages_for_model(messages)
    assert compacted[0]["tool_calls"][0]["args"]["content"] == "C" * 5000


# --------------------------------------------------------- 硬上限与收尾
class _CountingModel:
    def __init__(self, replies: list[ModelReply]):
        self.replies = list(replies)
        self.calls: list[tuple[list[dict], object]] = []

    async def ainvoke(self, messages, tools=None):
        self.calls.append(([m for m in messages], tools))
        if len(self.replies) > 1:
            return self.replies.pop(0)
        return self.replies[0]


def _ctx(instance_max_turns: int, model, run_tool, tool_specs=None, baseline: int = 0):
    from cangqing_product.runtime.kernel.graph.context import KernelContext

    return KernelContext(
        instance=SimpleNamespace(graph_def=SimpleNamespace(max_turns=instance_max_turns)),
        model=model,
        tool_specs=list(tool_specs or []),
        run_tool=run_tool,
        turn_baseline=baseline,
    )


def test_generate_last_allowed_call_disables_tools_and_requests_summary(monkeypatch):
    monkeypatch.delenv("CQ_MAX_TURNS", raising=False)
    spec = ToolSpec(name="kb.search", description="", parameters={})
    tool_calls_made: list[str] = []

    async def run_tool(tc: ToolCall):
        tool_calls_made.append(tc.name)
        return "ok"

    model = _CountingModel([
        ModelReply(text="", tool_calls=[ToolCall(id="1", name="kb.search", args={"query": "x"})]),
        ModelReply(text="最终总结：已完成", tool_calls=[]),
    ])
    ctx = _ctx(2, model, run_tool, tool_specs=[spec])
    state = {"messages": [{"role": "user", "content": "hi"}]}

    first = asyncio.run(generate_node(state, {"configurable": {"kernel_ctx": ctx}}))
    assert [m["role"] for m in first["messages"]] == ["assistant", "tool"]
    assert tool_calls_made == ["kb.search"]
    assert len(model.calls) == 1 and model.calls[0][1] == [spec]

    state2 = {"messages": [*state["messages"], *first["messages"]]}
    second = asyncio.run(generate_node(state2, {"configurable": {"kernel_ctx": ctx}}))
    assert second["messages"][-1]["role"] == "assistant"
    assert second["messages"][-1]["content"] == "最终总结：已完成"
    # 第 2 次（最后一次允许调用）模型不再获得工具，并收到收尾指令
    assert len(model.calls) == 2
    assert model.calls[1][1] == []
    sent = model.calls[1][0]
    assert sent[0]["role"] == "system"
    assert "最后一次模型调用" in sent[0]["content"]
    assert len(tool_calls_made) == 1


def test_generate_final_turn_strips_raw_tool_markup(monkeypatch):
    monkeypatch.delenv("CQ_MAX_TURNS", raising=False)

    async def run_tool(tc: ToolCall):  # pragma: no cover - 不应调用工具
        raise AssertionError("不应执行工具")

    model = _CountingModel([ModelReply(
        text='画图完成。\n<｜DSML｜ calls>\n<｜DSML｜ invoke name="project_write_file">机密内容',
        tool_calls=[],
    )])
    ctx = _ctx(1, model, run_tool)
    state = {"messages": [{"role": "user", "content": "hi"}]}
    out = asyncio.run(generate_node(state, {"configurable": {"kernel_ctx": ctx}}))
    content = out["messages"][-1]["content"]
    assert content.startswith("画图完成。")
    assert "DSML" not in content and "project_write_file" not in content
    assert "上限 1 次" in content


def test_generate_cap_fallback_when_already_at_limit(monkeypatch):
    monkeypatch.delenv("CQ_MAX_TURNS", raising=False)
    async def run_tool(tc: ToolCall):  # pragma: no cover - 不应调用工具
        raise AssertionError("不应执行工具")

    model = _CountingModel([ModelReply(text="不应调用模型")])
    ctx = _ctx(1, model, run_tool)
    state = {"messages": [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "继续"},
        {"role": "tool", "tool_call_id": "x", "name": "kb.search", "content": "ok"},
    ]}
    out = asyncio.run(generate_node(state, {"configurable": {"kernel_ctx": ctx}}))
    assert model.calls == []
    assert "上限 1 次" in out["messages"][0]["content"]


def test_generate_uses_trimmed_projection_without_mutating_state(monkeypatch):
    monkeypatch.delenv("CQ_MAX_TURNS", raising=False)
    async def run_tool(tc: ToolCall):  # pragma: no cover
        raise AssertionError("不应执行工具")

    assembled: list[dict] = []

    class _RecordingModel:
        async def ainvoke(self, messages, tools=None):
            assembled.extend([m for m in messages])
            return ModelReply(text="完成")

    long_content = "D" * 5000
    history = [
        {"role": "user", "content": "做题"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "w1", "name": "project.write_file",
                "args": {"path": "交付/a.py", "content": long_content},
            }],
        },
        {"role": "tool", "tool_call_id": "w1", "name": "project.write_file", "content": "ok"},
    ]
    ctx = _ctx(8, _RecordingModel(), run_tool, baseline=1)
    asyncio.run(generate_node({"messages": history}, {"configurable": {"kernel_ctx": ctx}}))
    sent_call = next(m for m in assembled if m.get("tool_calls"))["tool_calls"][0]
    assert sent_call["args"]["path"] == "交付/a.py"
    assert "历史内容已压缩" in sent_call["args"]["content"]
    # 原状态消息保持完整（不破坏 checkpointer / 后续待执行工具参数）
    assert history[1]["tool_calls"][0]["args"]["content"] == long_content


def test_generate_turn_baseline_counts_only_current_run(monkeypatch):
    monkeypatch.delenv("CQ_MAX_TURNS", raising=False)
    async def run_tool(tc: ToolCall):  # pragma: no cover
        raise AssertionError("不应执行工具")

    model = _CountingModel([ModelReply(text="ok")])
    # 历史已有 5 条 assistant + 本轮已用 1 次，上限 2：仍允许本次调用（非最终）
    history = [{"role": "assistant", "content": f"a{i}"} for i in range(5)]
    history.append({"role": "user", "content": "本轮问题"})
    history.append({"role": "assistant", "content": "本轮第1次"})
    ctx = _ctx(2, model, run_tool, baseline=5)
    out = asyncio.run(generate_node({"messages": history}, {"configurable": {"kernel_ctx": ctx}}))
    assert len(model.calls) == 1
    assert out["messages"][-1]["content"] == "ok"
    assert "最后一次模型调用" in model.calls[0][0][0]["content"]
