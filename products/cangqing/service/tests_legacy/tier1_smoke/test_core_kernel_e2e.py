from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from cangqing_product.runtime.audit import AuditQuery
from cangqing_product.runtime.kernel.graph import import_pack, parse_pack_file
from cangqing_product.runtime.kernel.license import LicenseFacade
from cangqing_product.runtime.kernel.llm.base import ModelReply, ToolCall
from cangqing_product.runtime.kernel.llm.mock import MockChatModel
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.runner.executor import KernelRunner
from cangqing_product.runtime.services.cangqing_executor import CangqingKernelExecutor
from cangqing_product.runtime.services.core_server import TenantKernelExecutor
from cangqing_product.runtime.storage.db import Database
from cangqing_core.app import create_app
from cangqing_product.core_client import CoreClient
from cangqing_product.identity import CoreTokenIssuer
from cangqing_product.runs import ChatRunRequest

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "contract-reviewer"


@pytest.mark.asyncio
async def test_core_run_executes_real_kernel_and_persists_session(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/core-e2e.db")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    db = Database()
    db.init()
    data = parse_pack_file(FIXTURE / "pack.yaml")
    import_pack(data, db, content_root=FIXTURE, license_facade=LicenseFacade.load_dev())
    projects = ProjectStore(db, data_root=tmp_path / "data")
    project = projects.create(
        name="Core 联调项目", employee_id="contract-reviewer", owner_id="alice"
    )
    session = projects.create_session(project["id"], "alice")
    runner = KernelRunner(db, model=MockChatModel(), tenant_id="default")
    app = create_app(
        auth_secret="kernel-e2e-secret",
        executor=CangqingKernelExecutor(runner, message_store=projects),
        heartbeat_seconds=0.05,
    )
    token = CoreTokenIssuer("kernel-e2e-secret").issue(
        product_tenant_key="default", actor_id="alice"
    )
    try:
        transport = httpx.ASGITransport(app=app)
        async with CoreClient(
            "http://core", token=token, transport=transport
        ) as client:
            request = ChatRunRequest(
                employee_id="contract-reviewer",
                message="你好，请做一次风险检查",
                actor_id="alice",
                project_id=project["id"],
                session_id=session["session_id"],
            ).to_core()
            run = await client.create_run(request, idempotency_key="kernel-e2e-key")
            events = [event async for event in client.stream_events(run["run_id"])]
            assert events[-1]["type"] == "run_finished"
            status = await client.get_run(run["run_id"])
            assert status["status"] == "completed", status
            assert status["audit_ids"]
        messages = projects.messages(session["session_id"])
        roles = [message["role"] for message in messages]
        assert "user" in roles
        assert "assistant" in roles
        audit = AuditQuery(db).search(session_id=session["session_id"])
        assert audit.total >= 2
    finally:
        await app.state.store.close()
        await runner.aclose()
        db.close()


@pytest.mark.asyncio
async def test_core_steer_reaches_next_model_step(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    db = Database(f"sqlite:///{tmp_path}/core-steer.db")
    db.init()
    data = parse_pack_file(FIXTURE / "pack.yaml")
    import_pack(data, db, content_root=FIXTURE, license_facade=LicenseFacade.load_dev())
    projects = ProjectStore(db, data_root=tmp_path / "data")
    project = projects.create(
        name="Core steer 项目", employee_id="contract-reviewer", owner_id="alice"
    )
    session = projects.create_session(project["id"], "alice")

    class SteerModel:
        provider = "steer-test"

        def __init__(self):
            self.started = asyncio.Event()
            self.release = asyncio.Event()
            self.calls = []

        async def ainvoke(self, messages, tools=None):
            self.calls.append([dict(item) for item in messages])
            if len(self.calls) == 1:
                self.started.set()
                await self.release.wait()
                return ModelReply(tool_calls=[ToolCall(
                    id="steer-list", name="project.list_files", args={},
                )], model=self.provider)
            return ModelReply(text="已吸收补充要求", model=self.provider)

    model = SteerModel()
    runner = KernelRunner(db, model=model, tenant_id="default")
    from cangqing_product.runtime.kernel.runner.steering import SteerHub

    runner.steer_hub = SteerHub()
    executor = TenantKernelExecutor()
    # 测试复用上面的同一 DB/ProjectStore，避免临时 SQLite 连接差异。
    executor._runner = lambda _tenant: ("default", runner, projects)
    app = create_app(
        auth_secret="kernel-steer-secret", executor=executor, heartbeat_seconds=0.05,
    )
    token = CoreTokenIssuer("kernel-steer-secret").issue(
        product_tenant_key="default", actor_id="alice"
    )
    try:
        async with CoreClient(
            "http://core", token=token, transport=httpx.ASGITransport(app=app)
        ) as client:
            run = await client.create_run(ChatRunRequest(
                employee_id="contract-reviewer", message="原始任务", actor_id="alice",
                project_id=project["id"], session_id=session["session_id"],
            ).to_core())
            await asyncio.wait_for(model.started.wait(), timeout=10)
            steered = await client.steer_run(run["run_id"], "补充：只看付款条款")
            assert steered == {"status": "queued", "queued": 1}
            model.release.set()
            events = [event async for event in client.stream_events(run["run_id"])]
            assert events[-1]["type"] == "run_finished"
            status = await client.get_run(run["run_id"])
            assert status["status"] == "completed", status
            injected = [
                str(message.get("content") or "")
                for message in model.calls[-1]
            ]
            assert "补充：只看付款条款" in injected
            messages = projects.messages(session["session_id"])
            assert [m["role"] for m in messages] == ["user", "user", "assistant"]
            assert messages[1]["content"] == "补充：只看付款条款"
    finally:
        await app.state.store.close()
        await runner.aclose()
        db.close()


@pytest.mark.asyncio
async def test_core_real_write_file_emits_tool_events_and_artifact(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    db = Database(f"sqlite:///{tmp_path}/core-file.db")
    db.init()
    data = parse_pack_file(FIXTURE / "pack.yaml")
    data["tools"]["allowed"].append("project.write_file")
    import_pack(data, db, content_root=FIXTURE, license_facade=LicenseFacade.load_dev())
    projects = ProjectStore(db, data_root=tmp_path / "data")
    project = projects.create(
        name="Core 文件项目", employee_id="contract-reviewer", owner_id="alice"
    )
    session = projects.create_session(project["id"], "alice")
    model = MockChatModel(script=[
        ModelReply(tool_calls=[ToolCall(
            id="write-1", name="project.write_file",
            args={"path": "交付/核心报告.md", "content": "# 核心报告"},
        )]),
        ModelReply(text="文件已生成。"),
    ])
    runner = KernelRunner(db, model=model, tenant_id="default")
    app = create_app(
        auth_secret="kernel-file-secret",
        executor=CangqingKernelExecutor(runner, message_store=projects),
        heartbeat_seconds=0.05,
    )
    token = CoreTokenIssuer("kernel-file-secret").issue(
        product_tenant_key="default", actor_id="alice"
    )
    try:
        async with CoreClient(
            "http://core", token=token, transport=httpx.ASGITransport(app=app)
        ) as client:
            run = await client.create_run(ChatRunRequest(
                employee_id="contract-reviewer", message="生成报告", actor_id="alice",
                project_id=project["id"], session_id=session["session_id"],
            ).to_core())
            events = [event async for event in client.stream_events(run["run_id"])]
            assert events[-1]["type"] == "run_finished"
            assert "tool_call_started" in [event["type"] for event in events]
            assert any(
                event["type"] == "tool_result"
                and event["data"]["tool"] == "project.write_file"
                for event in events
            )
            artifacts = await client.artifacts(run["run_id"])
            # P0 起 Agent 写入先进入待审查提案，正式目录与产物不变
            assert artifacts["items"] == []
            rows = db.query(
                "SELECT new_path, status FROM artifact_file_change "
                "WHERE tenant_id = ? AND project_id = ?",
                ("default", project["id"]),
            )
            assert rows == [("交付/核心报告.md", "pending")]
        assert projects.list_files(project["id"]) == []
    finally:
        await app.state.store.close()
        await runner.aclose()
        db.close()


@pytest.mark.asyncio
async def test_core_real_kernel_interrupt_and_resume(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    db = Database(f"sqlite:///{tmp_path}/core-approval.db")
    db.init()
    data = parse_pack_file(FIXTURE / "pack.yaml")
    import_pack(data, db, content_root=FIXTURE, license_facade=LicenseFacade.load_dev())
    projects = ProjectStore(db, data_root=tmp_path / "data")
    project = projects.create(
        name="Core 审批项目", employee_id="contract-reviewer", owner_id="alice"
    )
    session = projects.create_session(project["id"], "alice")
    model = MockChatModel(script=[
        ModelReply(tool_calls=[ToolCall(
            id="confirm-1", name="contract.confirm",
            args={"risk_summary": "需要人工确认"},
        )]),
        ModelReply(text="已确认，输出最终结论。"),
    ])
    runner = KernelRunner(db, model=model, tenant_id="default")
    app = create_app(
        auth_secret="kernel-approval-secret",
        executor=CangqingKernelExecutor(runner, message_store=projects),
        heartbeat_seconds=0.05,
    )
    token = CoreTokenIssuer("kernel-approval-secret").issue(
        product_tenant_key="default", actor_id="alice"
    )
    try:
        async with CoreClient(
            "http://core", token=token, transport=httpx.ASGITransport(app=app)
        ) as client:
            request = ChatRunRequest(
                employee_id="contract-reviewer", message="审查合同", actor_id="alice",
                project_id=project["id"], session_id=session["session_id"],
            ).to_core()
            created = await client.create_run(request)
            run_id = created["run_id"]
            for _ in range(100):
                status = await client.get_run(run_id)
                if status["status"] in {"waiting_approval", "failed"}:
                    break
                await asyncio.sleep(0.02)
            assert status["status"] == "waiting_approval", status
            record = await app.state.store.get(
                run_id, "00000000-0000-4000-8000-000000000001"
            )
            approval_id = record.approval_id
            await client.resume_run(
                run_id, approval_id=approval_id, decision="approved",
                input_data={"resume_value": "确认"},
            )
            for _ in range(100):
                final = await client.get_run(run_id)
                if final["status"] in {"completed", "failed"}:
                    break
                await asyncio.sleep(0.02)
            assert final["status"] == "completed", final
            messages = projects.messages(session["session_id"])
            assert messages[-1]["content"] == "已确认，输出最终结论。"
    finally:
        await app.state.store.close()
        await runner.aclose()
        db.close()
