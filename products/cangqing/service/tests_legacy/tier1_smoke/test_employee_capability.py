"""能力卡解析：project > employee > skills > fallback（docs/42 §1.4）。"""

from __future__ import annotations

import pytest

from cangqing_product.runtime.kernel.team.router import TeamRouter, resolve_capability
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/capability.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    database = Database()
    database.init()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config, capability) "
        "VALUES ('specialist', '专员甲', 'p', '1', 'active', '{}', ?)",
        ("真题分析与考点归纳",),
    )
    return database


def test_project_override_wins(db):
    cap, source = resolve_capability(
        db, "specialist", name="专员甲",
        project_capability="本项目专用：只做电学题",
        employee_capability="真题分析与考点归纳",
    )
    assert (cap, source) == ("本项目专用：只做电学题", "project")


def test_employee_capability_used_when_project_empty(db):
    cap, source = resolve_capability(
        db, "specialist", name="专员甲",
        project_capability="", employee_capability="真题分析与考点归纳",
    )
    assert (cap, source) == ("真题分析与考点归纳", "employee")


def test_skills_summary_fallback(db):
    db.execute("UPDATE employee SET capability = '' WHERE id = 'specialist'")
    db.execute(
        "INSERT INTO skill (id, employee_id, name, description, instruction, enabled, scope) "
        "VALUES ('s1', 'specialist', 'exam_analysis', '逐题分析与考点整理', '...', 1, 'official')"
    )
    cap, source = resolve_capability(
        db, "specialist", name="专员甲", project_capability="", employee_capability="",
    )
    assert source == "skills"
    assert "exam_analysis" in cap
    assert "逐题分析与考点整理" in cap
    assert "擅长 专员甲 相关工作" not in cap


def test_name_fallback_never_empty(db):
    cap, source = resolve_capability(
        db, "nobody", name="无名氏", project_capability="", employee_capability="",
    )
    assert source == "fallback"
    assert "无名氏" in cap


def test_team_payload_exposes_effective_capability(db):
    project = __import__("cangqing_product.runtime.kernel.projects", fromlist=["ProjectStore"]).ProjectStore(db).create(
        name="p", employee_id="specialist", owner_id="admin",
    )
    # 主员工不能进团队：再建一个主员工
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES ('primary', '主助手', 'p', '1', 'active', '{}')"
    )
    project2 = __import__("cangqing_product.runtime.kernel.projects", fromlist=["ProjectStore"]).ProjectStore(db).create(
        name="p2", employee_id="primary", owner_id="admin",
    )
    router = TeamRouter(db)
    router.set_team(project2["id"], ["specialist"])
    items = router.team(project2["id"])
    assert items[0]["capability"] == ""
    assert items[0]["employee_capability"] == "真题分析与考点归纳"
    assert items[0]["effective_capability"] == "真题分析与考点归纳"
    assert items[0]["capability_source"] == "employee"
