"""按需多智能体协作：计划器校验、门控与端到端委派（docs/42 §13）。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from cangqing_product.runtime.kernel.llm.base import ModelReply, ToolCall
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.runner import KernelRunner
from cangqing_product.runtime.kernel.runner.sessions import get_or_create_session
from cangqing_product.runtime.kernel.team.planner import (
    Planner,
    render_plan_prompt,
    should_plan,
    validate_plan,
)
from cangqing_product.runtime.kernel.team.router import TeamRouter
from cangqing_product.runtime.storage.db import Database

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "contract-reviewer"


CARDS = [
    {
        "employee_id": "editor-assistant", "name": "组稿助手",
        "responsibilities": "组稿、排版与试题生成",
        "skills": ["组稿"], "tools": ["project.write_file", "docx.generate"],
        "is_primary": True,
    },
    {
        "employee_id": "exam-analyst", "name": "真题分析师",
        "responsibilities": "真题题型、考点与难度分析",
        "skills": ["真题分析"], "tools": ["kb.search"],
        "is_primary": False,
    },
    {
        "employee_id": "contract-reviewer", "name": "合同审查员",
        "responsibilities": "合同条款与风险审查",
        "skills": ["合同审查"], "tools": ["kb.search"],
        "is_primary": False,
    },
]


class FakeModel:
    provider = "mock"

    def __init__(self, text: str) -> None:
        self.text = text

    async def ainvoke(self, messages, tools=None):
        return ModelReply(text=self.text, model="fake-planner")


def _plan(**overrides):
    data = {
        "needs_collaboration": True,
        "confidence": 0.9,
        "stages": [
            {"goal": "分析真题题型与考点", "employee_id": "exam-analyst", "depends_on": []},
            {"goal": "按分析结论组卷", "employee_id": "editor-assistant", "depends_on": [0]},
        ],
        "reason": "两阶段分属不同职责且第二阶段依赖第一阶段",
    }
    data.update(overrides)
    return data


# ------------------------------------------------------------------ 触发门控
def test_should_plan_gates():
    assert should_plan("分析真题后组卷", CARDS[:1]) is False
    assert should_plan("分析真题后组卷", CARDS[:1], explicit=True) is True
    assert should_plan("列一下项目文件", CARDS) is False
    assert should_plan("分析这份真题的题型和考点然后出一份模拟卷", CARDS) is True


# ------------------------------------------------------------------ 计划校验
def test_validate_plan_accepts_multi_stage():
    ok, reason = validate_plan(_plan(), CARDS, primary_id="editor-assistant")
    assert ok, reason


@pytest.mark.parametrize(
    "plan, reason_part",
    [
        (_plan(stages=[
            {"goal": "分析", "employee_id": "ghost", "depends_on": []},
            {"goal": "组卷", "employee_id": "editor-assistant", "depends_on": [0]},
        ]), "不在名单"),
        (_plan(stages=[
            {"goal": "A", "employee_id": "exam-analyst", "depends_on": [1]},
            {"goal": "B", "employee_id": "editor-assistant", "depends_on": [0]},
        ]), "环"),
        (_plan(stages=[
            {"goal": "A", "employee_id": "exam-analyst", "depends_on": [0]},
            {"goal": "B", "employee_id": "editor-assistant", "depends_on": []},
        ]), "自己"),
        (_plan(stages=[
            {"goal": "A", "employee_id": "exam-analyst", "depends_on": [2]},
            {"goal": "B", "employee_id": "editor-assistant", "depends_on": []},
        ]), "越界"),
        (_plan(stages=[
            {"goal": "A", "employee_id": "exam-analyst", "depends_on": []},
            {"goal": "B", "employee_id": "exam-analyst", "depends_on": [0]},
        ]), "至少需要 2 名"),
        (_plan(stages=[
            {"goal": "A", "employee_id": "exam-analyst", "depends_on": [],
             "required_tools": ["docx.generate"]},
            {"goal": "B", "employee_id": "editor-assistant", "depends_on": [0]},
        ]), "工具"),
        (_plan(stages=[
            {"goal": "A", "employee_id": "exam-analyst", "depends_on": []},
        ]), "阶段数"),
        (_plan(stages=[
            {"goal": "A", "employee_id": "editor-assistant", "depends_on": []},
            {"goal": "B", "employee_id": "editor-assistant", "depends_on": [0]},
        ]), "至少需要 2 名"),
    ],
)
def test_validate_plan_rejects_invalid(plan, reason_part):
    ok, reason = validate_plan(plan, CARDS, primary_id="editor-assistant")
    assert not ok
    assert reason_part in reason


def test_validate_rejects_plan_without_non_primary():
    cards = [CARDS[0]]
    plan = _plan(stages=[
        {"goal": "A", "employee_id": "editor-assistant", "depends_on": []},
        {"goal": "B", "employee_id": "editor-assistant", "depends_on": [0]},
    ])
    ok, _ = validate_plan(plan, cards, primary_id="editor-assistant")
    assert not ok


# ------------------------------------------------------------------ 模型调用
def test_planner_returns_plan():
    model = FakeModel(json.dumps(_plan(), ensure_ascii=False))
    plan = asyncio.run(
        Planner(model).plan("分析真题然后组卷", CARDS, primary_id="editor-assistant")
    )
    assert plan is not None
    assert [s["employee_id"] for s in plan["stages"]] == ["exam-analyst", "editor-assistant"]
    assert plan["stages"][1]["depends_on"] == [0]


def test_planner_falls_back_on_low_confidence():
    model = FakeModel(json.dumps(_plan(confidence=0.3), ensure_ascii=False))
    assert asyncio.run(
        Planner(model).plan("分析真题然后组卷", CARDS, primary_id="editor-assistant")
    ) is None


def test_planner_falls_back_on_bad_json():
    model = FakeModel("这不是 JSON")
    assert asyncio.run(
        Planner(model).plan("分析真题然后组卷", CARDS, primary_id="editor-assistant")
    ) is None


def test_planner_falls_back_when_no_collaboration():
    model = FakeModel(json.dumps(_plan(needs_collaboration=False), ensure_ascii=False))
    assert asyncio.run(
        Planner(model).plan("分析真题然后组卷", CARDS, primary_id="editor-assistant")
    ) is None


def test_render_plan_prompt_marks_delegation_and_self():
    text = render_plan_prompt(_plan(), primary_id="editor-assistant")
    assert "本轮任务计划" in text
    assert "spawn_subagent(exam-analyst)" in text
    assert "由你自己完成" in text


# ------------------------------------------------------------------ 端到端
class PlanAwareModel:
    """计划器返回计划；主会话首次调用发起 spawn；子会话直接回文本。"""

    provider = "mock"

    def __init__(self, plan_text: str) -> None:
        self.plan_text = plan_text
        self.spawned = False
        self.contents: list[str] = []

    async def ainvoke(self, messages, tools=None):
        text = "\n".join(str(m.get("content") or "") for m in messages)
        self.contents.append(text)
        if "多智能体任务计划器" in text:
            return ModelReply(text=self.plan_text, model="fake-planner")
        names = {t.name for t in (tools or [])}
        if "spawn_subagent" in names and not self.spawned:
            self.spawned = True
            return ModelReply(tool_calls=[ToolCall(
                id="s1", name="spawn_subagent",
                args={
                    "specialist_id": "specialist-x",
                    "task": "分析这份真题的题型、考点与难度",
                    "stage_index": 1,
                },
            )])
        return ModelReply(text="(mock) 已完成计划并汇总。", model="fake-planner")


@pytest.fixture
def project_db(tmp_path):
    db = Database(f"sqlite:///{tmp_path}/planner.db")
    db.init()
    from cangqing_product.runtime.kernel.graph import import_pack, parse_pack_file
    from cangqing_product.runtime.kernel.license import LicenseFacade

    data = parse_pack_file(FIXTURE / "pack.yaml")
    import_pack(data, db, content_root=FIXTURE,
                license_facade=LicenseFacade.load_dev())

    # 第二名员工：复用同一场景包结构，换 id/名称直接入库（跳过 license 限制）。
    second = parse_pack_file(FIXTURE / "pack.yaml")
    second["pack"]["id"] = "specialist-pack"
    second["pack"]["version"] = "1.0.0"
    second["persona"]["name"] = "专项专员"
    import_pack(second, db, content_root=FIXTURE, employee_id="specialist-x")

    project = ProjectStore(db).create(
        name="协作项目", employee_id="contract-reviewer", owner_id="admin"
    )
    TeamRouter(db).set_team(project["id"], ["specialist-x"])
    return db, project["id"]


def test_project_turn_creates_plan_and_delegates(project_db):
    db, project_id = project_db
    plan = _plan(stages=[
        {"goal": "分析这份真题的题型与考点", "employee_id": "specialist-x", "depends_on": []},
        {"goal": "按分析结论组织稿件", "employee_id": "contract-reviewer", "depends_on": [0]},
    ])
    model = PlanAwareModel(json.dumps(plan, ensure_ascii=False))
    runner = KernelRunner(db, model=model)
    session_id = get_or_create_session(
        db, "contract-reviewer", "web", "chat-plan", "u1", project_id=project_id
    )

    async def scenario():
        result = await runner.run(
            "contract-reviewer",
            "分析这份真题的题型和考点，然后按结论组织一份稿件",
            chat_id="chat-plan", user_id="u1", session_id=session_id,
        )
        await runner.aclose()
        return result

    result = asyncio.run(scenario())
    assert result.status == "completed"
    event_types = [e["event_type"] for e in result.events]
    assert "plan_created" in event_types
    assert event_types.count("delegation") >= 1
    assert "plan_deviation" not in event_types

    # 计划被注入主智能体系统提示
    system_text = "\n".join(
        content for content in model.contents if "本轮任务计划" in content
    )
    assert "spawn_subagent(specialist-x)" in system_text
    assert "由你自己完成" in system_text

    delegation = [
        e for e in result.events
        if e["event_type"] == "delegation" and e["payload"].get("status") == "started"
    ]
    assert delegation[0]["payload"]["specialist_id"] == "specialist-x"
    assert delegation[0]["payload"].get("stage_index") == 1
