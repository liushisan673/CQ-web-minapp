"""会话执行者调度：@ 指定 > 规则匹配 > 模型调度 > 默认智能体。"""

from __future__ import annotations

import asyncio

import pytest

from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.skills import SkillStore
from cangqing_product.runtime.kernel.team.router import TeamRouter
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/dispatch.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    database = Database()
    database.init()
    for emp_id, name in [
        ("exam-analyst", "真题分析师"),
        ("editor-assistant", "组稿助手"),
        ("contract-reviewer", "合同审查员"),
    ]:
        database.execute(
            "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
            "VALUES (?,?,?,?,?,?)",
            (emp_id, name, "pack-1", "1.0.0", "active", "{}"),
        )
    skills = SkillStore(database)
    skills.create(
        "exam-analyst", name="exam_analysis",
        description="教辅真题、试卷的逐题分析与考点整理", instruction="分析真题",
    )
    skills.create(
        "editor-assistant", name="rlc_circuit_drawing",
        description="电路图绘制与试题组稿", instruction="画电路图",
    )
    skills.create(
        "contract-reviewer", name="contract_review",
        description="合同条款、付款与违约风险审查", instruction="审查合同",
    )
    return database


def _project(db: Database, team: tuple[str, ...] = ("editor-assistant",)) -> dict:
    project = ProjectStore(db).create(
        name="测试项目", employee_id="exam-analyst", owner_id="admin"
    )
    TeamRouter(db).set_team(project["id"], list(team))
    return project


def test_dispatch_prefers_rule_match(db):
    project = _project(db, ("editor-assistant", "contract-reviewer"))
    result = asyncio.run(
        TeamRouter(db).dispatch(project["id"], "分析这份真题的题型和考点")
    )
    assert result["employee_id"] == "exam-analyst"
    assert result["source"] == "rule"


def test_dispatch_falls_back_to_model_on_low_confidence(db, monkeypatch):
    project = _project(db, ("editor-assistant",))

    async def fake(self, text, pool, default_id):
        assert {e["employee_id"] for e in pool} == {"exam-analyst", "editor-assistant"}
        return {"employee_id": "editor-assistant", "reason": "出题/画图"}

    monkeypatch.setattr(TeamRouter, "_model_dispatch", fake)
    result = asyncio.run(
        TeamRouter(db).dispatch(project["id"], "基于真题给我出一道电路图的题")
    )
    assert result["employee_id"] == "editor-assistant"
    assert result["source"] == "model"


def test_dispatch_honours_mention(db):
    project = _project(db, ("editor-assistant",))
    result = asyncio.run(
        TeamRouter(db).dispatch(project["id"], "这题交给 @组稿助手 处理")
    )
    assert result["employee_id"] == "editor-assistant"
    assert result["source"] == "mention"


def test_dispatch_honours_mentions_argument(db):
    project = _project(db, ("editor-assistant",))
    result = asyncio.run(
        TeamRouter(db).dispatch(project["id"], "这轮请直接处理", ["editor-assistant"])
    )
    assert result["employee_id"] == "editor-assistant"
    assert result["source"] == "mention"


def test_dispatch_defaults_when_model_cannot_decide(db, monkeypatch):
    project = _project(db, ("editor-assistant",))

    async def fake(self, text, pool, default_id):
        return None

    monkeypatch.setattr(TeamRouter, "_model_dispatch", fake)
    result = asyncio.run(TeamRouter(db).dispatch(project["id"], "帮我看看这个"))
    assert result["employee_id"] == "exam-analyst"
    assert result["source"] == "default"
