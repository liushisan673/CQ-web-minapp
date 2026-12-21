"""定时任务：cron 计算、仓储领取、执行循环与 API（docs/39）。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.scheduler import (
    CronError,
    ScheduleError,
    ScheduleStore,
    describe_cron,
    next_run,
    parse_cron,
)
from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.services.scheduler_runtime import SchedulerService
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/scheduler.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    database = Database()
    database.init()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?)",
        ("emp-1", "默认员工", "pack-1", "1.0.0", "active", "{}"),
    )
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?)",
        ("emp-2", "指定员工", "pack-1", "1.0.0", "active", "{}"),
    )
    project = ProjectStore(database).create(
        name="定时项目", employee_id="emp-1", owner_id="admin"
    )
    return database, project


# ------------------------------------------------------------------ cron
def test_cron_parse_and_next_run():
    spec = parse_cron("*/15 9-10 * * 1-5")
    assert 0 in spec.minutes and 15 in spec.minutes and 30 in spec.minutes
    after = datetime(2026, 12, 3, 0, 5, tzinfo=timezone.utc)  # 周四 08:05 北京
    upcoming = next_run("0 9 * * *", after, "Asia/Shanghai")
    assert upcoming is not None
    assert upcoming.astimezone(timezone.utc) == datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc)

    weekly = next_run("0 9 * * 1", after, "Asia/Shanghai")
    assert weekly is not None
    assert weekly.isoweekday() == 1


def test_cron_rejects_invalid_and_describes():
    with pytest.raises(CronError):
        parse_cron("0 9 * *")  # 少字段
    with pytest.raises(CronError):
        parse_cron("99 9 * * *")
    with pytest.raises(CronError):
        parse_cron("*/0 * * * *")
    assert describe_cron("0 9 * * *") == "每天 09:00"
    assert describe_cron("0 * * * *") == "每小时整点" or describe_cron("0 * * * *") == "每小时 1 小时"
    assert describe_cron("*/15 * * * *") == "每 15 分钟"


# ------------------------------------------------------------------ 仓储
def test_schedule_store_crud_due_and_claim(db):
    database, project = db
    store = ScheduleStore(database)
    item = store.create(
        name="每日汇总", project_id=project["id"], prompt="汇总项目文件",
        cron="0 9 * * *", created_by="admin",
    )
    assert item["enabled"] is True
    assert item["cron_text"] == "每天 09:00"
    assert item["next_run_at"]

    updated = store.update(item["id"], enabled=False)
    assert updated["enabled"] is False
    assert store.due("2099-01-01T00:00:00+00:00") == []

    database.execute(
        "UPDATE schedule SET next_run_at = ?, enabled = 1 WHERE id = ?",
        ("2020-01-01T00:00:00+00:00", item["id"]),
    )
    due = store.due("2026-01-01T00:00:00+00:00")
    assert [row["id"] for row in due] == [item["id"]]
    assert store.claim(item["id"], due[0]["next_run_at"], "2027-01-01T00:00:00+00:00") is True
    assert store.claim(item["id"], due[0]["next_run_at"], "2027-01-01T00:00:00+00:00") is False

    run_id = store.start_run(item["id"], "session-x")
    store.finish_run(run_id, "ok")
    assert store.runs(item["id"])[0]["status"] == "ok"
    assert store.delete(item["id"]) is True
    assert store.get(item["id"]) is None


def test_schedule_store_validates_input(db):
    database, project = db
    store = ScheduleStore(database)
    with pytest.raises(ScheduleError):
        store.create(name="", project_id=project["id"], prompt="x", cron="0 9 * * *")
    with pytest.raises(ScheduleError):
        store.create(name="x", project_id="no-such", prompt="x", cron="0 9 * * *")
    with pytest.raises(ScheduleError):
        store.create(name="x", project_id=project["id"], prompt="x", cron="bad cron")
    with pytest.raises(ScheduleError):
        store.create(name="x", project_id=project["id"], prompt="x",
                     cron="0 9 * * *", employee_id="no-such")


# ---------------------------------------------------------------- 执行循环
def test_scheduler_tick_skips_archived_project(db):
    database, project = db
    store = ScheduleStore(database)
    item = store.create(
        name="归档跳过", project_id=project["id"], prompt="不应执行",
        cron="0 9 * * *", created_by="admin",
    )
    database.execute(
        "UPDATE schedule SET next_run_at = ? WHERE id = ?",
        ("2020-01-01T00:00:00+00:00", item["id"]),
    )
    ProjectStore(database).update(project["id"], status="archived")
    # 模拟 claim 与归档并发：执行器领取时任务仍 enabled，进入 _execute 后才看到归档。
    database.execute("UPDATE schedule SET enabled = 1 WHERE id = ?", (item["id"],))
    service = SchedulerService(database, owner="archived-owner")

    executed = asyncio.run(service.tick(datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc)))

    assert executed[0]["status"] == "error"
    assert executed[0]["error"] == "项目已归档"
    stored = store.get(item["id"])
    assert not stored["enabled"]
    assert stored["last_status"] == "error"
    assert stored["last_error"] == "项目已归档"
    run = store.runs(item["id"])[0]
    assert run["status"] == "error" and run["error"] == "项目已归档"
    assert run["session_id"] is None
    assert ProjectStore(database).list_sessions(project["id"]) == []


def test_scheduler_tick_runs_and_records(db, monkeypatch):
    database, project = db
    store = ScheduleStore(database)
    item = store.create(
        name="每日汇总", project_id=project["id"], prompt="汇总项目文件",
        cron="0 9 * * *", created_by="admin",
    )
    database.execute(
        "UPDATE schedule SET next_run_at = ? WHERE id = ?",
        ("2020-01-01T00:00:00+00:00", item["id"]),
    )
    service = SchedulerService(database, owner="test-owner")

    async def fake_deliver(schedule, employee_id, session_id):
        assert employee_id == "emp-1"
        return SimpleNamespace(final_text="汇总完成")

    monkeypatch.setattr(service, "_deliver", fake_deliver)
    executed = asyncio.run(service.tick(datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc)))

    assert executed[0]["status"] == "ok"
    stored = store.get(item["id"])
    assert stored["last_status"] == "ok"
    assert stored["next_run_at"] > "2026-01-01"
    assert stored["session_id"]
    messages = ProjectStore(database).messages(stored["session_id"])
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["content"] == "汇总完成"
    assert store.runs(item["id"])[0]["status"] == "ok"
    # 第二次 tick 不会重复执行（next_run_at 已推到未来）
    assert asyncio.run(service.tick(datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc))) == []


def test_scheduler_tick_records_failure(db, monkeypatch):
    database, project = db
    store = ScheduleStore(database)
    item = store.create(
        name="失败任务", project_id=project["id"], prompt="x",
        cron="0 9 * * *", created_by="admin",
    )
    database.execute(
        "UPDATE schedule SET next_run_at = ? WHERE id = ?",
        ("2020-01-01T00:00:00+00:00", item["id"]),
    )
    service = SchedulerService(database, owner="fail-owner")

    async def boom(schedule, employee_id, session_id):
        raise RuntimeError("模型不可用")

    monkeypatch.setattr(service, "_deliver", boom)
    executed = asyncio.run(service.tick(datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc)))

    assert executed[0]["status"] == "error"
    stored = store.get(item["id"])
    assert stored["last_status"] == "error"
    assert "模型不可用" in stored["last_error"]
    assert store.runs(item["id"])[0]["status"] == "error"


@pytest.mark.parametrize(("run_result", "expected_error"), [
    (SimpleNamespace(status="interrupted", final_text=None), "人工确认"),
    (SimpleNamespace(status="completed", final_text=""), "未返回文本"),
])
def test_scheduler_does_not_mark_incomplete_execution_ok(db, monkeypatch, run_result, expected_error):
    database, project = db
    store = ScheduleStore(database)
    item = store.create(
        name="未完成执行", project_id=project["id"], prompt="x",
        cron="0 9 * * *", created_by="admin",
    )
    database.execute(
        "UPDATE schedule SET next_run_at = ? WHERE id = ?",
        ("2020-01-01T00:00:00+00:00", item["id"]),
    )
    service = SchedulerService(database, owner="incomplete-owner")

    async def incomplete(schedule, employee_id, session_id):
        return run_result

    monkeypatch.setattr(service, "_deliver", incomplete)
    executed = asyncio.run(service.tick(datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc)))

    assert executed[0]["status"] == "error"
    assert expected_error in executed[0]["error"]
    stored = store.get(item["id"])
    assert stored["last_status"] == "error"
    assert expected_error in stored["last_error"]
    assert store.runs(item["id"])[0]["status"] == "error"
    messages = ProjectStore(database).messages(stored["session_id"])
    assert [m["role"] for m in messages] == ["user"]


def test_scheduler_lease_is_exclusive(db):
    database, _project = db
    store = ScheduleStore(database)
    assert store.acquire_lease("a", 60) is True
    assert store.acquire_lease("b", 60) is False
    assert store.acquire_lease("a", 60) is True
    store.release_lease("a")
    assert store.acquire_lease("b", 60) is True


# -------------------------------------------------------------------- API
def test_schedule_api_crud_and_run(db):
    _database, project = db
    client = TestClient(build_component_app("kernel"))
    created = client.post("/schedules", json={
        "name": "每日汇总", "project_id": project["id"], "prompt": "汇总项目文件",
        "cron": "0 9 * * *", "timezone": "Asia/Shanghai",
    })
    assert created.status_code == 200, created.text
    item = created.json()["schedule"]
    assert item["project_name"] == "定时项目"
    assert item["employee_name"] == "默认员工"

    listed = client.get("/schedules")
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 1

    patched = client.patch(f"/schedules/{item['id']}", json={"enabled": False})
    assert patched.status_code == 200
    assert patched.json()["schedule"]["enabled"] is False

    ran = client.post(f"/schedules/{item['id']}/run")
    assert ran.status_code == 200
    assert ran.json()["schedule"]["enabled"] is True

    runs = client.get(f"/schedules/{item['id']}/runs")
    assert runs.status_code == 200
    assert runs.json()["items"] == []

    deleted = client.delete(f"/schedules/{item['id']}")
    assert deleted.status_code == 200
    assert client.get("/schedules").json()["items"] == []


def test_schedule_api_and_runtime_isolate_tenants(tmp_path, monkeypatch):
    """同 ID 项目/员工与同名任务不能跨租户读写、触发或写会话。"""
    from cangqing_product.runtime.storage.tenant import tenant_scope

    root = tmp_path
    shared_url = f"sqlite:///{root / 'tenant-schedule.db'}"
    monkeypatch.setenv("CQ_DB_URL", shared_url)
    monkeypatch.setenv("CQ_TRUST_TENANT_HEADER", "1")
    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    with tenant_scope("default"):
        shared = Database(shared_url)
        shared.init()
        handles = {
            tenant: Database(shared.url, tenant_id=tenant)
            for tenant in ("tenant-a", "tenant-b")
        }
        projects = {}
        for tenant, marker in (("tenant-a", "A"), ("tenant-b", "B")):
            db = handles[tenant]
            db.execute(
                "INSERT INTO employee (id, name, pack_id, pack_version, status, config, tenant_id) "
                "VALUES ('emp-1', ?, 'pack-1', '1.0.0', 'active', '{}', ?)",
                (f"员工 {marker}", tenant),
            )
            with tenant_scope(tenant):
                projects[tenant] = ProjectStore(
                    db, data_root=root / tenant, tenant_id=tenant,
                ).create(name="同名项目", employee_id="emp-1", owner_id="admin")

        client = TestClient(build_component_app("kernel"))
        created = {}
        headers = {
            "tenant-a": {"x-cq-user": "admin", "x-cq-role": "admin", "x-cq-tenant-id": "tenant-a"},
            "tenant-b": {"x-cq-user": "admin", "x-cq-role": "admin", "x-cq-tenant-id": "tenant-b"},
        }
        for tenant in ("tenant-a", "tenant-b"):
            response = client.post("/schedules", headers=headers[tenant], json={
                "name": "同名任务", "project_id": projects[tenant]["id"],
                "prompt": f"{tenant} 专属提示词", "cron": "0 9 * * *",
            })
            assert response.status_code == 200, response.text
            created[tenant] = response.json()["schedule"]
            assert created[tenant]["tenant_id"] == tenant

        aid = created["tenant-a"]["id"]
        bid = created["tenant-b"]["id"]
        listed_b = client.get("/schedules", headers=headers["tenant-b"]).json()["items"]
        assert [item["id"] for item in listed_b] == [bid]
        for method, path, kwargs in (
            ("patch", f"/schedules/{aid}", {"json": {"enabled": False}}),
            ("delete", f"/schedules/{aid}", {}),
            ("post", f"/schedules/{aid}/run", {}),
            ("get", f"/schedules/{aid}/runs", {}),
        ):
            response = getattr(client, method)(path, headers=headers["tenant-b"], **kwargs)
            assert response.status_code == 404, (method, path, response.status_code, response.text)
        assert ScheduleStore(handles["tenant-a"]).get(aid) is not None

        # 后台全局扫描两个租户，但每次执行使用所属租户的 store/projects。
        for tenant in ("tenant-a", "tenant-b"):
            handles[tenant].execute(
                "UPDATE schedule SET next_run_at = '2020-01-01T00:00:00+00:00' WHERE id = ?",
                (created[tenant]["id"],),
            )
        service = SchedulerService(shared, owner="tenant-tick")
        delivered = []

        async def fake_deliver(item, employee_id, session_id):
            delivered.append((item["tenant_id"], employee_id, session_id))
            return SimpleNamespace(final_text=f"{item['tenant_id']} 完成")

        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(service, "_deliver", fake_deliver)
        try:
            executed = asyncio.run(service.tick(datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc)))
        finally:
            monkeypatch.undo()
        assert {(item["schedule_id"], item["status"]) for item in executed} == {
            (aid, "ok"), (bid, "ok"),
        }
        assert {item[0] for item in delivered} == {"tenant-a", "tenant-b"}
        for tenant, schedule_id in (("tenant-a", aid), ("tenant-b", bid)):
            store = ScheduleStore(handles[tenant])
            item = store.get(schedule_id)
            assert item["last_status"] == "ok"
            assert len(store.runs(schedule_id)) == 1
            messages = ProjectStore(
                handles[tenant], data_root=root / tenant, tenant_id=tenant,
            ).messages(item["session_id"])
            assert [message["content"] for message in messages] == [
                f"{tenant} 专属提示词", f"{tenant} 完成",
            ]
            # 另一个租户不能通过裸 session 查询看到这些消息。
            other = "tenant-b" if tenant == "tenant-a" else "tenant-a"
            assert ProjectStore(handles[other]).messages(item["session_id"]) == []


def test_schedule_api_rejects_bad_cron(db):
    _database, project = db
    client = TestClient(build_component_app("kernel"))
    resp = client.post("/schedules", json={
        "name": "坏任务", "project_id": project["id"], "prompt": "x",
        "cron": "99 99 * * *",
    })
    assert resp.status_code == 400
