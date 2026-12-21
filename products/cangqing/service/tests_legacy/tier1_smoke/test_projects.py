"""项目制/服务器工作区回归（M2 产品能力）。"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.kernel.projects import ProjectError, ProjectStore
from cangqing_product.runtime.kernel.skills import SkillStore
from cangqing_product.runtime.kernel.skills.generator import SkillGenerator
from cangqing_product.runtime.kernel.skills.importer import import_skills
from cangqing_product.runtime.kernel.team import TeamOrchestrator
from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/projects.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    database = Database()
    database.init()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) VALUES (?,?,?,?,?,?)",
        ("emp-1", "测试员工", "pack-1", "1.0.0", "active", "{}"),
    )
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) VALUES (?,?,?,?,?,?)",
        ("emp-2", "复核员工", "pack-1", "1.0.0", "active", "{}"),
    )
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) VALUES (?,?,?,?,?,?)",
        ("emp-3", "汇总员工", "pack-1", "1.0.0", "active", "{}"),
    )
    return database


def test_project_and_session_pin_rename_delete(db):
    store = ProjectStore(db)
    first = store.create(name="项目A", employee_id="emp-1", owner_id="admin")
    second = store.create(name="项目B", employee_id="emp-1", owner_id="admin")

    # 置顶项目排在未置顶之前；取消置顶后恢复普通排序。
    store.update(first["id"], pinned=True)
    assert store.list()[0]["id"] == first["id"]
    assert store.get(first["id"])["pinned_at"]
    store.update(first["id"], pinned=False)
    assert not store.get(first["id"])["pinned_at"]

    session = store.create_session(second["id"], "admin")
    store.append_message(session["session_id"], "user", "原始标题")
    updated = store.update_session(session["session_id"], title="自定义标题", pinned=True)
    assert updated and updated["title"] == "自定义标题"
    listed = store.list_sessions(second["id"])[0]
    assert listed["title"] == "自定义标题" and listed["pinned_at"]

    assert store.delete_session(session["session_id"]) is True
    assert store.list_sessions(second["id"]) == []


def test_project_store_session_files_and_messages(db, monkeypatch):
    monkeypatch.setenv("CQ_PROJECT_QUOTA_MB", "1")
    store = ProjectStore(db)
    project = store.create(name="客户合同", employee_id="emp-1", owner_id="admin")
    assert project["workspace_dir"].startswith("projects/")
    assert (store.root / project["id"]).is_dir()

    session = store.create_session(project["id"], "admin")
    store.append_message(session["session_id"], "user", "你好")
    store.append_message(session["session_id"], "assistant", "您好")
    assert [m["role"] for m in store.messages(session["session_id"])] == ["user", "assistant"]
    assert store.list_sessions(project["id"])[0]["title"] == "你好"

    saved = store.save_file(project["id"], "合同/付款.md", "付款期限30天".encode(), "text/markdown")
    assert saved["path"] == "合同/付款.md"
    store.save_file(project["id"], "合同/付款.md", "付款期限60天".encode(), "text/markdown")
    versions = store.list_versions(project["id"], "合同/付款.md")
    assert len(versions) == 1
    assert store.version_path(project["id"], versions[0]["id"]).is_file()
    assert store.read_text(project["id"], "合同/付款.md")["text"] == "付款期限60天"
    assert store.list_files(project["id"])[0]["path"] == "合同/付款.md"
    assert store.zip_path(project["id"]).is_file()

    monkeypatch.setenv("CQ_PROJECT_QUOTA_MB", "0")
    with pytest.raises(ProjectError):
        store.save_file(project["id"], "超配额.txt", b"x")
    monkeypatch.setenv("CQ_PROJECT_QUOTA_MB", "1")

    from io import BytesIO

    from docx import Document

    doc = Document()
    doc.add_paragraph("合同付款条款：验收后 30 天付款。")
    buffer = BytesIO()
    doc.save(buffer)
    store.save_file(project["id"], "合同/付款条款.docx", buffer.getvalue())
    extracted = store.extract_text(project["id"], "合同/付款条款.docx")
    assert "验收后 30 天付款" in extracted["text"]
    assert extracted["truncated"] is False

    # 分段读取：默认全量不变，显式 max_chars 时按字符切片并给出续读 offset
    full = extracted["text"]
    part = store.extract_text(project["id"], "合同/付款条款.docx", max_chars=5)
    assert part["truncated"] is True
    assert part["text"].startswith(full[:5])
    assert part["next_offset"] == 5
    tail = store.extract_text(project["id"], "合同/付款条款.docx", max_chars=5, offset=5)
    assert tail["offset"] == 5
    assert tail["text"].startswith(full[5:10])


def test_project_session_branch_copies_messages(db):
    store = ProjectStore(db)
    project = store.create(name="分支项目", employee_id="emp-1", owner_id="admin")
    session = store.create_session(project["id"], "admin")
    store.append_message(session["session_id"], "user", "第一问")
    store.append_message(session["session_id"], "assistant", "第一答")

    branch = store.branch_session(session["session_id"], "admin")
    assert branch["session_id"] != session["session_id"]
    assert branch["project_id"] == project["id"]
    assert branch["employee_id"] == "emp-1"
    assert [(m["role"], m["content"]) for m in store.messages(branch["session_id"])] == [
        ("user", "第一问"),
        ("assistant", "第一答"),
    ]

    # 分支后追加不污染原会话
    store.append_message(branch["session_id"], "user", "分支追问")
    assert len(store.messages(session["session_id"])) == 2
    assert store.delete_session(branch["session_id"]) is True
    assert store.messages(branch["session_id"]) == []

    with pytest.raises(ProjectError):
        store.branch_session("no-such-session", "admin")


def test_project_session_branch_can_cut_at_message(db):
    store = ProjectStore(db)
    project = store.create(name="分支截断项目", employee_id="emp-1", owner_id="admin")
    session = store.create_session(project["id"], "admin")
    store.append_message(session["session_id"], "user", "第一问")
    store.append_message(session["session_id"], "assistant", "第一答")
    store.append_message(session["session_id"], "user", "第二问")
    store.append_message(session["session_id"], "assistant", "第二答")

    branch = store.branch_session(session["session_id"], "admin", up_to_index=1)
    assert branch["message_count"] == 2
    assert [(m["role"], m["content"]) for m in store.messages(branch["session_id"])] == [
        ("user", "第一问"),
        ("assistant", "第一答"),
    ]


def test_project_session_truncate_messages(db):
    store = ProjectStore(db)
    project = store.create(name="回退项目", employee_id="emp-1", owner_id="admin")
    session = store.create_session(project["id"], "admin")
    sid = session["session_id"]
    store.append_message(sid, "user", "第一问")
    store.append_message(sid, "assistant", "第一答")
    store.append_message(sid, "user", "第二问")
    store.append_message(sid, "assistant", "第二答")

    result = store.truncate_messages(sid, 2)
    assert result == {"removed": 2, "kept": 2}
    assert [(m["role"], m["content"]) for m in store.messages(sid)] == [
        ("user", "第一问"),
        ("assistant", "第一答"),
    ]
    # 超过现有条数时为空操作
    assert store.truncate_messages(sid, 10) == {"removed": 0, "kept": 2}
    with pytest.raises(ProjectError):
        store.truncate_messages(sid, -1)


def test_team_http_cancel_acl_and_project_scoped_run(db, monkeypatch):
    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    client = TestClient(build_component_app("kernel"))
    owner = {"x-cq-user": "alice", "x-cq-role": "member"}
    viewer = {"x-cq-user": "bob", "x-cq-role": "member"}
    store = ProjectStore(db)
    project = store.create(name="团队权限项目", employee_id="emp-1", owner_id="alice")
    other = store.create(name="另一个项目", employee_id="emp-1", owner_id="alice")
    store.add_member(project["id"], "bob", "viewer")
    run = TeamOrchestrator(db, enable_planner=False).create_run(
        project_id=project["id"], user_text="停止我", supervisor_id="emp-1",
        specialist_ids=["emp-2", "emp-3"], user_id="alice",
        task_specs=[
            {"title": "A", "employee_id": "emp-2", "depends_on": []},
            {"title": "B", "employee_id": "emp-3", "depends_on": []},
        ],
    )
    path = f"/projects/{project['id']}/team/runs/{run['id']}/cancel"
    assert client.post(path, headers=viewer).status_code == 403
    assert client.post(
        f"/projects/{other['id']}/team/runs/{run['id']}/cancel", headers=owner
    ).status_code == 404
    cancelled = client.post(path, headers=owner)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["run"]["status"] == "cancelled"


def test_team_http_retry_acl_and_reuses_run_configuration(db, monkeypatch):
    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    client = TestClient(build_component_app("kernel"))
    owner = {"x-cq-user": "alice", "x-cq-role": "member"}
    viewer = {"x-cq-user": "bob", "x-cq-role": "member"}
    store = ProjectStore(db)
    project = store.create(name="团队重试项目", employee_id="emp-1", owner_id="alice")
    other = store.create(name="另一个项目", employee_id="emp-1", owner_id="alice")
    store.add_member(project["id"], "bob", "viewer")
    session = store.create_session(project["id"], "alice")
    orchestrator = TeamOrchestrator(db, enable_planner=False)
    run = orchestrator.create_run(
        project_id=project["id"], user_text="重试原始任务", supervisor_id="emp-1",
        specialist_ids=["emp-2", "emp-3"], user_id="alice",
        task_specs=[
            {"title": "A", "employee_id": "emp-2", "depends_on": []},
            {"title": "B", "employee_id": "emp-3", "depends_on": []},
        ],
        budget_tokens=12345, max_parallel=1, session_id=session["session_id"],
        record_user=True,
    )
    path = f"/projects/{project['id']}/team/runs/{run['id']}/retry"
    assert client.post(path, headers=viewer).status_code == 403
    assert client.post(
        f"/projects/{other['id']}/team/runs/{run['id']}/retry", headers=owner
    ).status_code == 404

    async def completed_execute(project_id, retry_run, user_id):
        return retry_run

    import cangqing_product.runtime.kernel.team as team_package
    orchestrator._execute = completed_execute
    monkeypatch.setattr(team_package, "TeamOrchestrator", lambda *a, **kw: orchestrator)
    response = client.post(path, headers=owner)
    assert response.status_code == 200, response.text
    retried = response.json()["run"]
    assert retried["id"] != run["id"]
    assert retried["user_text"] == "重试原始任务"
    assert retried["supervisor_id"] == "emp-1"
    assert retried["specialist_ids"] == ["emp-2", "emp-3"]
    assert retried["budget_tokens"] == 12345
    assert retried["max_parallel"] == 1
    assert retried["session_id"] == session["session_id"]
    messages = store.messages(session["session_id"])
    assert [message["content"] for message in messages].count("重试原始任务") == 1


def test_team_http_confirm_resumes_waiting_task(db, monkeypatch):
    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    client = TestClient(build_component_app("kernel"))
    owner = {"x-cq-user": "alice", "x-cq-role": "member"}
    store = ProjectStore(db)
    project = store.create(name="团队确认项目", employee_id="emp-1", owner_id="alice")
    orchestrator = TeamOrchestrator(db, enable_planner=False)
    run = orchestrator.create_run(
        project_id=project["id"], user_text="需要确认", supervisor_id="emp-1",
        specialist_ids=["emp-2", "emp-3"], user_id="alice",
        task_specs=[
            {"title": "A", "employee_id": "emp-2", "depends_on": []},
            {"title": "B", "employee_id": "emp-3", "depends_on": []},
        ],
    )
    task = run["tasks"][0]
    session = store.create_session(project["id"], "alice")
    db.execute(
        "UPDATE team_task SET status='waiting_confirmation', session_id=? WHERE id=?",
        (session["session_id"], task["id"]),
    )

    class ResumedRunner:
        async def resume(self, session_id, answer, **kwargs):
            from types import SimpleNamespace
            return SimpleNamespace(status="completed", final_text="确认后完成")

    orchestrator.runner = ResumedRunner()

    async def noop_execute(project_id, run, user_id):
        return run

    orchestrator._execute = noop_execute
    # 路由在函数内部 import 类，因此通过 monkeypatch 包属性注入同一实例。
    import cangqing_product.runtime.kernel.team as team_package
    monkeypatch.setattr(team_package, "TeamOrchestrator", lambda *a, **kw: orchestrator)
    response = client.post(
        f"/projects/{project['id']}/team/runs/{run['id']}/tasks/{task['id']}/confirm",
        json={"answer": "确认"}, headers=owner,
    )
    assert response.status_code == 200, response.text
    assert response.json()["detail"] == "ok"


def test_team_http_cross_tenant_run_is_not_found(db, monkeypatch):
    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    monkeypatch.setenv("CQ_TRUST_TENANT_HEADER", "1")
    for tenant in ("tenant-a", "tenant-b"):
        for employee_id in ("emp-1", "emp-2", "emp-3"):
            db.execute(
                "INSERT INTO employee (id, name, pack_id, pack_version, status, config, tenant_id) "
                "VALUES (?,?,?,?,?,?,?)",
                (employee_id, employee_id, "pack-1", "1.0.0", "active", "{}", tenant),
            )
    store_a = ProjectStore(db, tenant_id="tenant-a")
    store_b = ProjectStore(db, tenant_id="tenant-b")
    project_a = store_a.create(name="租户 A 团队项目", employee_id="emp-1", owner_id="alice")
    project_b = store_b.create(name="租户 B 团队项目", employee_id="emp-1", owner_id="alice")
    run = TeamOrchestrator(db, enable_planner=False, tenant_id="tenant-a").create_run(
        project_id=project_a["id"], user_text="租户隔离", supervisor_id="emp-1",
        specialist_ids=["emp-2", "emp-3"], user_id="alice",
        task_specs=[
            {"title": "A", "employee_id": "emp-2", "depends_on": []},
            {"title": "B", "employee_id": "emp-3", "depends_on": []},
        ],
    )
    client = TestClient(build_component_app("kernel"))
    headers_a = {"x-cq-user": "alice", "x-cq-role": "member", "X-CQ-Tenant-ID": "tenant-a"}
    headers_b = {"x-cq-user": "alice", "x-cq-role": "member", "X-CQ-Tenant-ID": "tenant-b"}
    base_b = f"/projects/{project_b['id']}/team/runs/{run['id']}"
    assert client.get(base_b, headers=headers_b).status_code == 404
    assert client.post(base_b + "/cancel", headers=headers_b).status_code == 404
    assert client.post(
        base_b + f"/tasks/{run['tasks'][0]['id']}/confirm",
        json={"answer": "确认"}, headers=headers_b,
    ).status_code == 404
    visible = client.get(
        f"/projects/{project_a['id']}/team/runs/{run['id']}", headers=headers_a
    )
    assert visible.status_code == 200, visible.text
    assert visible.json()["run"]["id"] == run["id"]


def test_project_member_acl(db, monkeypatch):
    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    client = TestClient(build_component_app("kernel"))
    alice = {"x-cq-user": "alice", "x-cq-role": "member"}
    bob = {"x-cq-user": "bob", "x-cq-role": "member"}
    created = client.post(
        "/projects", json={"name": "Alice 项目", "description": "", "employee_id": "emp-1"}, headers=alice
    )
    assert created.status_code == 200, created.text
    project_id = created.json()["project"]["id"]

    assert client.get(f"/projects/{project_id}", headers=bob).status_code == 404
    member = client.post(
        f"/projects/{project_id}/members", json={"user_id": "bob", "role": "viewer"}, headers=alice
    )
    assert member.status_code == 200, member.text
    detail = client.get(f"/projects/{project_id}", headers=bob)
    assert detail.status_code == 200
    assert detail.json()["role"] == "viewer"
    assert len(client.get("/projects", headers=bob).json()["items"]) == 1

    upload = client.post(
        f"/projects/{project_id}/files",
        data={"path": "x.txt"},
        files={"file": ("x.txt", b"x", "text/plain")},
        headers=bob,
    )
    assert upload.status_code == 403
    assert client.get(f"/projects/{project_id}/files", headers=bob).status_code == 200

    assert client.delete(f"/projects/{project_id}", headers=bob).status_code == 403
    assert client.patch(
        f"/projects/{project_id}", json={"name": "改名"}, headers=bob
    ).status_code == 403
    assert client.patch(
        f"/projects/{project_id}", json={"name": "Alice 新项目"}, headers=alice
    ).status_code == 200
    assert client.delete(f"/projects/{project_id}", headers=alice).status_code == 200


def test_console_auth_enabled_enforces_project_acl(db, monkeypatch):
    """真实四进程只开 CQ_AUTH_ENABLED + 可信网关，也不能绕过项目 ACL。"""
    monkeypatch.delenv("CQ_REQUIRE_PROXY_AUTH", raising=False)
    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    client = TestClient(build_component_app("kernel"))
    alice = {"x-cq-user": "alice", "x-cq-role": "member"}
    bob = {"x-cq-user": "bob", "x-cq-role": "member"}
    created = client.post(
        "/projects", json={"name": "认证项目", "employee_id": "emp-1"}, headers=alice,
    )
    project_id = created.json()["project"]["id"]
    assert client.get(f"/projects/{project_id}", headers=bob).status_code == 404
    assert client.post(
        f"/projects/{project_id}/members",
        json={"user_id": "bob", "role": "viewer"}, headers=alice,
    ).status_code == 200
    assert client.post(f"/projects/{project_id}/sessions", headers=bob).status_code == 403


def test_project_member_role_and_cross_tenant_direct_id_matrix(db, monkeypatch):
    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    monkeypatch.setenv("CQ_TRUST_TENANT_HEADER", "1")
    for tenant in ("tenant-a", "tenant-b"):
        db.execute(
            "INSERT INTO employee (id, name, pack_id, pack_version, status, config, tenant_id) "
            "VALUES ('emp-1', ?, 'pack-1', '1.0.0', 'active', '{}', ?)",
            (tenant, tenant),
        )
    client = TestClient(build_component_app("kernel"))

    def headers(user: str, tenant: str, role: str = "member") -> dict[str, str]:
        return {"x-cq-user": user, "x-cq-role": role, "X-CQ-Tenant-ID": tenant}

    alice_a = headers("alice", "tenant-a")
    alice_b = headers("alice", "tenant-b")
    bob_a = headers("bob", "tenant-a")
    viewer_a = headers("viewer", "tenant-a")

    created_a = client.post(
        "/projects", json={"name": "同名项目", "employee_id": "emp-1"}, headers=alice_a
    )
    created_b = client.post(
        "/projects", json={"name": "同名项目", "employee_id": "emp-1"}, headers=alice_b
    )
    assert created_a.status_code == created_b.status_code == 200
    project_a = created_a.json()["project"]["id"]
    project_b = created_b.json()["project"]["id"]
    assert project_a != project_b

    for project_id, owner, content in (
        (project_a, alice_a, "tenant-a-secret"),
        (project_b, alice_b, "tenant-b-secret"),
    ):
        uploaded = client.post(
            f"/projects/{project_id}/files",
            data={"path": "contracts/shared.txt"},
            files={"file": ("shared.txt", content.encode(), "text/plain")},
            headers=owner,
        )
        assert uploaded.status_code == 200, uploaded.text

    session_a = client.post(f"/projects/{project_a}/sessions", headers=alice_a)
    assert session_a.status_code == 200
    session_id = session_a.json()["session"]["session_id"]

    assert client.post(
        f"/projects/{project_a}/members",
        json={"user_id": "bob", "role": "member"}, headers=alice_a,
    ).status_code == 200
    assert client.post(
        f"/projects/{project_a}/members",
        json={"user_id": "viewer", "role": "viewer"}, headers=alice_a,
    ).status_code == 200

    # 普通项目成员可读、可上传/新建会话，但不能管理成员；viewer 只读。
    list_a = {item["id"]: item for item in client.get("/projects", headers=bob_a).json()["items"]}
    assert list_a[project_a]["role"] == "member"
    assert client.get(f"/projects/{project_a}", headers=bob_a).json()["role"] == "member"
    assert client.get(f"/projects/{project_a}/files/text", params={"path": "contracts/shared.txt"},
                      headers=bob_a).json()["text"] == "tenant-a-secret"
    assert client.post(
        f"/projects/{project_a}/files", data={"path": "bob.txt"},
        files={"file": ("bob.txt", b"bob", "text/plain")}, headers=bob_a,
    ).status_code == 200
    assert client.post(
        f"/projects/{project_a}/members",
        json={"user_id": "intruder", "role": "viewer"}, headers=bob_a,
    ).status_code == 403
    list_viewer = client.get("/projects", headers=viewer_a).json()["items"]
    assert next(item for item in list_viewer if item["id"] == project_a)["role"] == "viewer"
    assert client.get(f"/projects/{project_a}", headers=viewer_a).json()["role"] == "viewer"
    assert client.get(f"/projects/{project_a}/file", params={"path": "contracts/shared.txt"},
                      headers=viewer_a).content == b"tenant-a-secret"
    assert client.post(f"/projects/{project_a}/sessions", headers=viewer_a).status_code == 403
    assert client.post(
        f"/projects/{project_a}/files", data={"path": "viewer.txt"},
        files={"file": ("viewer.txt", b"viewer", "text/plain")}, headers=viewer_a,
    ).status_code == 403
    assert client.delete(
        f"/projects/{project_a}/files", params={"path": "contracts/shared.txt"}, headers=viewer_a,
    ).status_code == 403

    # 即使使用相同用户名、全局 UUID 和 admin 角色，B 租户也不能直接访问 A 的对象。
    admin_b = headers("admin", "tenant-b", role="admin")
    for method, path, kwargs in (
        ("get", f"/projects/{project_a}", {}),
        ("get", f"/projects/{project_a}/members", {}),
        ("get", f"/projects/{project_a}/sessions", {}),
        ("get", f"/projects/{project_a}/files", {}),
        ("get", f"/projects/{project_a}/files/text", {"params": {"path": "contracts/shared.txt"}}),
        ("get", f"/projects/{project_a}/file", {"params": {"path": "contracts/shared.txt"}}),
        ("get", f"/projects/{project_a}/download", {}),
        ("get", f"/sessions/{session_id}/messages", {}),
        ("post", f"/projects/{project_a}/members",
         {"json": {"user_id": "intruder", "role": "member"}}),
        ("delete", f"/projects/{project_a}/files", {"params": {"path": "contracts/shared.txt"}}),
    ):
        response = getattr(client, method)(path, headers=admin_b, **kwargs)
        assert response.status_code == 404, (method, path, response.status_code, response.text)

    # B 的同名项目和同路径文件保持自己的内容，A 的成员列表未被跨租户修改。
    text_b = client.get(
        f"/projects/{project_b}/files/text", params={"path": "contracts/shared.txt"}, headers=alice_b,
    )
    assert text_b.status_code == 200 and text_b.json()["text"] == "tenant-b-secret"
    members_a = client.get(f"/projects/{project_a}/members", headers=alice_a).json()["items"]
    assert {item["user_id"] for item in members_a} == {"alice", "bob", "viewer"}

    assert client.delete(f"/projects/{project_a}/members/bob", headers=alice_a).status_code == 200
    assert client.get(f"/projects/{project_a}", headers=bob_a).status_code == 404


def test_project_settings_role_matrix_and_archive_lifecycle(db, monkeypatch):
    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    client = TestClient(build_component_app("kernel"))
    owner = {"x-cq-user": "alice", "x-cq-role": "member"}
    member = {"x-cq-user": "bob", "x-cq-role": "member"}
    viewer = {"x-cq-user": "carol", "x-cq-role": "member"}
    outsider = {"x-cq-user": "dave", "x-cq-role": "member"}
    admin = {"x-cq-user": "root", "x-cq-role": "admin"}

    created = client.post(
        "/projects", json={"name": "生命周期矩阵", "description": "初始", "employee_id": "emp-1"},
        headers=owner,
    )
    assert created.status_code == 200, created.text
    project_id = created.json()["project"]["id"]
    for user_id, role in (("bob", "member"), ("carol", "viewer")):
        response = client.post(
            f"/projects/{project_id}/members", json={"user_id": user_id, "role": role}, headers=owner,
        )
        assert response.status_code == 200, response.text

    # 所有项目读取对成员开放，非成员和不存在的 ID 统一 404。
    for headers, role in ((owner, "owner"), (member, "member"), (viewer, "viewer"), (admin, "owner")):
        detail = client.get(f"/projects/{project_id}", headers=headers)
        assert detail.status_code == 200, (role, detail.text)
        assert detail.json()["role"] == role
        assert client.get(f"/projects/{project_id}/members", headers=headers).status_code == 200
        assert client.get(f"/projects/{project_id}/sessions", headers=headers).status_code == 200
        assert client.get(f"/projects/{project_id}/files", headers=headers).status_code == 200
        assert client.get(f"/projects/{project_id}/team/runs", headers=headers).status_code == 200
        assert any(
            item["id"] == project_id for item in client.get("/projects", headers=headers).json()["items"]
        )
    for path in (
        f"/projects/{project_id}", f"/projects/{project_id}/members",
        f"/projects/{project_id}/sessions", f"/projects/{project_id}/files",
        f"/projects/{project_id}/team/runs",
    ):
        assert client.get(path, headers=outsider).status_code == 404, path

    session_id = client.post(f"/projects/{project_id}/sessions", headers=owner).json()["session"]["session_id"]
    assert client.post(f"/projects/{project_id}/sessions", headers=member).status_code == 200
    assert client.post(f"/projects/{project_id}/sessions", headers=viewer).status_code == 403
    assert client.post(f"/projects/{project_id}/sessions", headers=outsider).status_code == 404
    assert client.patch(f"/sessions/{session_id}", json={"title": "成员改名"}, headers=member).status_code == 200
    assert client.patch(f"/sessions/{session_id}", json={"title": "只读改名"}, headers=viewer).status_code == 403

    upload = {"data": {"path": "matrix.txt"}, "files": {"file": ("matrix.txt", b"matrix", "text/plain")}}
    assert client.post(f"/projects/{project_id}/files", headers=member, **upload).status_code == 200
    assert client.post(f"/projects/{project_id}/files", headers=viewer, **upload).status_code == 403
    assert client.post(f"/projects/{project_id}/files", headers=outsider, **upload).status_code == 404
    assert client.put(
        f"/projects/{project_id}/team", json={"employee_ids": ["emp-2"], "capabilities": {}},
        headers=member,
    ).status_code == 200
    assert client.put(
        f"/projects/{project_id}/team", json={"employee_ids": ["emp-2"], "capabilities": {}},
        headers=viewer,
    ).status_code == 403

    # 项目设置和成员管理仅 owner/admin；owner 不能被移除，非法角色被拒绝。
    for headers in (member, viewer):
        assert client.patch(f"/projects/{project_id}", json={"name": "越权改名"}, headers=headers).status_code == 403
        assert client.delete(f"/projects/{project_id}", headers=headers).status_code == 403
        assert client.post(
            f"/projects/{project_id}/members", json={"user_id": "eve", "role": "viewer"}, headers=headers,
        ).status_code == 403
        assert client.delete(f"/projects/{project_id}/members/bob", headers=headers).status_code == 403
        assert client.patch(
            f"/projects/{project_id}/members/bob",
            json={"user_id": "bob", "role": "viewer"}, headers=headers,
        ).status_code == 403
    assert client.patch(
        f"/projects/{project_id}/members/bob",
        json={"user_id": "bob", "role": "viewer"}, headers=owner,
    ).status_code == 200
    assert client.get(f"/projects/{project_id}", headers=member).json()["role"] == "viewer"
    assert client.post(f"/projects/{project_id}/sessions", headers=member).status_code == 403
    # 不允许通过新增接口悄悄改角色，也不允许把成员提升为 owner。
    assert client.post(
        f"/projects/{project_id}/members", json={"user_id": "bob", "role": "member"}, headers=owner,
    ).status_code == 400
    assert client.patch(
        f"/projects/{project_id}/members/bob",
        json={"user_id": "bob", "role": "owner"}, headers=owner,
    ).status_code == 400
    assert client.patch(
        f"/projects/{project_id}/members/alice",
        json={"user_id": "alice", "role": "viewer"}, headers=owner,
    ).status_code == 400
    assert client.patch(
        f"/projects/{project_id}/members/missing",
        json={"user_id": "missing", "role": "viewer"}, headers=owner,
    ).status_code == 404
    assert client.patch(
        f"/projects/{project_id}/members/bob",
        json={"user_id": "bob", "role": "member"}, headers=owner,
    ).status_code == 200
    assert client.post(f"/projects/{project_id}/sessions", headers=member).status_code == 200
    assert client.post(
        f"/projects/{project_id}/members", json={"user_id": "eve", "role": "superuser"}, headers=owner,
    ).status_code == 400
    assert client.delete(f"/projects/{project_id}/members/alice", headers=owner).status_code == 400
    assert client.patch(
        f"/projects/{project_id}", json={"name": "owner 改名", "description": "更新"}, headers=owner,
    ).status_code == 200
    assert client.post(
        f"/projects/{project_id}/transfer", json={"user_id": "missing"}, headers=owner,
    ).status_code == 400
    assert client.post(
        f"/projects/{project_id}/transfer", json={"user_id": "alice"}, headers=owner,
    ).status_code == 400
    assert client.post(
        f"/projects/{project_id}/transfer", json={"user_id": "bob"}, headers=member,
    ).status_code == 403
    transferred = client.post(
        f"/projects/{project_id}/transfer", json={"user_id": "bob"}, headers=owner,
    )
    assert transferred.status_code == 200, transferred.text
    assert transferred.json()["project"]["owner_id"] == "bob"
    assert transferred.json()["role"] == "member"
    assert client.get(f"/projects/{project_id}", headers=owner).json()["role"] == "member"
    assert client.get(f"/projects/{project_id}", headers=member).json()["role"] == "owner"
    assert client.patch(
        f"/projects/{project_id}", json={"name": "原 owner 越权"}, headers=owner,
    ).status_code == 403
    assert client.delete(f"/projects/{project_id}/members/alice", headers=owner).status_code == 403
    assert client.delete(f"/projects/{project_id}/members/alice", headers=member).status_code == 200
    # 恢复 alice 成员关系，后续生命周期断言仍可继续。
    assert client.post(
        f"/projects/{project_id}/members", json={"user_id": "alice", "role": "member"}, headers=member,
    ).status_code == 200
    assert client.patch(
        f"/projects/{project_id}", json={"description": "admin 更新"}, headers=admin,
    ).status_code == 200
    assert client.post(
        f"/projects/{project_id}/transfer", json={"user_id": "alice"}, headers=member,
    ).status_code == 200

    # 有调度时不能删除；归档自动停用调度，但历史读取、成员管理和恢复仍可用。
    schedule = client.post(
        "/schedules", headers=admin,
        json={
            "name": "归档联动", "project_id": project_id, "employee_id": "emp-1",
            "prompt": "test", "cron": "0 9 * * *", "timezone": "Asia/Shanghai", "enabled": True,
        },
    )
    assert schedule.status_code == 200, schedule.text
    schedule_id = schedule.json()["schedule"]["id"]
    assert client.delete(f"/projects/{project_id}", headers=owner).status_code == 409
    archived = client.patch(f"/projects/{project_id}", json={"status": "archived"}, headers=owner)
    assert archived.status_code == 200, archived.text
    assert archived.json()["project"]["status"] == "archived"
    assert client.get("/projects", headers=owner).json()["items"] == []
    archived_list = client.get("/projects", params={"include_archived": "true"}, headers=member)
    assert [item["id"] for item in archived_list.json()["items"]] == [project_id]
    assert archived_list.json()["items"][0]["status"] == "archived"
    assert client.get(f"/projects/{project_id}", headers=viewer).status_code == 200
    assert client.get(f"/sessions/{session_id}/messages", headers=viewer).status_code == 200
    assert client.get(f"/projects/{project_id}/files/text", params={"path": "matrix.txt"},
                      headers=viewer).status_code == 200
    assert client.get(f"/schedules/{schedule_id}/runs", headers=member).status_code == 200
    assert not client.get("/schedules", headers=admin).json()["items"][0]["enabled"]
    assert client.patch(f"/schedules/{schedule_id}", json={"enabled": True},
                        headers=admin).status_code == 409
    assert client.post(f"/schedules/{schedule_id}/run", headers=admin).status_code == 409

    # 归档是只读状态：owner 仍可改名/管理成员/恢复，但所有内容写入返回 409。
    assert client.patch(f"/projects/{project_id}", json={"name": "归档改名"}, headers=owner).status_code == 200
    assert client.post(
        f"/projects/{project_id}/members", json={"user_id": "eve", "role": "viewer"}, headers=owner,
    ).status_code == 200
    assert client.delete(f"/projects/{project_id}/members/eve", headers=owner).status_code == 200
    for method, path, kwargs in (
        ("post", f"/projects/{project_id}/sessions", {}),
        ("patch", f"/sessions/{session_id}", {"json": {"title": "归档修改"}}),
        ("post", f"/projects/{project_id}/files", {
            "data": {"path": "archived.txt"},
            "files": {"file": ("archived.txt", b"no", "text/plain")},
        }),
        ("put", f"/projects/{project_id}/team",
         {"json": {"employee_ids": ["emp-2"], "capabilities": {}}}),
    ):
        response = getattr(client, method)(path, headers=owner, **kwargs)
        assert response.status_code == 409, (method, path, response.status_code, response.text)

    restored = client.patch(f"/projects/{project_id}", json={"status": "active"}, headers=owner)
    assert restored.status_code == 200 and restored.json()["project"]["status"] == "active"
    assert client.post(f"/projects/{project_id}/sessions", headers=member).status_code == 200
    # 恢复不会自动重新启用调度。
    assert not client.get("/schedules", headers=admin).json()["items"][0]["enabled"]
    assert client.delete(f"/schedules/{schedule_id}", headers=admin).status_code == 200
    assert client.delete(f"/projects/{project_id}", headers=owner).status_code == 200
    assert client.get(f"/projects/{project_id}", headers=admin).status_code == 404


def test_project_api_create_session_upload(db):
    client = TestClient(build_component_app("kernel"))
    created = client.post(
        "/projects",
        json={"name": "客户合同", "description": "", "employee_id": "emp-1"},
    )
    assert created.status_code == 200, created.text
    project_id = created.json()["project"]["id"]
    session = client.post(f"/projects/{project_id}/sessions")
    assert session.status_code == 200, session.text
    session_id = session.json()["session"]["session_id"]
    uploaded = client.post(
        f"/projects/{project_id}/files",
        data={"path": "资料/说明.txt"},
        files={"file": ("说明.txt", "项目资料".encode(), "text/plain")},
    )
    assert uploaded.status_code == 200, uploaded.text
    assert client.get(f"/projects/{project_id}/files").json()["items"][0]["path"] == "资料/说明.txt"
    text = client.get(f"/projects/{project_id}/files/text", params={"path": "资料/说明.txt"})
    assert text.status_code == 200
    assert text.json()["text"] == "项目资料"
    inline = client.get(
        f"/projects/{project_id}/file", params={"path": "资料/说明.txt", "inline": 1}
    )
    assert inline.status_code == 200
    assert inline.headers["content-disposition"].startswith("inline")
    # 下载名必须同时带 ASCII 回退与 RFC 5987 中文名（docs/42 §5）
    download = client.get(
        f"/projects/{project_id}/file", params={"path": "资料/说明.txt"}
    )
    disposition = download.headers["content-disposition"]
    assert disposition.startswith("attachment")
    # 纯中文主干的 ASCII 回退使用固定 download，避免只剩一个点或下划线。
    assert 'filename="download.txt"' in disposition
    assert "filename*=UTF-8''" in disposition
    assert "%E8%AF%B4%E6%98%8E.txt" in disposition
    assert client.get(f"/sessions/{session_id}/messages").status_code == 200
    usage = client.get("/usage/summary")
    assert usage.status_code == 200
    assert usage.json()["counts"]["projects"] == 1
    assert usage.json()["counts"]["sessions"] == 1


def test_skill_store_render_and_toggle(db):
    store = SkillStore(db)
    skill = store.create(
        "emp-1", name="付款审查", description="付款条款", instruction="审查付款期限与逾期责任。",
    )
    assert "付款审查" in store.render_prompt("emp-1")
    store.set_enabled("emp-1", skill["id"], False)
    assert "付款审查" not in store.render_prompt("emp-1")
    store.set_enabled("emp-1", skill["id"], True)
    assert len(store.list("emp-1")) == 1
    store.update("emp-1", skill["id"], instruction="审查付款期限、逾期责任和发票条件。")
    revisions = store.revisions("emp-1", skill["id"])
    assert [item["version"] for item in revisions] == ["2", "1"]
    original = next(item for item in revisions if item["version"] == "1")
    store.rollback("emp-1", skill["id"], original["id"])
    assert "发票条件" not in store.get("emp-1", skill["id"])["instruction"]
    assert "逾期责任" in store.render_prompt("emp-1")
    assert "发票条件" not in store.render_prompt("emp-1")

    dep = store.create("emp-1", name="合同类型识别", instruction="先识别合同类型。")
    store.set_dependencies("emp-1", skill["id"], [dep["id"]])
    prompt = store.render_prompt("emp-1")
    assert prompt.index("合同类型识别") < prompt.index("付款审查")
    with pytest.raises(Exception):
        store.set_dependencies("emp-1", dep["id"], [skill["id"]])
    store.set_override("emp-1", skill["id"], "bob", enabled=False)
    assert "付款审查" not in store.render_prompt("emp-1", user_id="bob")
    assert "付款审查" in store.render_prompt("emp-1", user_id="alice")
    published = store.publish_market("emp-1", skill["id"])
    assert store.market_item(published["id"]) is not None
    assert store.verify_market(published["id"])["sandbox_status"] == "instruction_verified"
    store.approve_market(published["id"])
    installed = store.install_market("emp-2", published["id"])
    assert installed["source"].startswith("market:")

    gen_id = "gen-test"
    db.execute(
        "INSERT INTO skill_generation (id, employee_id, source_text, name, description, instruction, "
        "status, error, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,datetime('now'))",
        (gen_id, "emp-2", "资料", "自动技能", "说明", "按资料执行。", "draft", "", "admin"),
    )
    approved = SkillGenerator(db).approve(gen_id)
    assert approved["status"] == "approved"
    assert store.get("emp-2", approved["skill_id"])["source"] == f"auto:{gen_id}"


def test_import_skill_markdown_and_zip(db):
    import io
    import zipfile

    store = SkillStore(db)
    md = "---\nname: 付款检查\ndescription: 导入测试\n---\n检查付款期限。"
    result = import_skills(store, "emp-3", "payment.md", md.encode())
    assert len(result["created"]) == 1
    assert result["created"][0]["name"] == "付款检查"

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("risk/SKILL.md", "# 风险复核\n检查违约责任。")
        archive.writestr("README.txt", "ignored")
    result = import_skills(store, "emp-3", "skills.zip", buffer.getvalue())
    assert len(result["created"]) == 1
    assert store.list("emp-3")


def test_team_router_uses_preset_and_mentions(db):
    from cangqing_product.runtime.kernel.projects import ProjectStore
    from cangqing_product.runtime.kernel.team.router import TeamRouter

    project = ProjectStore(db).create(name="路由项目", employee_id="emp-1", owner_id="admin")
    router = TeamRouter(db)
    router.set_team(project["id"], ["emp-2", "emp-3"])
    # 预置团队不再自动组队：普通消息回退主智能体，由主智能体按需 spawn_subagent
    result = router.route(project["id"], "检查合同付款和风险", team_enabled=True)
    assert result["mode"] == "single"
    assert router.route(project["id"], "检查合同", team_enabled=False)["mode"] == "single"


def test_office_tools_write_project_files(db):
    from cangqing_product.runtime.kernel.llm.base import ToolCall
    from cangqing_product.runtime.kernel.projects import ProjectStore
    from cangqing_product.runtime.kernel.runner.office_tools import build_office_tools

    store = ProjectStore(db)
    project = store.create(name="办公交付", employee_id="emp-1", owner_id="admin")
    _, fns = build_office_tools(db, project["id"])
    docx = asyncio.run(fns["office.write_docx"](ToolCall(
        id="1", name="office.write_docx",
        args={"title": "报告", "content": "# 一级\n- 条目", "path": "交付/报告.docx"},
    )))
    xlsx = asyncio.run(fns["office.write_xlsx"](ToolCall(
        id="2", name="office.write_xlsx",
        args={"rows": [["姓名", "金额"], ["A", 1]], "path": "交付/清单.xlsx"},
    )))
    pptx = asyncio.run(fns["office.write_pptx"](ToolCall(
        id="3", name="office.write_pptx",
        args={"title": "汇报", "slides": [{"title": "结论", "bullets": ["完成"]}], "path": "交付/汇报.pptx"},
    )))
    assert docx["ok"] and xlsx["ok"] and pptx["ok"]
    # P0 起 Agent 办公工具只生成待审查变更，不再直接写入正式项目文件
    assert docx["pending_review"] and xlsx["pending_review"] and pptx["pending_review"]
    assert store.list_files(project["id"]) == []
    paths = {
        row[0] for row in db.query(
            "SELECT new_path FROM artifact_file_change WHERE tenant_id = ? AND project_id = ? "
            "AND status = 'pending'",
            ("default", project["id"]),
        )
    }
    assert {"交付/报告.docx", "交付/清单.xlsx", "交付/汇报.pptx"} <= paths


def test_code_skill_runs_in_docker_sandbox(db):
    from cangqing_product.runtime.kernel.runner.builtin_tools import build_builtin_tools
    from cangqing_product.runtime.kernel.sandbox import DockerSandbox
    from cangqing_product.runtime.kernel.llm.base import ToolCall

    if not DockerSandbox().available():
        pytest.skip("docker sandbox image unavailable")
    store = SkillStore(db)
    skill = store.create(
        "emp-1", name="代码技能", instruction="打印结果",
        execution_type="code", execution_code="print('sandbox skill')",
    )
    run = asyncio.run(store.test_skill("emp-1", skill["id"], ""))
    assert run["status"] == "completed"
    assert "sandbox skill" in run["output"]
    specs, fns = asyncio.run(build_builtin_tools(db, "emp-1", []))
    assert "skill.run" in {spec.name for spec in specs}
    result = asyncio.run(fns["skill.run"](ToolCall(id="1", name="skill.run", args={"name": "代码技能"})))
    assert result["ok"] is True
    assert "sandbox skill" in result["stdout"]


def test_code_skill_stdin_and_user_override_gate_tool(db, monkeypatch):
    from cangqing_product.runtime.kernel.llm.base import ToolCall
    from cangqing_product.runtime.kernel.runner.builtin_tools import build_builtin_tools
    from cangqing_product.runtime.kernel.sandbox import DockerSandbox, SandboxResult

    seen: list[str] = []

    def fake_run(self, code, timeout_seconds=10, memory="128m", input_text=""):
        seen.append(input_text)
        return SandboxResult(ok=True, stdout=input_text, exit_code=0)

    monkeypatch.setattr(DockerSandbox, "run", fake_run)
    store = SkillStore(db)
    skill = store.create(
        "emp-1", name="标准输入技能", instruction="读取标准输入",
        execution_type="code", execution_code="import sys; print(sys.stdin.read())",
    )
    tested = asyncio.run(store.test_skill("emp-1", skill["id"], "测试输入"))
    assert tested["status"] == "completed" and tested["output"] == "测试输入"

    specs, fns = asyncio.run(build_builtin_tools(db, "emp-1", [], user_id="alice"))
    assert "skill.run" in {spec.name for spec in specs}
    result = asyncio.run(fns["skill.run"](ToolCall(
        id="1", name="skill.run", args={"name": "标准输入技能", "input": "对话输入"},
    )))
    assert result["ok"] is True and result["stdout"] == "对话输入"
    assert seen == ["测试输入", "对话输入"]

    store.set_override("emp-1", skill["id"], "bob", enabled=False)
    bob_specs, _ = asyncio.run(build_builtin_tools(db, "emp-1", [], user_id="bob"))
    alice_specs, _ = asyncio.run(build_builtin_tools(db, "emp-1", [], user_id="alice"))
    assert "skill.run" not in {spec.name for spec in bob_specs}
    assert "skill.run" in {spec.name for spec in alice_specs}


def test_office_tools_require_enabled_skill_and_honor_override(db):
    from cangqing_product.runtime.kernel.runner.builtin_tools import build_builtin_tools
    from cangqing_product.runtime.kernel.skills import install_office_skill

    project = ProjectStore(db).create(name="办公门控", employee_id="emp-1", owner_id="admin")
    session = ProjectStore(db).create_session(project["id"], "admin")

    async def tool_names():
        specs, _ = await build_builtin_tools(
            db, "emp-1", [], session_id=session["session_id"], user_id="admin",
        )
        return {spec.name for spec in specs}

    assert "office.write_docx" not in asyncio.run(tool_names())
    store = SkillStore(db)
    skill = install_office_skill(store, "emp-1")
    assert "office.write_docx" in asyncio.run(tool_names())
    store.set_override("emp-1", skill["id"], "admin", enabled=False)
    assert "office.write_docx" not in asyncio.run(tool_names())
    store.set_override("emp-1", skill["id"], "admin", enabled=None)
    store.set_enabled("emp-1", skill["id"], False)
    assert "office.write_docx" not in asyncio.run(tool_names())


def test_skill_prompt_reports_budget_skips(db):
    store = SkillStore(db)
    skill = store.create("emp-1", name="超长技能", instruction="x" * 100)
    prompt, meta = store.render_prompt_with_meta("emp-1", max_tokens=1)
    assert prompt == ""
    assert meta["injected"] == []
    assert meta["skipped"] == [{
        "skill_id": skill["id"], "name": "超长技能", "version": "1",
        "reason": "token_budget",
    }]


def test_team_orchestrator_parallel_and_summary(db):
    class FakeResult:
        def __init__(self, text: str) -> None:
            self.final_text = text

    started: list[str] = []

    class FakeRunner:
        async def run(self, employee_id, text, **kwargs):
            started.append(employee_id)
            await asyncio.sleep(0.01)
            return FakeResult(f"{employee_id}: {text[:20]}")

    store = ProjectStore(db)
    project = store.create(name="团队项目", employee_id="emp-1", owner_id="admin")
    team = TeamOrchestrator(db, runner=FakeRunner(), enable_planner=False)
    run = asyncio.run(team.run(
        project_id=project["id"],
        user_text="审查合同并复核付款条款",
        supervisor_id="emp-1",
        specialist_ids=["emp-2", "emp-3"],
        user_id="admin",
    ))
    assert run["status"] == "completed"
    assert len(run["tasks"]) == 3
    assert {t["title"] for t in run["tasks"]} == {"主分析", "复核与补充", "汇总"}
    assert run["tasks"][2]["status"] == "completed"
    assert "团队任务结果" in run["result"]
    assert len(run["handoffs"]) == 2
    assert all(item["content"] for item in run["handoffs"])
    assert set(started) == {"emp-2", "emp-3"}



def test_project_create_defaults_to_general_assistant(db):
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) VALUES (?,?,?,?,?,?)",
        ("general-assistant", "苍擎 AI 数字员工", "general-assistant", "1.0.0", "active", "{}"),
    )
    client = TestClient(build_component_app("kernel"))
    created = client.post("/projects", json={"name": "默认项目", "description": ""})
    assert created.status_code == 200, created.text
    assert created.json()["project"]["employee_id"] == "general-assistant"


def test_project_create_without_default_agent_requires_import(db):
    client = TestClient(build_component_app("kernel"))
    resp = client.post("/projects", json={"name": "无默认员工", "description": ""})
    assert resp.status_code == 400
    assert "内置演示包" in resp.json()["detail"]
