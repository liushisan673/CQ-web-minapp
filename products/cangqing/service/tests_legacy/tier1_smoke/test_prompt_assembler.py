"""提示词 P0：固定顺序、渐进披露、用户隔离与构成审计。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from cangqing_product.runtime.kernel.llm.base import ModelReply
from cangqing_product.runtime.kernel.memory import MemoryZones
from cangqing_product.runtime.kernel.runner import KernelRunner
from cangqing_product.runtime.kernel.runner.prompt_assembler import PromptAssembler
from cangqing_product.runtime.kernel.skills import SkillStore
from cangqing_product.runtime.storage.db import Database

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "contract-reviewer"


class RecordingModel:
    provider = "mock"

    def __init__(self, text: str = "回答") -> None:
        self.text = text
        self.calls: list[list[dict]] = []

    async def ainvoke(self, messages, tools=None):
        self.calls.append(list(messages))
        return ModelReply(text=self.text, model="recording-model")


@pytest.fixture
def db(tmp_path):
    database = Database(f"sqlite:///{tmp_path}/prompt.db")
    database.init()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES ('e1', '员工', 'p', '1', 'active', '{}')"
    )
    database.execute(
        "INSERT INTO memory_official (employee_id, subject_id, key, value, updated_at) "
        "VALUES ('e1', 'e1', 'persona.system_prompt', '你是测试员工。', '2026-01-01')"
    )
    return database


def test_section_order_and_user_memory(db):
    zones = MemoryZones(db)
    zones.write("e1", "user", "style", "回答简洁", subject_id="u1")
    assembly = PromptAssembler(db).assemble(
        _instance(db),
        user_id="u1", skills_prompt="SKILLS", subagent_roster="ROSTER",
        project_rules="PROJECT", runtime_context="RUNTIME",
    )
    names = [s["name"] for s in assembly.sections]
    assert names == [
        "platform", "persona", "capabilities", "project", "user_memory", "runtime"
    ]
    positions = [
        assembly.text.index("【平台约定】"), assembly.text.index("你是测试员工"),
        assembly.text.index("SKILLS"), assembly.text.index("PROJECT"),
        assembly.text.index("已知用户偏好"), assembly.text.index("RUNTIME"),
    ]
    assert positions == sorted(positions)
    assert "回答简洁" in assembly.text
    other = PromptAssembler(db).assemble(_instance(db), user_id="u2")
    assert "回答简洁" not in other.text


def test_large_catalog_only_expands_relevant_and_budget_skips(db):
    store = SkillStore(db)
    for index in range(6):
        store.create(
            "e1", name=f"技能{index}", description=f"领域{index}",
            instruction=f"正文{index} " + "具体操作步骤" * 20,
        )
    prompt, meta = store.render_runtime_prompt_with_meta(
        "e1", "我需要领域3的处理方法", top_k=1,
    )
    assert "【技能目录】" in prompt
    assert all(f"技能{i}" in prompt for i in range(6))
    assert len(meta["injected"]) == 1
    assert meta["injected"][0]["name"] == "技能3"
    assert "正文3" in prompt
    assert "正文0" not in prompt
    assert any(s["reason"] == "not_selected" for s in meta["skipped"])

    small_prompt, small_meta = store.render_runtime_prompt_with_meta(
        "e1", "任意问题", top_k=10,
    )
    assert len(small_meta["injected"]) == 6  # 小技能集保持全文，兼容简单场景

    _tight_prompt, tight = store.render_runtime_prompt_with_meta(
        "e1", "领域3", top_k=1, max_body_tokens=1,
    )
    assert tight["injected"] == []
    assert any(s["reason"] == "token_budget" for s in tight["skipped"])


def test_skill_read_respects_user_override(db):
    store = SkillStore(db)
    skill = store.create("e1", name="合同审查", instruction="只有启用者可见的正文")
    from cangqing_product.runtime.kernel.runner.builtin_tools import _skill_read

    async def scenario():
        from cangqing_product.runtime.kernel.llm.base import ToolCall

        allowed = await _skill_read(
            db, "e1", "u1", ToolCall(id="1", name="skill.read",
                                      args={"name": "合同审查"}),
        )
        store.set_override("e1", skill["id"], "u1", enabled=False)
        denied = await _skill_read(
            db, "e1", "u1", ToolCall(id="2", name="skill.read",
                                      args={"skill_id": skill["id"]}),
        )
        return allowed, denied

    allowed, denied = asyncio.run(scenario())
    assert allowed["ok"] is True and allowed["instruction"] == "只有启用者可见的正文"
    assert denied["ok"] is False


def test_runner_audits_prompt_sections_and_records_skill_read(tmp_path):
    # 使用完整导入的 fixture，确保 employee.pack 可加载。
    from cangqing_product.runtime.kernel.graph import import_pack, parse_pack_file
    from cangqing_product.runtime.kernel.license import LicenseFacade

    data = parse_pack_file(FIXTURE / "pack.yaml")
    fixture_db = Database(f"sqlite:///{tmp_path}/runner.db")
    fixture_db.init()
    inst = import_pack(data, fixture_db, content_root=FIXTURE,
                       license_facade=LicenseFacade.load_dev())
    store = SkillStore(fixture_db)
    store.create(inst.employee_id, name="动态技能", description="动态",
                 instruction="动态正文")
    model = RecordingModel("完成")
    runner = KernelRunner(fixture_db, model=model)

    async def scenario():
        result = await runner.run(
            inst.employee_id, "第一问", chat_id="p", user_id="u1",
        )
        await runner.aclose()
        return result

    result = asyncio.run(scenario())
    composition = [e for e in result.events if e["event_type"] == "prompt_composition"]
    assert len(composition) == 1
    names = [s["name"] for s in composition[0]["payload"]["sections"]]
    assert names[:3] == ["platform", "persona", "capabilities"]
    assert names == ["platform", "persona", "capabilities", "project", "user_memory", "runtime"]
    model_event = [e for e in result.events if e["event_type"] == "model_call"][-1]
    assert model_event["payload"]["skill_mode"] == "progressive"
    assert model_event["payload"]["prompt_sections"]
    assert "skill.read" in model_event["payload"]["tools_offered"]
    system = "\n".join(
        str(m.get("content") or "") for m in model.calls[0] if m.get("role") == "system"
    )
    assert "【平台约定】" in system and "【技能目录】" in system


def _instance(db: Database):
    """PromptAssembler 只需要 employee_id；用最小 duck-typed 对象避免场景包。"""
    from types import SimpleNamespace

    return SimpleNamespace(employee_id="e1", name="员工")
