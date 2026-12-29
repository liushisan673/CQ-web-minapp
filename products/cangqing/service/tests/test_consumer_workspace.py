"""B2 · consumer_workspace_execution（migration 072）专项测试。

覆盖：迁移 schema 与默认项目唯一索引、默认项目懒创建与不可删、严格 owner
隔离、项目/会话/文件两阶段删除与回收站（恢复/到期清理）、Run 版本绑定、
历史回填。清理仅消费端数据、Core 表不变（T-14）。
"""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cangqing_product.consumer_workspace import (
    ensure_default_project,
    record_run_binding,
    run_due_cleanup_jobs,
)
from cangqing_product.runtime.kernel.projects.store import ProjectStore
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/b2.db")
    monkeypatch.setenv("CQ_RUNTIME_INPROCESS", "0")
    database = Database()
    database.init()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?)",
        ("emp-1", "测试员工", "pack-1", "1.0.0", "active", '{"name":"测试员工"}'),
    )
    yield database
    database.close()


@pytest.fixture
def client(db, tmp_path):
    from cangqing_product.consumer_workspace import create_consumer_workspace_router

    app = FastAPI()
    app.include_router(
        create_consumer_workspace_router(kernel_base_url="http://kernel.test")
    )

    def _client(user: str):
        return TestClient(app, headers={
            "x-cq-user": user, "x-cq-role": "member", "x-cq-tenant-id": "default",
        })

    return _client


def _core_counts(db) -> dict[str, int]:
    counts = {}
    for table in ("core_run", "core_run_event", "core_idempotency", "core_run_lease"):
        try:
            counts[table] = int(db.query(f"SELECT COUNT(*) FROM {table}")[0][0])
        except Exception:  # noqa: BLE001 - 表不存在时计 0
            counts[table] = 0
    return counts


def test_migration_072_schema_and_default_unique(db):
    assert db.schema_current() is True
    tables = db.table_names()
    for name in (
        "agent_version", "agent_snapshot_content", "agent_execution_snapshot",
        "agent_run_binding", "cleanup_job", "cleanup_job_step", "recycle_entry",
    ):
        assert name in tables
    # 默认项目部分唯一索引：同 owner 第二个 default 插入必须失败
    db.execute(
        "INSERT INTO project (id, name, employee_id, owner_id, workspace_dir, status, "
        "tenant_id, owner_user_id, project_kind) VALUES (?,?,?,?,?,?,?,?,?)",
        ("p-def-1", "默认", "emp-1", "alice", "projects/x", "active", "default",
         "alice", "default"),
    )
    with pytest.raises(Exception):
        db.execute(
            "INSERT INTO project (id, name, employee_id, owner_id, workspace_dir, status, "
            "tenant_id, owner_user_id, project_kind) VALUES (?,?,?,?,?,?,?,?,?)",
            ("p-def-2", "默认2", "emp-1", "alice", "projects/y", "active", "default",
             "alice", "default"),
        )


def test_default_project_lazy_and_undeletable(db, client):
    alice = client("alice")
    first = alice.get("/api/consumer/workspace/default-project").json()["project"]
    second = alice.get("/api/consumer/workspace/default-project").json()["project"]
    assert first["id"] == second["id"]
    assert first["is_default"] is True
    resp = alice.delete(f"/api/consumer/projects/{first['id']}")
    assert resp.status_code == 409
    assert resp.json()["code"] == "default_project_undeletable"
    # 其他用户不会看到 alice 的默认项目，且会懒创建自己的
    bob = client("bob")
    assert bob.get("/api/consumer/projects").json()["items"] == []
    bob_default = bob.get("/api/consumer/workspace/default-project").json()["project"]
    assert bob_default["id"] != first["id"]


def test_owner_isolation(db, client):
    alice = client("alice")
    project = alice.post(
        "/api/consumer/projects", json={"name": "阿利的项目", "description": ""}
    ).json()["project"]
    bob = client("bob")
    assert bob.get("/api/consumer/projects").json()["items"] == []
    assert bob.get(f"/api/consumer/projects/{project['id']}").status_code == 404
    assert bob.delete(f"/api/consumer/projects/{project['id']}").status_code == 404
    assert bob.get(
        f"/api/consumer/projects/{project['id']}/files"
    ).status_code == 404
    # alice 本人可见且 owner_user_id 已回填
    rows = db.query(
        "SELECT owner_user_id FROM project WHERE id = ?", (project["id"],)
    )
    assert rows and rows[0][0]  # owner_user_id 已写入（新建即回填）


def test_project_two_phase_delete_recycle_restore_purge(db, client, monkeypatch):
    monkeypatch.setenv("CQ_RECYCLE_RETENTION_DAYS", "30")
    alice = client("alice")
    project = alice.post("/api/consumer/projects", json={"name": "待删项目"}).json()["project"]
    pid = project["id"]
    store = ProjectStore(db, tenant_id="default")
    store.save_file(pid, "报告.md", "# hello".encode("utf-8"), "text/markdown")
    # 会话（供删除级联与清理验证）
    db.execute(
        "INSERT INTO session (id, employee_id, channel, chat_id, user_id, project_id, "
        "created_at, updated_at, tenant_id) VALUES (?,?,?,?,?,?,?,?,?)",
        ("sess-1", "emp-1", "web", "c1", "alice", pid,
         "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00", "default"),
    )
    db.execute(
        "INSERT INTO session_message (id, session_id, role, content, created_at, tenant_id) "
        "VALUES (?,?,?,?,?,?)",
        ("m-1", "sess-1", "user", "hi", "2026-01-01T00:00:00+00:00", "default"),
    )
    core_before = _core_counts(db)

    resp = alice.delete(f"/api/consumer/projects/{pid}")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["detail"] == "已移入回收站"
    assert db.query("SELECT status FROM project WHERE id = ?", (pid,))[0][0] == "trashed"
    # 列表不再可见；404 不泄露存在性
    assert alice.get(f"/api/consumer/projects/{pid}").status_code == 404
    assert all(item["id"] != pid for item in alice.get("/api/consumer/projects").json()["items"])
    # 回收站可见，含剩余保留时间
    trash = alice.get("/api/consumer/trash").json()["items"]
    assert any(item["ref_id"] == pid and item["entry_type"] == "project" for item in trash)
    assert trash[0]["remaining_seconds"] > 0

    # 恢复 → 状态回到 active，会话/文件可见
    entry_id = next(item["id"] for item in trash if item["ref_id"] == pid)
    assert alice.post(f"/api/consumer/trash/{entry_id}/restore").status_code == 200
    assert db.query("SELECT status FROM project WHERE id = ?", (pid,))[0][0] == "active"
    assert alice.get(f"/api/consumer/projects/{pid}").status_code == 200

    # 再次删除并到期清理
    resp = alice.delete(f"/api/consumer/projects/{pid}")
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]
    db.execute("UPDATE cleanup_job SET run_at = '2020-01-01T00:00:00+00:00' WHERE id = ?",
               (job_id,))
    processed = run_due_cleanup_jobs("default", db=db)
    assert job_id in processed
    assert db.query("SELECT COUNT(*) FROM project WHERE id = ?", (pid,))[0][0] == 0
    assert db.query("SELECT COUNT(*) FROM session WHERE id = 'sess-1'")[0][0] == 0
    assert db.query("SELECT COUNT(*) FROM session_message WHERE id = 'm-1'")[0][0] == 0
    assert db.query(
        "SELECT COUNT(*) FROM project_file WHERE project_id = ?", (pid,)
    )[0][0] == 0
    assert db.query(
        "SELECT status FROM cleanup_job WHERE id = ?", (job_id,)
    )[0][0] == "succeeded"
    assert db.query(
        "SELECT COUNT(*) FROM recycle_entry WHERE ref_id = ? AND restored_at IS NULL",
        (pid,),
    )[0][0] == 0
    # T-14：Core 表前后不变
    assert _core_counts(db) == core_before


def test_session_and_file_recycle(db, client):
    alice = client("alice")
    project = alice.post("/api/consumer/projects", json={"name": "文件项目"}).json()["project"]
    pid = project["id"]
    store = ProjectStore(db, tenant_id="default")
    saved = store.save_file(pid, "资料/说明.md", "内容".encode("utf-8"), "text/markdown")
    file_id = str(saved.get("file_id") or "")
    db.execute(
        "INSERT INTO session (id, employee_id, channel, chat_id, user_id, project_id, "
        "created_at, updated_at, tenant_id) VALUES (?,?,?,?,?,?,?,?,?)",
        ("sess-2", "emp-1", "web", "c2", "alice", pid,
         "2026-01-02T00:00:00+00:00", "2026-01-02T00:00:00+00:00", "default"),
    )

    # 会话入回收站并恢复
    resp = alice.delete("/api/consumer/sessions/sess-2")
    assert resp.status_code == 200
    assert alice.get(f"/api/consumer/projects/{pid}/sessions").json()["items"] == []
    trash = {item["ref_id"]: item for item in alice.get("/api/consumer/trash").json()["items"]}
    assert alice.post(f"/api/consumer/trash/{trash['sess-2']['id']}/restore").status_code == 200
    assert len(alice.get(f"/api/consumer/projects/{pid}/sessions").json()["items"]) == 1

    # 文件入回收站并恢复
    resp = alice.delete(
        f"/api/consumer/projects/{pid}/files", params={"file_id": file_id}
    )
    assert resp.status_code == 200
    assert alice.get(f"/api/consumer/projects/{pid}/files").json()["items"] == []
    trash = {item["ref_id"]: item for item in alice.get("/api/consumer/trash").json()["items"]
             if item["entry_type"] == "file"}
    assert alice.post(f"/api/consumer/trash/{trash[file_id]['id']}/restore").status_code == 200
    assert len(alice.get(f"/api/consumer/projects/{pid}/files").json()["items"]) == 1

    # 文件到期清理：磁盘文件与版本行删除（T-14 不触 Core）
    core_before = _core_counts(db)
    resp = alice.delete(f"/api/consumer/projects/{pid}/files", params={"path": "资料/说明.md"})
    assert resp.status_code == 200
    entries = db.query(
        "SELECT id, purge_at FROM recycle_entry WHERE entry_type = 'file' AND ref_id = ?",
        (file_id,),
    )
    assert entries
    # 找到对应 file_purge 任务并置为到期
    job_rows = db.query(
        "SELECT id FROM cleanup_job WHERE job_type = 'file_purge' AND biz_key LIKE ?",
        (f"%{file_id}%",),
    )
    assert job_rows
    db.execute(
        "UPDATE cleanup_job SET run_at = '2020-01-01T00:00:00+00:00' WHERE id = ?",
        (str(job_rows[0][0]),),
    )
    processed = run_due_cleanup_jobs("default", db=db)
    assert str(job_rows[0][0]) in processed
    assert db.query(
        "SELECT COUNT(*) FROM project_file_version WHERE file_id = ?", (file_id,)
    )[0][0] == 0
    assert db.query(
        "SELECT COUNT(*) FROM recycle_entry WHERE ref_id = ? AND restored_at IS NULL",
        (file_id,),
    )[0][0] == 0
    assert _core_counts(db) == core_before


def test_record_run_binding_idempotent(db):
    db.execute(
        "INSERT INTO project (id, name, employee_id, owner_id, workspace_dir, status, "
        "tenant_id, owner_user_id, project_kind) VALUES (?,?,?,?,?,?,?,?,?)",
        ("p-bind", "绑定", "emp-1", "alice", "projects/bind", "active", "default",
         "u-alice", "standard"),
    )
    db.execute(
        "INSERT INTO session (id, employee_id, channel, chat_id, user_id, project_id, "
        "created_at, updated_at, tenant_id) VALUES (?,?,?,?,?,?,?,?,?)",
        ("sess-b", "emp-1", "web", "c3", "alice", "p-bind",
         "2026-01-03T00:00:00+00:00", "2026-01-03T00:00:00+00:00", "default"),
    )
    for _ in range(2):
        record_run_binding(
            "default", run_id="run-1", user_id="u-alice", session_id="sess-b",
            project_id="p-bind", employee_id="emp-1", client_type="web",
        )
    bindings = db.query(
        "SELECT run_id, user_id, agent_version_id, client_type FROM agent_run_binding "
        "WHERE tenant_id = ? AND run_id = ?",
        ("default", "run-1"),
    )
    assert len(bindings) == 1
    assert bindings[0][1] == "u-alice"
    assert bindings[0][3] == "web"
    versions = db.query(
        "SELECT employee_id, version_no, snapshot_hash FROM agent_version "
        "WHERE tenant_id = ? AND employee_id = 'emp-1'",
        ("default",),
    )
    assert len(versions) == 1 and int(versions[0][1]) == 1
    assert db.query(
        "SELECT agent_version_id FROM session WHERE id = 'sess-b'"
    )[0][0] == bindings[0][2]
    snapshots = db.query("SELECT COUNT(*) FROM agent_execution_snapshot WHERE run_id = 'run-1'")
    assert int(snapshots[0][0]) == 1


def test_backfill_owner_and_run_id(db):
    from cangqing_product.consumer_workspace_backfill import (
        backfill_message_run_id,
        backfill_owner_user_id,
    )

    db.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, user_id, created_at, "
        "updated_at) VALUES (?,?,?,?,?,?)",
        ("default", "carol", "x", "u-carol", "2026-01-01T00:00:00+00:00",
         "2026-01-01T00:00:00+00:00"),
    )
    db.execute(
        "INSERT INTO project (id, name, employee_id, owner_id, workspace_dir, status, "
        "tenant_id, owner_user_id, project_kind) VALUES (?,?,?,?,?,?,?,?,?)",
        ("p-old", "历史项目", "emp-1", "carol", "projects/old", "active", "default",
         "", "standard"),
    )
    db.execute(
        "INSERT INTO session (id, employee_id, channel, chat_id, user_id, project_id, "
        "created_at, updated_at, tenant_id) VALUES (?,?,?,?,?,?,?,?,?)",
        ("sess-old", "emp-1", "web", "c4", "carol", "p-old",
         "2026-01-04T00:00:00+00:00", "2026-01-04T00:00:00+00:00", "default"),
    )
    db.execute(
        "INSERT INTO session_message (id, session_id, role, content, created_at, "
        "tenant_id, meta) VALUES (?,?,?,?,?,?,?)",
        ("m-old", "sess-old", "user", "hi", "2026-01-04T00:00:00+00:00", "default",
         json.dumps({"run_id": "run-old"})),
    )
    dry = backfill_owner_user_id(db, "default", 100, apply=False)
    assert dry["project_resolved"] == 1
    assert db.query(
        "SELECT owner_user_id FROM project WHERE id = 'p-old'"
    )[0][0] == ""
    backfill_owner_user_id(db, "default", 100, apply=True)
    backfill_message_run_id(db, "default", 100, apply=True)
    assert db.query("SELECT owner_user_id FROM project WHERE id = 'p-old'")[0][0] == "u-carol"
    assert db.query(
        "SELECT owner_user_id FROM session WHERE id = 'sess-old'"
    )[0][0] == "u-carol"
    assert db.query("SELECT run_id FROM session_message WHERE id = 'm-old'")[0][0] == "run-old"
