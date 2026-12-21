"""Real Core HTTP + Cangqing team orchestrator adapter tests."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.storage.db import Database
from cangqing_core.app import create_app
from cangqing_product.identity import DEFAULT_GLOBAL_TENANT, CoreTokenIssuer
from cangqing_product.runs import ChatRunRequest
from cangqing_product.runtime.services.core_server import TenantKernelExecutor


class TeamRunner:
    def __init__(self, db: Database, *, block: bool = False) -> None:
        self.db = db
        self.resume_calls = 0
        self.block = block
        self.started = asyncio.Event()

    async def run(self, employee_id, text, **kwargs):
        if self.block:
            self.started.set()
            await asyncio.Event().wait()
        if getattr(self, "interrupt_employee", None) == employee_id:
            self.interrupt_employee = None
            return SimpleNamespace(
                status="interrupted", final_text="", events=[], session_id="confirm-session",
                interrupts=[{"interrupt_id": "confirm-1", "question": "是否继续？"}],
            )
        return SimpleNamespace(
            status="completed", final_text=f"{employee_id} 的任务结果",
            events=[], session_id=None,
        )

    async def resume(self, session_id, answer, **kwargs):
        self.resume_calls += 1
        return SimpleNamespace(status="completed", final_text="确认后继续完成", events=[])


def _database(tmp_path, monkeypatch) -> Database:
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'core-team.db'}")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    db = Database()
    db.init()
    for index in range(1, 4):
        db.execute(
            "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
            "VALUES (?,?,?,?,?,?)",
            (f"emp-{index}", f"员工{index}", "pack-1", "1.0.0", "active", "{}"),
        )
    return db


def _core_request(project_id: str, session_id: str, *, team=None) -> dict:
    return ChatRunRequest(
        employee_id="emp-1", message="完成合同审查", actor_id="alice",
        project_id=project_id, session_id=session_id, team=team or {
            "supervisor_id": "emp-1", "specialist_ids": ["emp-2", "emp-3"],
            "task_specs": [
                {"title": "付款审查", "employee_id": "emp-2", "depends_on": []},
                {"title": "交付审查", "employee_id": "emp-3", "depends_on": []},
            ],
        },
    ).to_core()


def _client(app, secret="team-secret"):
    token = CoreTokenIssuer(secret).issue(product_tenant_key="default", actor_id="alice")
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://core",
        headers={"Authorization": f"Bearer {token}"}, trust_env=False,
    )


@pytest.mark.asyncio
async def test_core_team_run_completes_with_same_id(tmp_path, monkeypatch):
    db = _database(tmp_path, monkeypatch)
    projects = ProjectStore(db)
    project = projects.create(name="Core 团队项目", employee_id="emp-1", owner_id="alice")
    session = projects.create_session(project["id"], "alice")
    executor = TenantKernelExecutor()
    runner = TeamRunner(db)
    executor._runners["default"] = runner
    app = create_app(executor=executor, auth_secret="team-secret", heartbeat_seconds=0.02)

    async with _client(app) as client:
        created = await client.post(
            "/v1/runs", json=_core_request(project["id"], session["session_id"]),
        )
        assert created.status_code == 202, created.text
        run_id = created.json()["run_id"]
        for _ in range(100):
            status = await client.get(f"/v1/runs/{run_id}")
            if status.json()["status"] in {"completed", "failed", "cancelled"}:
                break
            await asyncio.sleep(0.02)
        final = status.json()
        assert final["status"] == "completed", final
        # Core run_id 直接作为 team_run.id，旧团队详情可继续查询。
        row = db.query("SELECT status, session_id FROM team_run WHERE id = ?", (run_id,))
        assert row and row[0][0] == "completed"
        assert row[0][1] == session["session_id"]
        # 无实际子会话时 audit_ids 为空；字段仍须随终态持久化。
        finished = [
            event for event in await app.state.store.events_after(run_id, DEFAULT_GLOBAL_TENANT)
            if event.type == "run_finished"
        ]
        assert len(finished) == 1
        assert finished[0].data["audit_ids"] == []
        messages = projects.messages(session["session_id"])
        assert any("团队任务" in message["content"] for message in messages)
    await app.state.store.close()


class OneFailureTeamRunner(TeamRunner):
    async def run(self, employee_id, text, **kwargs):
        if employee_id == "emp-3":
            raise RuntimeError("core 下游不可用")
        return SimpleNamespace(
            status="completed", final_text=f"{employee_id} 成功",
            events=[], session_id=None,
        )


@pytest.mark.asyncio
async def test_core_team_partial_is_completed_with_summary_status(tmp_path, monkeypatch):
    db = _database(tmp_path, monkeypatch)
    projects = ProjectStore(db)
    project = projects.create(name="Core 部分失败项目", employee_id="emp-1", owner_id="alice")
    session = projects.create_session(project["id"], "alice")
    executor = TenantKernelExecutor()
    executor._runners["default"] = OneFailureTeamRunner(db)
    app = create_app(executor=executor, auth_secret="team-secret", heartbeat_seconds=0.02)

    async with _client(app) as client:
        created = await client.post(
            "/v1/runs", json=_core_request(project["id"], session["session_id"]),
        )
        assert created.status_code == 202, created.text
        run_id = created.json()["run_id"]
        for _ in range(100):
            final = (await client.get(f"/v1/runs/{run_id}")).json()
            if final["status"] in {"completed", "failed", "cancelled"}:
                break
            await asyncio.sleep(0.02)
        assert final["status"] == "completed", final
        row = db.query("SELECT status FROM team_run WHERE id = ?", (run_id,))
        assert row and row[0][0] == "partial"
        events = await app.state.store.events_after(run_id, DEFAULT_GLOBAL_TENANT)
        finished = [event for event in events if event.type == "run_finished"]
        assert len(finished) == 1
        assert finished[0].data["status"] == "completed"
        assert finished[0].data["summary_status"] == "partial"
        snapshots = [
            event.data["team_run"]["status"]
            for event in events
            if event.type == "tool_result" and event.data.get("team_run")
        ]
        assert snapshots[-1] == "partial"
    await app.state.store.close()


class AllFailureTeamRunner(TeamRunner):
    async def run(self, employee_id, text, **kwargs):
        raise RuntimeError(f"{employee_id} 全部失败注入")


@pytest.mark.asyncio
async def test_core_team_all_failed_preserves_team_snapshot(tmp_path, monkeypatch):
    db = _database(tmp_path, monkeypatch)
    projects = ProjectStore(db)
    project = projects.create(name="Core 全部失败项目", employee_id="emp-1", owner_id="alice")
    session = projects.create_session(project["id"], "alice")
    executor = TenantKernelExecutor()
    executor._runners["default"] = AllFailureTeamRunner(db)
    app = create_app(executor=executor, auth_secret="team-secret", heartbeat_seconds=0.02)

    async with _client(app) as client:
        created = await client.post(
            "/v1/runs", json=_core_request(project["id"], session["session_id"]),
        )
        assert created.status_code == 202, created.text
        run_id = created.json()["run_id"]
        for _ in range(100):
            final = (await client.get(f"/v1/runs/{run_id}")).json()
            if final["status"] in {"completed", "failed", "cancelled"}:
                break
            await asyncio.sleep(0.02)
        assert final["status"] == "failed", final
        row = db.query("SELECT status, session_id FROM team_run WHERE id = ?", (run_id,))
        assert row and row[0][0] == "failed" and row[0][1] == session["session_id"]
        tasks = db.query(
            "SELECT status, result FROM team_task WHERE run_id = ? AND employee_id IN ('emp-2', 'emp-3') "
            "ORDER BY employee_id", (run_id,)
        )
        assert len(tasks) == 2
        assert all(status == "failed" and "全部失败注入" in result for status, result in tasks), tasks
        events = await app.state.store.events_after(run_id, DEFAULT_GLOBAL_TENANT)
        snapshots = [
            event.data["team_run"]
            for event in events
            if event.type == "tool_result" and event.data.get("team_run")
        ]
        assert snapshots and snapshots[-1]["status"] == "failed"
        assert all(task["status"] == "failed" for task in snapshots[-1]["tasks"])
        assert not [event for event in events if event.type == "model_message"]
        finished = [event for event in events if event.type == "run_finished"]
        assert len(finished) == 1 and finished[0].data["status"] == "failed"
    await app.state.store.close()


@pytest.mark.asyncio
async def test_core_team_resume_confirms_waiting_task(tmp_path, monkeypatch):
    db = _database(tmp_path, monkeypatch)
    projects = ProjectStore(db)
    project = projects.create(name="Core 确认项目", employee_id="emp-1", owner_id="alice")
    session = projects.create_session(project["id"], "alice")
    executor = TenantKernelExecutor()
    runner = TeamRunner(db)
    runner.interrupt_employee = "emp-2"
    executor._runners["default"] = runner
    app = create_app(executor=executor, auth_secret="team-secret", heartbeat_seconds=0.02)

    async with _client(app) as client:
        created = await client.post(
            "/v1/runs", json=_core_request(project["id"], session["session_id"]),
        )
        run_id = created.json()["run_id"]
        for _ in range(100):
            status = (await client.get(f"/v1/runs/{run_id}")).json()
            if status["status"] == "waiting_approval":
                break
            await asyncio.sleep(0.02)
        assert status["status"] == "waiting_approval", status
        approval_id = status["approval_id"]
        assert approval_id.startswith("team-task:")
        resumed = await client.post(f"/v1/runs/{run_id}/resume", json={
            "approval_id": approval_id, "decision": "approved",
            "input": {"answer": "确认继续"},
        })
        assert resumed.status_code == 202, resumed.text
        for _ in range(100):
            final = (await client.get(f"/v1/runs/{run_id}")).json()
            if final["status"] in {"completed", "failed", "cancelled"}:
                break
            await asyncio.sleep(0.02)
        assert final["status"] == "completed", final
        assert runner.resume_calls == 1
        row = db.query("SELECT status FROM team_run WHERE id = ?", (run_id,))
        assert row and row[0][0] == "completed"
    await app.state.store.close()


@pytest.mark.asyncio
async def test_core_team_cancel_during_planning_prevents_specialist_start(tmp_path, monkeypatch):
    db = _database(tmp_path, monkeypatch)
    projects = ProjectStore(db)
    project = projects.create(name="Core 规划取消项目", employee_id="emp-1", owner_id="alice")
    session = projects.create_session(project["id"], "alice")
    executor = TenantKernelExecutor()
    runner = TeamRunner(db)
    executor._runners["default"] = runner
    app = create_app(executor=executor, auth_secret="team-secret", heartbeat_seconds=0.02)
    planning = asyncio.Event()
    release_planning = asyncio.Event()

    async def blocked_plan(*args, **kwargs):
        planning.set()
        await release_planning.wait()
        return [
            {"title": "任务一", "employee_id": "emp-2", "depends_on": []},
            {"title": "任务二", "employee_id": "emp-3", "depends_on": []},
        ], 0

    monkeypatch.setattr("cangqing_product.runtime.kernel.team.orchestrator.TeamOrchestrator._plan", blocked_plan)
    original_run = runner.run
    specialist_calls = []

    async def counting_run(employee_id, text, **kwargs):
        specialist_calls.append(employee_id)
        return await original_run(employee_id, text, **kwargs)

    runner.run = counting_run

    async with _client(app) as client:
        created = await client.post(
            "/v1/runs", json=_core_request(project["id"], session["session_id"], team={
                "supervisor_id": "emp-1", "specialist_ids": ["emp-2", "emp-3"],
            }),
        )
        run_id = created.json()["run_id"]
        await asyncio.wait_for(planning.wait(), timeout=2)
        cancelled = await client.post(f"/v1/runs/{run_id}/cancel", json={"reason": "stop"})
        assert cancelled.status_code == 200, cancelled.text
        release_planning.set()
        for _ in range(100):
            status = (await client.get(f"/v1/runs/{run_id}")).json()
            if status["status"] in {"cancelled", "failed", "completed"}:
                break
            await asyncio.sleep(0.02)
        assert status["status"] == "cancelled", status
        row = db.query("SELECT status FROM team_run WHERE id = ?", (run_id,))
        assert row and row[0][0] == "cancelled"
        assert specialist_calls == []
    await app.state.store.close()


@pytest.mark.asyncio
async def test_core_team_cancel_waiting_approval_marks_team_cancelled(tmp_path, monkeypatch):
    db = _database(tmp_path, monkeypatch)
    projects = ProjectStore(db)
    project = projects.create(name="Core 取消确认项目", employee_id="emp-1", owner_id="alice")
    session = projects.create_session(project["id"], "alice")
    executor = TenantKernelExecutor()
    runner = TeamRunner(db)
    runner.interrupt_employee = "emp-2"
    executor._runners["default"] = runner
    app = create_app(executor=executor, auth_secret="team-secret", heartbeat_seconds=0.02)

    async with _client(app) as client:
        created = await client.post(
            "/v1/runs", json=_core_request(project["id"], session["session_id"]),
        )
        run_id = created.json()["run_id"]
        for _ in range(100):
            status = (await client.get(f"/v1/runs/{run_id}")).json()
            if status["status"] == "waiting_approval":
                break
            await asyncio.sleep(0.02)
        assert status["status"] == "waiting_approval", status
        cancelled = await client.post(f"/v1/runs/{run_id}/cancel", json={"reason": "stop"})
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "cancelled"
        row = db.query("SELECT status FROM team_run WHERE id = ?", (run_id,))
        assert row and row[0][0] == "cancelled"
        task = db.query(
            "SELECT status FROM team_task WHERE run_id = ? AND status = 'waiting_confirmation'",
            (run_id,),
        )
        assert task == []
    await app.state.store.close()


@pytest.mark.asyncio
async def test_core_team_cancel_marks_same_run(tmp_path, monkeypatch):
    db = _database(tmp_path, monkeypatch)
    projects = ProjectStore(db)
    project = projects.create(name="Core 取消项目", employee_id="emp-1", owner_id="alice")
    session = projects.create_session(project["id"], "alice")
    executor = TenantKernelExecutor()
    runner = TeamRunner(db, block=True)
    executor._runners["default"] = runner
    app = create_app(executor=executor, auth_secret="team-secret", heartbeat_seconds=0.02)

    async with _client(app) as client:
        created = await client.post(
            "/v1/runs", json=_core_request(project["id"], session["session_id"]),
        )
        run_id = created.json()["run_id"]
        await asyncio.wait_for(runner.started.wait(), timeout=2)
        cancelled = await client.post(f"/v1/runs/{run_id}/cancel", json={"reason": "stop"})
        assert cancelled.status_code == 200, cancelled.text
        for _ in range(100):
            status = (await client.get(f"/v1/runs/{run_id}")).json()
            if status["status"] in {"cancelled", "failed", "completed"}:
                break
            await asyncio.sleep(0.02)
        assert status["status"] == "cancelled", status
        row = db.query("SELECT status FROM team_run WHERE id = ?", (run_id,))
        assert row and row[0][0] == "cancelled"
    await app.state.store.close()
