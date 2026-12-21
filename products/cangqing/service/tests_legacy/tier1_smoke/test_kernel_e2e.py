"""M1 任务3 回归：内核纵向贯通（tier1 smoke，每 commit 跑）。

覆盖：场景包导入→入库 / license 门面 / 记忆三区 / 编译（含矩阵接口位）/
runner 执行（checkpointer 落库 + AuditEvent 事件流 + 中断恢复）。

说明：M1 内核自测使用 MockChatModel（用户 LLM 决策未落地，README §6 ②）；
GOAL.md 红线——M1 演示验收前必须接真实模型，届时本组测试补充
openai_compatible 路径的用例（当前该实现标注【待验证】）。

任务 4 修订：SQLite checkpointer 拆独立库文件
（<tmp>/kernel-checkpoints.db，跨连接写竞争修复），checkpoints 表
不再位于 kernel.db，断言改经 sqlite_checkpoints_path() 查询。
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest

from cangqing_product.runtime.kernel.graph import (
    EmployeeInstance,
    compile,
    compile_matrix,
    import_pack,
    load_employee,
    parse_pack_file,
)
from cangqing_product.runtime.kernel.graph.compiler import MatrixNotEnabled
from cangqing_product.runtime.kernel.graph.instance import PackImportError
from cangqing_product.runtime.kernel.license import LicenseClaims, LicenseFacade
from cangqing_product.runtime.kernel.llm.base import ModelReply, ToolCall
from cangqing_product.runtime.kernel.llm.mock import MockChatModel
from cangqing_product.runtime.kernel.memory import MemoryZones
from cangqing_product.runtime.kernel.runner import KernelRunner
from cangqing_product.runtime.kernel.runner.checkpointer import sqlite_checkpoints_path
from cangqing_product.runtime.storage.db import Database

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "contract-reviewer"


@pytest.fixture
def kernel_db(tmp_path):
    db = Database(f"sqlite:///{tmp_path}/kernel.db")
    db.init()
    return db


@pytest.fixture
def dev_license():
    return LicenseFacade.load_dev()


@pytest.fixture
def imported_employee(kernel_db, dev_license):
    data = parse_pack_file(FIXTURE / "pack.yaml")
    return import_pack(data, kernel_db, content_root=FIXTURE, license_facade=dev_license)


# ------------------------------------------------------------------ 导入链路
class TestPackImport:
    def test_import_persists_pack_and_employee(self, kernel_db, imported_employee):
        inst = imported_employee
        assert inst.employee_id == "contract-reviewer"
        assert inst.name == "合同审查员（简化版）"
        rows = kernel_db.query(
            "SELECT id, version, checksum, factory_test FROM pack_instance"
        )
        assert rows and rows[0][0] == "contract-reviewer" and rows[0][1] == "1.0.0"
        assert len(rows[0][2]) == 64  # sha256 hex
        emp = kernel_db.query("SELECT id, name, pack_id, status FROM employee")
        assert emp[0] == ("contract-reviewer", "合同审查员（简化版）", "contract-reviewer", "active")

    def test_duplicate_import_rejected(self, kernel_db, dev_license, imported_employee):
        data = parse_pack_file(FIXTURE / "pack.yaml")
        with pytest.raises(PackImportError, match="拒绝重复导入"):
            import_pack(data, kernel_db, content_root=FIXTURE, license_facade=dev_license)

    def test_license_seats_limit_blocks_second_employee(self, kernel_db, dev_license, imported_employee):
        data = parse_pack_file(FIXTURE / "pack.yaml")
        data["pack"]["id"] = "second-pack"
        data["pack"]["version"] = "2.0.0"
        data["persona"]["name"] = "第二员工"
        with pytest.raises(PackImportError, match="超出 license 员工位上限"):
            import_pack(data, kernel_db, license_facade=dev_license, ingest_knowledge=False)

    def test_load_employee_roundtrip(self, kernel_db, imported_employee):
        inst2 = load_employee(kernel_db, "contract-reviewer")
        assert isinstance(inst2, EmployeeInstance)
        assert inst2.pack.pack.id == "contract-reviewer"
        assert inst2.graph_def.node == "generate"
        assert inst2.allowed_tools() == ["kb.search", "crm.customer_search", "contract.confirm"]

    def test_official_zone_loaded_on_import(self, kernel_db, imported_employee):
        zones = MemoryZones(kernel_db)
        official = zones.read_zone("contract-reviewer", "official")
        assert "persona.system_prompt" in official
        assert "企业合同审查数字员工" in official["persona.system_prompt"]
        assert "风险等级" in official["knowledge.onboarding"]
        assert "contract_risk_scan" in official["skills"]

    def test_library_ingested_to_vector_store(self, imported_employee, kernel_db):
        from cangqing_product.runtime.kernel.llm.embeddings import embed_one
        from cangqing_product.runtime.storage.vector import get_vector_store

        store = get_vector_store(db=kernel_db)
        hits = store.search(
            "contract-reviewer",
            embed_one("付款条款 预付款 验收后付款 违约金", db=kernel_db),
            top_k=5,
        )
        # 本地 all-MiniLM-L6-v2 以英文语料为主，中文语义排序不保证第一，但应召回付款条款文档
        assert hits and any(
            hit["payload"]["file"].endswith("clause-payment.md") for hit in hits
        )


# ------------------------------------------------------------------ license
class TestLicenseFacade:
    def test_dev_license_claims(self, dev_license):
        assert dev_license.sku() == "agent"
        assert dev_license.max_employees() == 1
        assert dev_license.module_enabled("matrix") is False
        assert dev_license.status()["expired"] is False

    def test_record_writes_license_table(self, kernel_db, dev_license):
        dev_license.record(kernel_db)
        rows = kernel_db.query("SELECT claims, verified_at FROM license_record")
        assert rows and rows[0][1] is None  # dev 声明态：未验签
        claims = LicenseClaims.model_validate_json(rows[0][0])
        assert claims.sku == "agent"

    def test_load_signed_requires_verifier(self, dev_license):
        with pytest.raises(NotImplementedError, match="M2"):
            dev_license.load_signed(b"fake-signed")


# ------------------------------------------------------------------ 记忆三区
class TestMemoryZones:
    def test_physical_isolation_three_tables(self, kernel_db):
        zones = MemoryZones(kernel_db)
        zones.write("e1", "official", "k", "a")
        zones.write("e1", "learned", "k", "b")
        zones.write("e1", "user", "k", "c")
        counts = {
            t: kernel_db.query(f"SELECT COUNT(*) FROM {t}")[0][0]
            for t in ("memory_official", "memory_learned", "memory_user")
        }
        assert counts == {"memory_official": 1, "memory_learned": 1, "memory_user": 1}

    def test_unknown_zone_rejected(self, kernel_db):
        zones = MemoryZones(kernel_db)
        with pytest.raises(Exception):
            zones.read("e1", "shared", "k")  # 跨区/未知区无路径

    def test_replace_official_keeps_learned_and_user(self, kernel_db):
        zones = MemoryZones(kernel_db)
        zones.write("e1", "official", "prompt", "v1")
        zones.write("e1", "learned", "self_skill", "沉淀技能")
        zones.write("e1", "user", "pref", "简洁")
        removed = zones.replace_official("e1", {"prompt": "v2", "extra": "新增"})
        assert removed == 1
        assert zones.read("e1", "official", "prompt") == "v2"
        assert zones.read("e1", "learned", "self_skill") == "沉淀技能"  # 升级不伤沉淀
        assert zones.read("e1", "user", "pref") == "简洁"


# --------------------------------------------------------------------- 编译
class TestCompile:
    def test_agent_graph_topology(self, imported_employee):
        graph = compile(imported_employee)  # 无 checkpointer（拓扑检查）
        assert "generate" in graph.get_graph().nodes

    def test_matrix_extension_point_blocked_by_license(self, imported_employee, dev_license):
        with pytest.raises(MatrixNotEnabled):
            compile_matrix([imported_employee], license_facade=dev_license)

    def test_factory_extension_point_is_interface_only(self):
        from cangqing_product.runtime.kernel.graph.compiler import EmployeeFactory

        assert EmployeeFactory is not None  # 接口位：无实现（M5）


# ------------------------------------------------------------------ runner
def _scripted_model() -> MockChatModel:
    return MockChatModel(script=[
        ModelReply(tool_calls=[ToolCall(id="c1", name="kb.search", args={"query": "付款条款 风险"})]),
        ModelReply(tool_calls=[ToolCall(id="c2", name="crm.customer_search", args={"name": "西安"})]),
        ModelReply(tool_calls=[ToolCall(id="c3", name="contract.confirm", args={"risk_summary": "付款条款高风险：预付比例超50%"})]),
        ModelReply(text="风险提示（经人工确认）：付款条款高风险——预付款比例超过50%且无里程碑绑定。"),
    ])


class RecordingModel:
    provider = "mock"

    def __init__(self, text: str = "回答") -> None:
        self.text = text
        self.calls: list[list[dict]] = []

    async def ainvoke(self, messages, tools=None):
        self.calls.append(list(messages))
        return ModelReply(text=self.text, model="recording-model")


class TestKernelRunnerE2E:
    def test_full_round_with_tools_and_events(self, kernel_db, imported_employee):
        runner = KernelRunner(kernel_db, model=_scripted_model())

        async def scenario():
            r1 = await runner.run(
                "contract-reviewer", "帮我看下这份采购合同的付款条款风险",
                chat_id="chat-1", user_id="u-001",
            )
            return r1

        r1 = asyncio.run(scenario())
        assert r1.status == "interrupted"
        assert r1.interrupts and r1.interrupts[0]["tool"] == "contract.confirm"
        # 中断前事件流：message_in + 3×(model_call + tool_call)
        types = [e["event_type"] for e in r1.events]
        assert types[0] == "message_in"
        assert types.count("model_call") >= 3
        assert types.count("tool_call") >= 3
        assert "message_out" not in types

    def test_interrupt_resume_completes_and_audits(self, kernel_db, imported_employee):
        runner = KernelRunner(kernel_db, model=_scripted_model())

        async def scenario():
            r1 = await runner.run(
                "contract-reviewer", "帮我看下这份采购合同的付款条款风险",
                chat_id="chat-1", user_id="u-001",
            )
            r2 = await runner.resume(r1.session_id, "同意，按此输出")
            return r1, r2

        r1, r2 = asyncio.run(scenario())
        assert r2.status == "completed"
        assert "人工确认结果" in r2.final_text or "风险提示" in r2.final_text
        types = [e["event_type"] for e in r2.events]
        assert types[-1] == "message_out"
        assert types.count("message_out") == 1
        # 出口事件 actor = employee
        assert r2.events[-1]["actor"] == "employee:contract-reviewer"

    def test_pending_interrupts_available_across_interrupt_and_resume(
        self, kernel_db, imported_employee,
    ):
        runner = KernelRunner(kernel_db, model=_scripted_model())

        async def scenario():
            r1 = await runner.run(
                "contract-reviewer", "帮我看下这份采购合同的付款条款风险",
                chat_id="chat-1", user_id="u-001",
            )
            pending1 = await runner.pending_interrupts(r1.session_id)
            r2 = await runner.resume(r1.session_id, "确认")
            pending2 = await runner.pending_interrupts(r1.session_id)
            await runner.aclose()
            return r1, pending1, r2, pending2

        r1, pending1, r2, pending2 = asyncio.run(scenario())
        assert r1.status == "interrupted"
        assert pending1 and pending1[0]["tool"] == "contract.confirm"
        assert r2.status == "completed"
        assert pending2 == []

    def test_clone_thread_copies_model_context(self, kernel_db, imported_employee):
        runner = KernelRunner(
            kernel_db, model=MockChatModel(script=[ModelReply(text="第一轮回答")])
        )
        target = "branch-session-1"

        async def scenario():
            r1 = await runner.run(
                "contract-reviewer", "记住：项目代号青鸟",
                chat_id="chat-branch", user_id="u-001",
            )
            cloned = await runner.clone_thread(r1.session_id, target, "contract-reviewer")
            checkpointer = await runner._ensure_checkpointer()
            graph = compile(load_employee(kernel_db, "contract-reviewer"), checkpointer)
            snap = await graph.aget_state({"configurable": {"thread_id": target}})
            await runner.aclose()
            return r1, cloned, snap

        r1, cloned, snap = asyncio.run(scenario())
        assert cloned is True
        contents = [str(m.get("content")) for m in snap.values.get("messages", [])]
        assert any("项目代号青鸟" in c for c in contents)
        assert any("第一轮回答" in c for c in contents)
        assert snap.values.get("messages")  # 新 thread 上下文与源会话一致

    def test_clone_thread_respects_branch_point(self, kernel_db, imported_employee):
        runner = KernelRunner(
            kernel_db,
            model=MockChatModel(script=[
                ModelReply(text="第一轮回答"),
                ModelReply(text="第二轮回答"),
            ]),
        )
        target = "branch-session-cut"

        async def scenario():
            r1 = await runner.run(
                "contract-reviewer", "第一问", chat_id="chat-cut", user_id="u-001",
            )
            r2 = await runner.run(
                "contract-reviewer", "第二问", chat_id="chat-cut", user_id="u-001",
                session_id=r1.session_id,
            )
            cloned = await runner.clone_thread(
                r2.session_id, target, "contract-reviewer", up_to_message_count=2,
            )
            checkpointer = await runner._ensure_checkpointer()
            graph = compile(load_employee(kernel_db, "contract-reviewer"), checkpointer)
            snap = await graph.aget_state({"configurable": {"thread_id": target}})
            await runner.aclose()
            return cloned, snap

        cloned, snap = asyncio.run(scenario())
        assert cloned is True
        contents = [str(m.get("content")) for m in snap.values.get("messages", [])]
        assert any("第一轮回答" in c for c in contents)
        assert not any("第二轮回答" in c for c in contents)

    def test_rewind_thread_truncates_model_context(self, kernel_db, imported_employee):
        runner = KernelRunner(
            kernel_db,
            model=MockChatModel(script=[
                ModelReply(text="第一轮回答"),
                ModelReply(text="第二轮回答"),
                ModelReply(text="重新回答"),
            ]),
        )

        async def scenario():
            r1 = await runner.run(
                "contract-reviewer", "第一问", chat_id="chat-rewind", user_id="u-001",
            )
            await runner.run(
                "contract-reviewer", "第二问", chat_id="chat-rewind", user_id="u-001",
                session_id=r1.session_id,
            )
            rewound = await runner.rewind_thread(r1.session_id, 1)
            checkpointer = await runner._ensure_checkpointer()
            graph = compile(load_employee(kernel_db, "contract-reviewer"), checkpointer)
            snap = await graph.aget_state(
                {"configurable": {"thread_id": r1.session_id}}
            )
            await runner.run(
                "contract-reviewer", "重新问", chat_id="chat-rewind", user_id="u-001",
                session_id=r1.session_id,
            )
            await runner.aclose()
            return rewound, snap

        rewound, snap = asyncio.run(scenario())
        assert rewound is True
        contents = [str(m.get("content")) for m in snap.values.get("messages", [])]
        assert any("第一问" in c for c in contents)
        assert not any("第二问" in c for c in contents)
        assert not any("第二轮回答" in c for c in contents)

    def test_checkpointer_persisted_per_turn(self, kernel_db, imported_employee):
        runner = KernelRunner(kernel_db, model=_scripted_model())

        async def scenario():
            r1 = await runner.run(
                "contract-reviewer", "帮我看付款条款",
                chat_id="chat-9", user_id="u-009",
            )
            await runner.resume(r1.session_id, "ok")
            return r1

        r1 = asyncio.run(scenario())
        # 任务4：checkpoints 表在独立库文件（与业务库物理隔离，写竞争修复）
        cp_conn = sqlite3.connect(sqlite_checkpoints_path(kernel_db))
        try:
            rows = cp_conn.execute("SELECT COUNT(*) FROM checkpoints").fetchall()
        finally:
            cp_conn.close()
        assert rows[0][0] >= 4  # 逐 super-step 落快照（≥ 4 回合）
        assert r1.meta["checkpointer"] == "sqlite"

    def test_audit_events_append_only(self, kernel_db, imported_employee):
        runner = KernelRunner(kernel_db, model=_scripted_model())

        async def scenario():
            return await runner.run("contract-reviewer", "看条款", chat_id="c", user_id="u")

        asyncio.run(scenario())
        with pytest.raises(Exception, match="append-only"):
            kernel_db.execute("DELETE FROM audit_event")

    def test_second_round_reuses_session_history(self, kernel_db, imported_employee):
        runner = KernelRunner(kernel_db, model=_scripted_model())

        async def scenario():
            r1 = await runner.run(
                "contract-reviewer", "付款条款风险", chat_id="chat-2", user_id="u-002",
            )
            await runner.resume(r1.session_id, "同意")
            model2 = MockChatModel(script=[  # 第 4 回合（历史 4 条 assistant）后继续
                ModelReply(text="(mock) 补充：终止条款也有单方任意解除风险。"),
                ModelReply(text="(mock) ok"),
            ])
            r3 = await runner.run(
                "contract-reviewer", "再看终止条款",
                chat_id="chat-2", user_id="u-002", model=model2,
            )
            return r3

        r3 = asyncio.run(scenario())
        assert r3.status == "completed"
        # 同一会话：第二轮 message_in 追加，历史不重置
        types = [e["event_type"] for e in r3.events]
        assert types.count("message_in") == 2

    def test_tool_not_in_whitelist_skipped(self, kernel_db, imported_employee):
        runner = KernelRunner(kernel_db, model=_scripted_model())

        async def scenario():
            return await runner.run("contract-reviewer", "hi", chat_id="c", user_id="u")

        r = asyncio.run(scenario())
        # fixture 白名单全为内置工具 → skipped 为空（连接器工具 M2 装配路径）
        assert r.meta["skipped_tools"] == []

    def test_existing_session_reloads_skill_changes_and_overrides(
        self, kernel_db, imported_employee,
    ):
        from cangqing_product.runtime.kernel.skills import SkillStore

        model = RecordingModel()
        runner = KernelRunner(kernel_db, model=model)
        store = SkillStore(kernel_db)

        async def scenario():
            await runner.run("contract-reviewer", "第一问", chat_id="skills", user_id="u-001")
            skill = store.create(
                "contract-reviewer", name="动态技能", instruction="技能版本一",
            )
            r2 = await runner.run(
                "contract-reviewer", "第二问", chat_id="skills", user_id="u-001",
            )
            store.update("contract-reviewer", skill["id"], instruction="技能版本二")
            await runner.run("contract-reviewer", "第三问", chat_id="skills", user_id="u-001")
            store.set_override("contract-reviewer", skill["id"], "u-001", enabled=False)
            r4 = await runner.run("contract-reviewer", "第四问", chat_id="skills", user_id="u-001")
            graph = compile(imported_employee, runner.checkpointer)
            snap = await graph.aget_state({"configurable": {"thread_id": r4.session_id}})
            await runner.aclose()
            return skill, r2, r4, snap

        skill, r2, r4, snap = asyncio.run(scenario())

        def system_text(call: list[dict]) -> str:
            return "\n".join(
                str(m.get("content") or "") for m in call if m.get("role") == "system"
            )

        assert "技能版本一" in system_text(model.calls[1])
        assert "技能版本二" in system_text(model.calls[2])
        assert "技能版本一" not in system_text(model.calls[2])
        assert "动态技能" not in system_text(model.calls[3])
        injected = r2.events[-2]["payload"].get("skills_injected", [])
        assert any(item["skill_id"] == skill["id"] and item["version"] == "1" for item in injected)
        last_model_event = [e for e in r4.events if e["event_type"] == "model_call"][-1]
        assert all(item["skill_id"] != skill["id"] for item in last_model_event["payload"]["skills_injected"])
        messages = snap.values["messages"]
        employee_prompts = [
            m for m in messages
            if m.get("role") == "system" and not str(m.get("content") or "").startswith("[Archived")
        ]
        assert len(employee_prompts) == 1

    def test_shared_project_session_uses_current_users_skill_overrides(
        self, kernel_db, imported_employee, tmp_path,
    ):
        from cangqing_product.runtime.kernel.projects import ProjectStore
        from cangqing_product.runtime.kernel.skills import SkillStore

        model = RecordingModel()
        runner = KernelRunner(kernel_db, model=model)
        skill_store = SkillStore(kernel_db)
        projects = ProjectStore(kernel_db, data_root=tmp_path / "shared-project-user")

        async def scenario():
            project = projects.create(
                name="共享项目", employee_id="contract-reviewer", owner_id="alice",
            )
            session = projects.create_session(project["id"], "alice")
            skill = skill_store.create(
                "contract-reviewer", name="当前用户技能", instruction="按当前用户注入",
            )
            skill_store.set_override(
                "contract-reviewer", skill["id"], "alice", enabled=False,
            )
            common = {
                "chat_id": session["session_id"], "session_id": session["session_id"],
                "project_id": project["id"], "channel": "web",
            }
            await runner.run("contract-reviewer", "alice 发言", user_id="alice", **common)
            await runner.run("contract-reviewer", "bob 发言", user_id="bob", **common)
            await runner.aclose()

        asyncio.run(scenario())

        def system_text(call):
            return "\n".join(
                str(message.get("content") or "")
                for message in call if message.get("role") == "system"
            )

        assert "按当前用户注入" not in system_text(model.calls[0])
        assert "按当前用户注入" in system_text(model.calls[1])

    def test_project_resume_uses_approvers_skill_overrides(
        self, kernel_db, imported_employee, tmp_path,
    ):
        from cangqing_product.runtime.kernel.projects import ProjectStore
        from cangqing_product.runtime.kernel.skills import SkillStore

        scripted = _scripted_model()
        model = RecordingModel()

        class RecordingScriptedModel:
            provider = "mock"

            async def ainvoke(self, messages, tools=None):
                model.calls.append(list(messages))
                return await scripted.ainvoke(messages, tools)

        runner = KernelRunner(kernel_db, model=RecordingScriptedModel())
        projects = ProjectStore(kernel_db, data_root=tmp_path / "resume-approver")
        skill_store = SkillStore(kernel_db)

        async def scenario():
            project = projects.create(
                name="恢复审批", employee_id="contract-reviewer", owner_id="alice",
            )
            session = projects.create_session(project["id"], "alice")
            skill = skill_store.create(
                "contract-reviewer", name="批准人技能", instruction="批准人私有指令",
            )
            skill_store.set_override(
                "contract-reviewer", skill["id"], "bob", enabled=False,
            )
            first = await runner.run(
                "contract-reviewer", "帮我看下这份采购合同的付款条款风险",
                chat_id=session["session_id"], session_id=session["session_id"],
                project_id=project["id"], user_id="alice",
            )
            assert first.status == "interrupted"
            resumed = await runner.resume(
                first.session_id, "同意，按此输出", user_id="bob",
            )
            assert resumed.status == "completed"
            await runner.aclose()

        asyncio.run(scenario())
        resume_system = "\n".join(
            str(message.get("content") or "")
            for message in model.calls[-1] if message.get("role") == "system"
        )
        assert "批准人私有指令" not in resume_system

    def test_compacted_history_reaches_model_and_checkpoint(
        self, kernel_db, imported_employee, monkeypatch,
    ):
        from cangqing_product.runtime.kernel.graph.nodes import ReplaceMessages
        from cangqing_product.runtime.kernel.runner.sessions import get_or_create_session

        model = RecordingModel("压缩后回答")
        summary_model = RecordingModel("已保留：项目代号青鸟")
        monkeypatch.setattr(
            "cangqing_product.runtime.kernel.llm.get_model", lambda **kwargs: summary_model,
        )
        runner = KernelRunner(kernel_db, model=model)

        async def scenario():
            session_id = get_or_create_session(
                kernel_db, "contract-reviewer", "web", "compact", "u-001",
            )
            checkpointer = await runner._ensure_checkpointer()
            graph = compile(imported_employee, checkpointer)
            history = [{"role": "system", "content": "原员工提示词"}] + [
                {"role": "user" if index % 2 == 0 else "assistant", "content": f"旧消息-{index}"}
                for index in range(41)
            ]
            await graph.aupdate_state(
                {"configurable": {"thread_id": session_id}},
                {"messages": ReplaceMessages(history)},
            )
            result = await runner.run(
                "contract-reviewer", "最新问题", chat_id="compact", user_id="u-001",
                session_id=session_id,
            )
            snap = await graph.aget_state({"configurable": {"thread_id": session_id}})
            await runner.aclose()
            return result, snap

        result, snap = asyncio.run(scenario())
        assert result.status == "completed"
        assert len(summary_model.calls) == 1
        model_text = "\n".join(str(m.get("content") or "") for m in model.calls[0])
        assert "[Archived Context Summary]" in model_text
        assert "已保留：项目代号青鸟" in model_text
        assert "旧消息-0" not in model_text
        assert "旧消息-40" in model_text
        checkpoint_text = "\n".join(
            str(m.get("content") or "") for m in snap.values["messages"]
        )
        assert "已保留：项目代号青鸟" in checkpoint_text
        assert "旧消息-0" not in checkpoint_text
        assert len(snap.values["messages"]) < 20
