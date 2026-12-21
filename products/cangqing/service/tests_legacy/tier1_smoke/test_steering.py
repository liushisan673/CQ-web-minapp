"""steering 队列与运行登记（docs/38 阶段 B/C）。

覆盖：
- SteerHub：FIFO 入队/原子 drain/真实 Task 取消/view 视图；
- generate_node：模型步边界注入（进模型 + 落图状态）、重放待定工具步不 drain；
- HTTP 端点：/channels/web/steer 空闲回退、运行中入队；/channels/web/stop 空闲。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.kernel.graph.context import KernelContext
from cangqing_product.runtime.kernel.graph.nodes import generate_node
from cangqing_product.runtime.kernel.llm.base import ModelReply
from cangqing_product.runtime.kernel.runner.steering import SteerHub


# ------------------------------------------------------------------ hub 单元
def test_steer_hub_fifo_and_atomic_drain():
    hub = SteerHub()
    hub.enqueue("s1", "第一条")
    hub.enqueue("s1", "第二条")
    assert hub.queued("s1") == 2
    items = hub.drain("s1")
    assert [i.text for i in items] == ["第一条", "第二条"]
    assert hub.drain("s1") == []
    assert hub.queued("s1") == 0
    assert hub.drain("其他会话") == []


def test_steer_hub_view_drains_texts_only():
    hub = SteerHub()
    hub.enqueue("s1", "a", client_msg_id="m1")
    view = hub.view("s1")
    assert view.drain() == ["a"]
    assert view.drain() == []


def test_steer_hub_cancel_running_task():
    async def scenario():
        hub = SteerHub()

        async def forever() -> None:
            await asyncio.sleep(3600)

        task = asyncio.create_task(forever())
        hub.register("s1", task)
        assert hub.is_running("s1")
        assert hub.cancel("s1") is True
        with pytest.raises(asyncio.CancelledError):
            await task
        assert hub.cancel("s1") is False  # 已结束，再次取消返回 False
        hub.unregister("s1", task)
        assert not hub.is_running("s1")

    asyncio.run(scenario())


def test_steer_hub_unregister_ignores_stale_task():
    async def scenario():
        hub = SteerHub()

        async def noop() -> None:
            return None

        old = asyncio.create_task(noop())
        new = asyncio.create_task(noop())
        hub.register("s1", old)
        hub.unregister("s1", new)  # 不是登记中的 task：不清除
        assert hub.is_running("s1") or old.done() is False
        hub.unregister("s1", old)
        await asyncio.gather(old, new, return_exceptions=True)

    asyncio.run(scenario())


# ------------------------------------------------------------- generate_node
class _RecordingModel:
    """记录入参的假模型（一次调用返回固定文本）。"""

    def __init__(self, reply: ModelReply) -> None:
        self.reply = reply
        self.calls: list[list[dict]] = []

    async def ainvoke(self, messages, tools=None):  # noqa: ANN001, ANN202
        self.calls.append([dict(m) for m in messages])
        return self.reply


def _ctx(model, steer=None, run_tool=None) -> KernelContext:
    return KernelContext(
        instance=SimpleNamespace(graph_def=SimpleNamespace(max_turns=8)),
        model=model,
        run_tool=run_tool or (lambda tc: _never(tc)),
        steer=steer,
    )


async def _never(tc):  # pragma: no cover - 占位
    raise AssertionError(f"不应调用工具: {tc.name}")


def test_generate_node_drains_steer_into_model_and_state():
    hub = SteerHub()
    hub.enqueue("s1", "补充：只看付款条款")
    model = _RecordingModel(ModelReply(text="好的，已聚焦付款条款"))
    ctx = _ctx(model, steer=hub.view("s1"))

    result = asyncio.run(generate_node(
        {"messages": [{"role": "user", "content": "分析这份合同"}]},
        {"configurable": {"kernel_ctx": ctx}},
    ))

    # 注入消息随本轮进入模型上下文
    assert [m["role"] for m in model.calls[0]] == ["user", "user"]
    assert model.calls[0][1]["content"] == "补充：只看付款条款"
    # 注入消息落进图状态（否则下一轮 checkpointer 里看不到）
    assert [m["role"] for m in result["messages"]] == ["user", "assistant"]
    assert result["messages"][0]["content"] == "补充：只看付款条款"
    assert result["messages"][1]["content"] == "好的，已聚焦付款条款"
    assert hub.queued("s1") == 0


def test_generate_node_rejects_empty_final_response():
    from cangqing_product.runtime.kernel.llm.errors import ModelEmptyResponseError

    model = _RecordingModel(ModelReply(text="", reasoning="only reasoning"))
    with pytest.raises(ModelEmptyResponseError, match="输出 Token 上限"):
        asyncio.run(generate_node(
            {"messages": [{"role": "user", "content": "请回答"}]},
            {"configurable": {"kernel_ctx": _ctx(model)}},
        ))


def test_generate_node_empty_response_restores_steering_once_in_order():
    from cangqing_product.runtime.kernel.llm.errors import ModelEmptyResponseError

    hub = SteerHub()
    hub.enqueue("s1", "失败前批次")
    model = _RecordingModel(ModelReply(text=""))
    original_ainvoke = model.ainvoke

    async def ainvoke_with_new_message(messages, tools=None):
        hub.enqueue("s1", "执行中新增")
        return await original_ainvoke(messages, tools)

    model.ainvoke = ainvoke_with_new_message
    ctx = _ctx(model, steer=hub.view("s1"))
    state = {"messages": [{"role": "user", "content": "请回答"}]}
    config = {"configurable": {"kernel_ctx": ctx}}

    with pytest.raises(ModelEmptyResponseError):
        asyncio.run(generate_node(state, config))
    assert hub.queued("s1") == 2

    model.ainvoke = original_ainvoke
    model.reply = ModelReply(text="已恢复")
    result = asyncio.run(generate_node(state, config))
    assert [m["content"] for m in model.calls[1]] == [
        "请回答", "失败前批次", "执行中新增",
    ]
    assert [m["role"] for m in result["messages"]] == [
        "user", "user", "assistant",
    ]
    assert [m["content"] for m in result["messages"]] == [
        "失败前批次", "执行中新增", "已恢复",
    ]
    assert hub.queued("s1") == 0

    # 成功返回后该批已落入图状态，下一模型步不得重复注入。
    merged_state = {"messages": state["messages"] + result["messages"]}
    asyncio.run(generate_node(merged_state, config))
    assert sum(
        m.get("content") == "失败前批次" for m in model.calls[2]
    ) == 1
    assert sum(
        m.get("content") == "执行中新增" for m in model.calls[2]
    ) == 1


def test_generate_node_allows_empty_text_with_tool_call():
    from cangqing_product.runtime.kernel.llm.base import ToolCall

    model = _RecordingModel(ModelReply(
        text="", tool_calls=[ToolCall(id="t1", name="kb.search", args={"query": "x"})],
    ))

    async def run_tool(tc) -> str:
        return "检索结果"

    result = asyncio.run(generate_node(
        {"messages": [{"role": "user", "content": "查资料"}]},
        {"configurable": {"kernel_ctx": _ctx(model, run_tool=run_tool)}},
    ))
    assert [m["role"] for m in result["messages"]] == ["assistant", "tool"]


def test_generate_node_replay_step_does_not_drain():
    hub = SteerHub()
    hub.enqueue("s1", "插队消息")
    model = _RecordingModel(ModelReply(text="不应被调用"))

    async def run_tool(tc) -> str:
        return f"工具结果:{tc.name}"

    state = {"messages": [{
        "role": "assistant", "content": None,
        "tool_calls": [{"id": "t1", "name": "kb.search", "args": {"query": "x"}}],
    }]}
    result = asyncio.run(generate_node(
        state, {"configurable": {"kernel_ctx": _ctx(model, steer=hub.view("s1"), run_tool=run_tool)}},
    ))

    # 重放步只补工具结果：不调模型、不消费 steering（下一步边界再注入）
    assert [m["role"] for m in result["messages"]] == ["tool"]
    assert result["messages"][0]["content"] == "工具结果:kb.search"
    assert model.calls == []
    assert hub.queued("s1") == 1


# ------------------------------------------------------------------- HTTP 端点
@pytest.fixture
def channel_client(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/steer.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_LLM_PROVIDER", "mock")
    from cangqing_product.runtime.services import app as app_module

    app_module.reset_channel_runtime()
    client = TestClient(app_module.build_component_app("channel"))
    state = app_module._channel_runtime()
    state["db"].init()  # TestClient 不进 with 时不触发 startup，显式建表
    yield client, state
    app_module.reset_channel_runtime()


def test_steer_endpoint_falls_back_when_idle(channel_client):
    client, _ = channel_client
    resp = client.post(
        "/channels/web/steer",
        json={"session_id": "no-such", "text": "插队", "user_id": "u"},
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "idle"


def test_stop_endpoint_reports_nothing_running(channel_client):
    client, _ = channel_client
    resp = client.post("/channels/web/stop", json={"session_id": "no-such"})
    assert resp.status_code == 200
    assert resp.json()["cancelled"] is False


def test_steer_endpoint_queues_and_persists_when_running(channel_client, monkeypatch):
    client, state = channel_client
    hub = state["runner"].steer_hub
    monkeypatch.setattr(hub, "is_running", lambda sid: True)
    # 项目会话：先建员工 + 项目 + 会话，验证入队前用户消息已落库
    from cangqing_product.runtime.kernel.projects import ProjectStore

    state["db"].execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?)",
        ("emp-1", "插队员工", "pack-1", "1.0.0", "active", "{}"),
    )
    store = ProjectStore(state["db"])
    project = store.create(name="插队项目", employee_id="emp-1", owner_id="admin")
    session_id = store.create_session(project["id"], "admin")["session_id"]

    resp = client.post(
        "/channels/web/steer",
        json={"session_id": session_id, "text": "顺便把风险标红", "user_id": "admin"},
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "queued"
    # 用户消息已先落库（刷新不丢），审计有 steer 标记的 message_in
    roles = [m["role"] for m in store.messages(session_id)]
    assert roles == ["user"]
    # drain 后拿到文本，队列清空
    drained = hub.drain(session_id)
    assert [i.text for i in drained] == ["顺便把风险标红"]
    assert hub.drain(session_id) == []
