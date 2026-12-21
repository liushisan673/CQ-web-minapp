"""多智能体并行编排（docs/40）：通用 DAG、动态子任务、只读工具并发。"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from cangqing_product.runtime.kernel.graph.nodes import generate_node
from cangqing_product.runtime.kernel.llm.base import ToolCall
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.team import TeamError, TeamOrchestrator
from cangqing_product.runtime.storage.db import Database


class FakeResult:
    def __init__(self, text: str) -> None:
        self.final_text = text


class RecordingRunner:
    """记录每个专员任务的开始/结束时间；可在指定员工里调用 spawn 工具。"""

    def __init__(self) -> None:
        self.intervals: list[tuple[str, float, float]] = []
        self.texts: list[str] = []
        self.on_run = None  # callable(employee_id, extra_tools)

    async def run(self, employee_id, text, **kwargs):
        self.texts.append(text)
        start = time.monotonic()
        if self.on_run is not None:
            await self.on_run(employee_id, kwargs.get("extra_tools"))
        await asyncio.sleep(0.02)
        self.intervals.append((employee_id, start, time.monotonic()))
        return FakeResult(f"{employee_id}: {text[:20]}")


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/team.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    database = Database()
    database.init()
    for index in range(1, 9):
        database.execute(
            "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
            "VALUES (?,?,?,?,?,?)",
            (f"emp-{index}", f"员工{index}", "pack-1", "1.0.0", "active", "{}"),
        )
    return database


def _project(db: Database) -> dict:
    return ProjectStore(db).create(name="编排项目", employee_id="emp-1", owner_id="admin")


def _run(db, runner, *, specs, specialists, max_parallel=2):
    team = TeamOrchestrator(db, runner=runner, enable_planner=False)
    project = _project(db)
    return asyncio.run(team.run(
        project_id=project["id"], user_text="审查合同并复核付款",
        supervisor_id="emp-1", specialist_ids=specialists,
        user_id="admin", task_specs=specs, max_parallel=max_parallel,
    ))


def test_general_dag_runs_independent_then_dependent(db):
    runner = RecordingRunner()
    run = _run(
        db, runner,
        specs=[
            {"title": "A", "employee_id": "emp-2", "depends_on": []},
            {"title": "B", "employee_id": "emp-3", "depends_on": []},
            {"title": "C", "employee_id": "emp-4", "depends_on": [0]},
        ],
        specialists=["emp-2", "emp-3", "emp-4"],
    )
    assert run["status"] == "completed"
    assert len(run["tasks"]) == 4  # 3 专员任务 + 汇总
    order = [item[0] for item in sorted(runner.intervals, key=lambda x: x[1])]
    assert set(order[:2]) == {"emp-2", "emp-3"}
    assert order[2] == "emp-4"

    starts = {emp: start for emp, start, _ in runner.intervals}
    ends = {emp: end for emp, _, end in runner.intervals}
    # A/B 并发；C 在 A 完成后才开始
    assert starts["emp-2"] < ends["emp-3"] and starts["emp-3"] < ends["emp-2"]
    assert starts["emp-4"] >= ends["emp-2"]


def test_max_parallel_one_is_serial(db):
    runner = RecordingRunner()
    run = _run(
        db, runner,
        specs=[
            {"title": "A", "employee_id": "emp-2", "depends_on": []},
            {"title": "B", "employee_id": "emp-3", "depends_on": []},
            {"title": "C", "employee_id": "emp-4", "depends_on": []},
        ],
        specialists=["emp-2", "emp-3", "emp-4"], max_parallel=1,
    )
    assert run["status"] == "completed"
    order = [item[0] for item in sorted(runner.intervals, key=lambda x: x[1])]
    assert order == ["emp-2", "emp-3", "emp-4"]


def test_cycle_rejected(db):
    with pytest.raises(TeamError):
        _run(
            db, RecordingRunner(),
            specs=[
                {"title": "A", "employee_id": "emp-2", "depends_on": [1]},
                {"title": "B", "employee_id": "emp-3", "depends_on": [0]},
            ],
            specialists=["emp-2", "emp-3"],
        )


@pytest.mark.parametrize("depends_on", [["not-an-index"], [0], [2]])
def test_invalid_dag_dependency_is_rejected(db, depends_on):
    with pytest.raises(TeamError, match="依赖|自身"):
        _run(
            db, RecordingRunner(),
            specs=[
                {"title": "A", "employee_id": "emp-2", "depends_on": depends_on},
                {"title": "B", "employee_id": "emp-3", "depends_on": []},
            ],
            specialists=["emp-2", "emp-3"],
        )


def test_specialist_count_limits(db):
    with pytest.raises(TeamError):
        _run(db, RecordingRunner(), specs=[
            {"title": "A", "employee_id": "emp-2", "depends_on": []},
        ], specialists=["emp-2"])
    with pytest.raises(TeamError):
        _run(db, RecordingRunner(), specs=[
            {"title": f"T{i}", "employee_id": f"emp-{i + 2}", "depends_on": []}
            for i in range(7)
        ], specialists=[f"emp-{i + 2}" for i in range(7)])


def test_spawn_task_runs_in_next_wave(db):
    runner = RecordingRunner()
    full_prompt = "只查付款条款；" + "完整指令" * 80 + "；末尾标记"

    async def on_run(employee_id, extra_tools):
        if employee_id != "emp-2":
            return
        specs, fns = extra_tools
        assert specs[0].name == "team.spawn_task"
        result = await fns["team.spawn_task"](ToolCall(
            id="1", name="team.spawn_task",
            args={
                "title": "补充查证", "role": "付款复核专员",
                "employee_id": "emp-3", "prompt": full_prompt,
            },
        ))
        assert result["ok"] is True

    runner.on_run = on_run
    run = _run(
        db, runner,
        specs=[
            {"title": "主分析", "employee_id": "emp-2", "depends_on": []},
            {"title": "复核", "employee_id": "emp-3", "depends_on": []},
        ],
        specialists=["emp-2", "emp-3"],
    )
    assert run["status"] == "completed"
    dynamic = [t for t in run["tasks"] if t["created_by"] == "agent"]
    assert len(dynamic) == 1
    assert dynamic[0]["title"] == "补充查证"
    assert dynamic[0]["depth"] == 1
    assert dynamic[0]["parent_task_id"]
    assert dynamic[0]["status"] == "completed"
    assert dynamic[0]["role"] == "付款复核专员"
    assert dynamic[0]["prompt"] == full_prompt
    assert any(full_prompt in text for text in runner.texts)
    assert "补充查证" in run["result"]  # 汇总包含动态子任务


def test_spawn_limits(db):
    team = TeamOrchestrator(db, runner=RecordingRunner(), enable_planner=False)
    project = _project(db)
    run = team.create_run(
        project_id=project["id"], user_text="x", supervisor_id="emp-1",
        specialist_ids=["emp-2", "emp-3"], user_id="admin",
    )
    parent = next(t for t in run["tasks"] if t["employee_id"] == "emp-2" and t["created_by"] == "planner")
    for _ in range(12):
        assert team._spawn_task(run["id"], parent, {"title": "补充", "employee_id": "emp-3"})["ok"] is True
    overflow = team._spawn_task(run["id"], parent, {"title": "再补", "employee_id": "emp-3"})
    assert overflow["ok"] is False and "上限" in overflow["error"]
    # 深度上限：父任务 depth=2 时再派生失败
    deep = {**parent, "depth": 2}
    failed = team._spawn_task(run["id"], deep, {"title": "太深", "employee_id": "emp-3"})
    assert failed["ok"] is False and "深度" in failed["error"]


def test_cancel_marks_pending_tasks(db):
    team = TeamOrchestrator(db, runner=RecordingRunner(), enable_planner=False)
    project = _project(db)
    run = team.create_run(
        project_id=project["id"], user_text="x", supervisor_id="emp-1",
        specialist_ids=["emp-2", "emp-3"], user_id="admin",
    )
    cancelled = team.cancel(project["id"], run["id"])
    assert cancelled["status"] == "cancelled"
    assert all(t["status"] == "cancelled" for t in cancelled["tasks"])


def test_cancel_interrupts_running_wave_across_orchestrator_instances(db):
    started = asyncio.Event()
    cancelled = asyncio.Event()

    class BlockingRunner(RecordingRunner):
        async def run(self, employee_id, text, **kwargs):
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return FakeResult("不应完成")

    async def scenario():
        project = _project(db)
        starter = TeamOrchestrator(db, runner=BlockingRunner(), enable_planner=False)
        run = await starter.start_run(
            project_id=project["id"], user_text="运行中取消",
            supervisor_id="emp-1", specialist_ids=["emp-2", "emp-3"],
            user_id="admin",
            task_specs=[
                {"title": "A", "employee_id": "emp-2", "depends_on": []},
                {"title": "B", "employee_id": "emp-3", "depends_on": []},
            ],
        )
        await asyncio.wait_for(started.wait(), timeout=2)
        # 模拟控制台 API 的新 Orchestrator 实例；共享活动任务仍必须可取消。
        control = TeamOrchestrator(db, runner=RecordingRunner(), enable_planner=False)
        control.cancel(project["id"], run["id"])
        await asyncio.wait_for(cancelled.wait(), timeout=2)
        for _ in range(20):
            current = control.get_run(project["id"], run["id"])
            if current["status"] == "cancelled":
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        final = control.get_run(project["id"], run["id"])
        assert final["status"] == "cancelled"
        assert not any(t["status"] == "completed" for t in final["tasks"])

    asyncio.run(scenario())


def test_session_bound_run_echoes_prompt_and_result(db):
    """团队任务绑定会话后，需求与最终结果要回写为会话消息（刷新可回显）。"""
    project = _project(db)
    session = ProjectStore(db).create_session(project["id"], "admin")
    team = TeamOrchestrator(db, runner=RecordingRunner(), enable_planner=False)
    run = asyncio.run(team.run(
        project_id=project["id"], user_text="生成模拟卷",
        supervisor_id="emp-1", specialist_ids=["emp-2", "emp-3"],
        user_id="admin", session_id=session["session_id"],
        task_specs=[
            {"title": "A", "employee_id": "emp-2", "depends_on": []},
            {"title": "B", "employee_id": "emp-3", "depends_on": []},
        ],
    ))
    assert run["session_id"] == session["session_id"]
    messages = ProjectStore(db).messages(session["session_id"])
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[0]["content"] == "生成模拟卷"
    assert "团队任务已完成" in messages[1]["content"]
    # 按会话筛选只返回该会话的任务
    listed = team.list_runs(project["id"], session_id=session["session_id"])
    assert [item["id"] for item in listed] == [run["id"]]



# ------------------------------------------------------------------ P3
class FakeReply:
    def __init__(self, calls: list[ToolCall]) -> None:
        self.tool_calls = calls
        self.text = ""

    def has_tool_calls(self) -> bool:
        return bool(self.tool_calls)


class FakeModel:
    def __init__(self, calls: list[ToolCall]) -> None:
        self.calls = calls

    async def ainvoke(self, messages, tools=None):
        return FakeReply(self.calls)


def _ctx(calls: list[ToolCall], run_tool):
    return SimpleNamespace(
        instance=SimpleNamespace(graph_def=SimpleNamespace(max_turns=4)),
        model=FakeModel(calls),
        tool_specs=[],
        run_tool=run_tool,
        steer=None,
    )


def _generate(ctx):
    return asyncio.run(generate_node(
        {"messages": [{"role": "user", "content": "hi"}]},
        {"configurable": {"kernel_ctx": ctx}},
    ))


def test_read_only_tools_run_concurrently():
    intervals: list[tuple[str, float, float]] = []

    async def run_tool(tc: ToolCall):
        start = time.monotonic()
        await asyncio.sleep(0.03)
        intervals.append((tc.name, start, time.monotonic()))
        return "ok"

    ctx = _ctx([
        ToolCall(id="1", name="kb.search", args={"query": "a"}),
        ToolCall(id="2", name="crm.customer_search", args={"name": "b"}),
    ], run_tool)
    out = _generate(ctx)
    assert len(out["messages"]) == 3  # assistant + 2 tool
    first, second = intervals
    assert second[1] < first[2] and first[1] < second[2]  # 真正重叠


class EmptyErrorRunner:
    """模拟 ConnectTimeout 一类 str(e) 为空的异常。"""

    async def run(self, employee_id, text, **kwargs):
        raise RuntimeError("")


def test_task_failure_keeps_exception_type(db):
    """失败原因不能被空异常消息吞成“未返回结果”。"""
    run = _run(
        db, EmptyErrorRunner(),
        specs=[
            {"title": "A", "employee_id": "emp-2", "depends_on": []},
            {"title": "B", "employee_id": "emp-3", "depends_on": []},
        ],
        specialists=["emp-2", "emp-3"],
    )
    assert run["status"] == "failed"
    failed = [t for t in run["tasks"] if t["status"] == "failed"]
    assert len(failed) == 3
    worker_failures = [t for t in failed if t["employee_id"] != "emp-1"]
    assert {t["result"] for t in worker_failures} == {"RuntimeError"}
    assert "全部执行子任务失败" in next(
        t["result"] for t in failed if t["employee_id"] == "emp-1"
    )
    assert "RuntimeError" in run["result"]


class OneTaskFailsRunner:
    async def run(self, employee_id, text, **kwargs):
        if employee_id == "emp-3":
            raise RuntimeError("下游不可用")
        return FakeResult(f"{employee_id} 已完成")


def test_one_failed_worker_marks_run_partial(db):
    run = _run(
        db, OneTaskFailsRunner(),
        specs=[
            {"title": "成功任务", "employee_id": "emp-2", "depends_on": []},
            {"title": "失败任务", "employee_id": "emp-3", "depends_on": []},
        ],
        specialists=["emp-2", "emp-3"],
    )
    assert run["status"] == "partial"
    workers = [task for task in run["tasks"] if task["employee_id"] != "emp-1"]
    assert {task["employee_id"]: task["status"] for task in workers} == {
        "emp-2": "completed", "emp-3": "failed",
    }
    assert "RuntimeError: 下游不可用" in next(
        task["result"] for task in workers if task["employee_id"] == "emp-3"
    )
    assert "失败" in run["result"]


def test_write_tools_stay_sequential():
    intervals: list[tuple[str, float, float]] = []

    async def run_tool(tc: ToolCall):
        start = time.monotonic()
        await asyncio.sleep(0.02)
        intervals.append((tc.name, start, time.monotonic()))
        return "ok"

    ctx = _ctx([
        ToolCall(id="1", name="office.write_docx", args={}),
        ToolCall(id="2", name="office.write_xlsx", args={}),
    ], run_tool)
    _generate(ctx)
    first, second = intervals
    assert second[1] >= first[2]
