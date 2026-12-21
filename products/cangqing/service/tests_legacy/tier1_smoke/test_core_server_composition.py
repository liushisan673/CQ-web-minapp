from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from cangqing_product.runtime.kernel.graph import import_pack, parse_pack_file
from cangqing_product.runtime.kernel.license import LicenseFacade
from cangqing_product.runtime.kernel.llm.mock import MockChatModel
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.services.core_server import TenantKernelExecutor, create_service_app
from cangqing_product.runtime.storage.db import Database
from cangqing_core.errors import CoreError
from cangqing_core.executor import ExecutionContext
from cangqing_core.schemas import CoreRequest
from cangqing_product.core_client import CoreClient
from cangqing_product.identity import CoreTokenIssuer, tenant_uuid
from cangqing_product.runs import ChatRunRequest

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "contract-reviewer"


@pytest.mark.asyncio
async def test_deployable_core_composition_runs_kernel_over_http(tmp_path, monkeypatch):
    monkeypatch.setenv("AICORE_JWT_SECRET", "composition-secret")
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/composition.db")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.delenv("CQ_CORE_TENANT_MAP", raising=False)

    db = Database()
    db.init()
    pack = parse_pack_file(FIXTURE / "pack.yaml")
    import_pack(pack, db, content_root=FIXTURE, license_facade=LicenseFacade.load_dev())
    projects = ProjectStore(db)
    project = projects.create(
        name="组合根项目", employee_id="contract-reviewer", owner_id="alice"
    )
    session = projects.create_session(project["id"], "alice")
    app = create_service_app(kernel_model=MockChatModel())
    token = CoreTokenIssuer("composition-secret").issue(
        product_tenant_key="default", actor_id="alice"
    )
    try:
        async with CoreClient(
            "http://core",
            token=token,
            transport=httpx.ASGITransport(app=app),
        ) as client:
            request = ChatRunRequest(
                employee_id="contract-reviewer",
                message="验证可启动的 Core 组合根",
                actor_id="alice",
                project_id=project["id"],
                session_id=session["session_id"],
            ).to_core()
            run = await client.create_run(request, idempotency_key="composition-1")
            for _ in range(100):
                status = await client.get_run(run["run_id"])
                if status["status"] in {"running", "completed", "failed"}:
                    break
                await asyncio.sleep(0.02)
            # Mock 模型可能在首次查询前已完成；终态返回 idle 同样证明路由可达。
            steered = await client.steer_run(run["run_id"], "补充要求")
            assert steered["status"] in {"queued", "idle"}
            events = [event async for event in client.stream_events(run["run_id"])]
            assert events[-1]["type"] == "run_finished"
            status = await client.get_run(run["run_id"])
            assert status["status"] == "completed", status
        assert [m["role"] for m in projects.messages(session["session_id"])] == [
            "user",
            "assistant",
        ]
    finally:
        await app.state.store.close()
        await app.state.store.executor.aclose()
        db.close()


class InterruptThenCompleteRunner:
    def __init__(self):
        self.resume_values = []

    async def aclose(self):
        return None

    async def run(self, employee_id, message, **kwargs):
        return SimpleNamespace(
            session_id=kwargs["session_id"], status="interrupted", final_text=None,
            interrupts=[{"tool": "office.write_docx", "question": "允许写入合同吗？"}],
            event_ids=["audit-approval"], meta={},
        )

    async def resume(self, session_id, value, **kwargs):
        self.resume_values.append(value)
        return SimpleNamespace(
            session_id=session_id, status="completed", final_text="已按确认继续",
            interrupts=[], event_ids=["audit-complete"], meta={},
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(("raw", "expected"), [("high", "high"), ("minimal", "low"), ("auto", None)])
async def test_core_execute_sets_and_resets_reasoning_effort(monkeypatch, raw, expected):
    from cangqing_product.runtime.kernel.llm.reasoning import current_reasoning_effort

    executor = TenantKernelExecutor()
    executor._runner = lambda _tenant: ("default", object(), object())
    observed = []

    class RecordingBridge:
        def __init__(self, _runner, message_store=None):
            pass

        async def execute(self, _context, _sink):
            observed.append(current_reasoning_effort())

    monkeypatch.setattr(
        "cangqing_product.runtime.services.core_server.CangqingKernelExecutor", RecordingBridge
    )
    request = CoreRequest.model_validate(ChatRunRequest(
        employee_id="emp-1", message="你好", actor_id="alice",
        project_id="proj-1", reasoning_effort=raw,
    ).to_core())
    context = ExecutionContext(
        run_id="run-1", request=request, cancel_event=asyncio.Event()
    )
    assert current_reasoning_effort() is None
    await executor.execute(context, SimpleNamespace())
    assert observed == [expected]
    assert current_reasoning_effort() is None


@pytest.mark.asyncio
async def test_core_approval_resume_uses_same_approval_id(tmp_path, monkeypatch):
    monkeypatch.setenv("AICORE_JWT_SECRET", "approval-secret")
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/approval.db")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    db = Database()
    db.init()
    pack = parse_pack_file(FIXTURE / "pack.yaml")
    import_pack(pack, db, content_root=FIXTURE, license_facade=LicenseFacade.load_dev())
    projects = ProjectStore(db)
    project = projects.create(name="审批项目", employee_id="contract-reviewer", owner_id="alice")
    session = projects.create_session(project["id"], "alice")
    runner = InterruptThenCompleteRunner()
    executor = TenantKernelExecutor(
        f"sqlite:///{tmp_path}/approval.db", model=MockChatModel()
    )
    # Avoid constructing a second real KernelRunner: this test targets the Core
    # approval protocol and Cangqing executor mapping, not LangGraph interrupts.
    executor._runners["default"] = runner
    app = create_service_app(kernel_executor=executor)
    token = CoreTokenIssuer("approval-secret").issue(
        product_tenant_key="default", actor_id="alice"
    )
    try:
        async with CoreClient(
            "http://core", token=token, transport=httpx.ASGITransport(app=app)
        ) as client:
            request = ChatRunRequest(
                employee_id="contract-reviewer", message="需要审批", actor_id="alice",
                project_id=project["id"], session_id=session["session_id"],
            ).to_core()
            created = await client.create_run(request)
            run_id = created["run_id"]
            status = None
            for _ in range(50):
                status = await client.get_run(run_id)
                if status["status"] in {"waiting_approval", "failed", "completed"}:
                    break
                await asyncio.sleep(0.02)
            assert status is not None
            assert status["status"] == "waiting_approval", status
            run_record = await app.state.store.get(
                run_id, "00000000-0000-4000-8000-000000000001"
            )
            approval_id = run_record.approval_id
            assert approval_id
            with pytest.raises(Exception) as wrong:
                await client.resume_run(
                    run_id, approval_id="wrong-id", decision="approved"
                )
            assert getattr(wrong.value, "status_code", None) == 409
            resumed = await client.resume_run(
                run_id, approval_id=approval_id, decision="approved",
                input_data={"resume_value": "确认"},
                idempotency_key="approval-resume-1",
            )
            assert resumed["status"] in {"queued", "running", "completed"}
            final = None
            for _ in range(50):
                final = await client.get_run(run_id)
                if final["status"] in {"completed", "failed", "cancelled"}:
                    break
                await asyncio.sleep(0.02)
            assert final is not None
            assert final["status"] == "completed", final
            assert runner.resume_values == ["确认"]
            assert [m["role"] for m in projects.messages(session["session_id"])] == [
                "user", "assistant"
            ]
            with pytest.raises(Exception) as repeated:
                await client.resume_run(
                    run_id, approval_id=approval_id, decision="approved",
                    input_data={"resume_value": "确认"},
                )
            assert getattr(repeated.value, "status_code", None) == 409
    finally:
        await app.state.store.close()
        await executor.aclose()
        db.close()


def test_unmapped_non_default_tenant_is_rejected(tmp_path, monkeypatch):
    monkeypatch.delenv("CQ_CORE_TENANT_MAP", raising=False)
    executor = TenantKernelExecutor(f"sqlite:///{tmp_path}/unmapped.db")
    with pytest.raises(CoreError) as exc:
        executor._runner(tenant_uuid("tenant-a"))
    assert exc.value.code == "tenant_not_provisioned"
