"""P1 用户-部门体系：稳定 user_id、多部门/主部门、部门成员与负责人、环境账号挂部门。"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/user_org.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_TRUST_TENANT_HEADER", "1")
    monkeypatch.delenv("CQ_AUTH_USERS", raising=False)
    database = Database(tenant_id="default")
    database.init()
    return database


def _headers(tenant: str = "default", user: str = "platform", role: str = "admin") -> dict:
    return {"x-cq-user": user, "x-cq-role": role, "X-CQ-Tenant-ID": tenant}


def _kernel() -> TestClient:
    return TestClient(build_component_app("kernel"))


def _create_dept(client: TestClient, dept_id: str, name: str, **extra) -> None:
    response = client.post(
        "/departments", headers=_headers(),
        json={"dept_id": dept_id, "name": name, **extra},
    )
    assert response.status_code == 200, response.text


def _create_user(client: TestClient, username: str, **extra) -> dict:
    body = {
        "username": username, "password": "password-1", "role": "member",
        **extra,
    }
    response = client.post("/auth/users", headers=_headers(), json=body)
    assert response.status_code == 200, response.text
    return response.json()["user"]


def test_create_user_generates_id_and_multiple_departments(db, monkeypatch):
    client = _kernel()
    _create_dept(client, "D1", "研发部")
    _create_dept(client, "D2", "平台组", parent_id="D1")

    user = _create_user(
        client, "alice",
        display_name="张三", email="alice@example.com", mobile="13800000000",
        title="工程师", department_id="D1", department_ids=["D1", "D2"],
    )
    assert len(user["user_id"]) == 32
    assert user["display_name"] == "张三"
    assert user["department_id"] == "D1"
    assert [dep["dept_id"] for dep in user["departments"]] == ["D1", "D2"]
    assert [dep["is_primary"] for dep in user["departments"]] == [True, False]

    directory = client.get("/auth/users", headers=_headers()).json()["items"]
    alice = next(item for item in directory if item["username"] == "alice")
    assert alice["user_id"] == user["user_id"]
    assert alice["display_name"] == "张三"
    assert alice["department_name"] == "研发部"
    assert {dep["dept_id"] for dep in alice["departments"]} == {"D1", "D2"}

    # 按部门筛选（含子部门）与关键字过滤。
    by_dept = client.get(
        "/auth/users?department_id=D1&include_children=true", headers=_headers(),
    ).json()["items"]
    assert [item["username"] for item in by_dept] == ["alice"]
    by_child = client.get(
        "/auth/users?department_id=D2", headers=_headers(),
    ).json()["items"]
    assert [item["username"] for item in by_child] == ["alice"]
    by_keyword = client.get(
        "/auth/users?keyword=alice@example", headers=_headers(),
    ).json()["items"]
    assert [item["username"] for item in by_keyword] == ["alice"]

    # 登录态返回 user_id / 显示名 / 部门。
    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("CQ_AUTH_USERS", "{}")
    from cangqing_product.runtime.services.auth import authenticate

    login_user = authenticate("alice", "password-1", "default")
    assert login_user is not None
    public = login_user.public()
    assert public["user_id"] == user["user_id"]
    assert public["display_name"] == "张三"
    assert public["department_id"] == "D1"
    assert [dep["dept_id"] for dep in public["departments"]] == ["D1", "D2"]


def test_set_user_departments_multi_primary_and_members_api(db):
    client = _kernel()
    for dept_id, name in (("A", "甲部"), ("B", "乙部"), ("C", "丙部")):
        _create_dept(client, dept_id, name)
    _create_dept(client, "A1", "甲一组", parent_id="A")
    user = _create_user(client, "bob", display_name="李四")

    # 用 user_id 作为路径标识也可以操作（以 ID 为统一标识）。
    updated = client.put(
        f"/auth/users/{user['user_id']}/departments", headers=_headers(),
        json={"items": [
            {"dept_id": "A", "is_primary": False, "position": "协作"},
            {"dept_id": "B", "is_primary": True, "position": "负责人"},
        ]},
    )
    assert updated.status_code == 200, updated.text
    payload = updated.json()
    assert payload["department_id"] == "B"
    assert {dep["dept_id"] for dep in payload["departments"]} == {"A", "B"}
    assert next(dep for dep in payload["departments"] if dep["is_primary"])["dept_id"] == "B"

    row = db.query(
        "SELECT department_id FROM auth_user WHERE tenant_id='default' AND username='bob'"
    )
    assert row == [("B",)]

    # 成员列表与 include_children。
    members_a = client.get("/departments/A/members", headers=_headers()).json()["items"]
    assert [(item["username"], item["is_primary"]) for item in members_a] == [("bob", False)]
    client.put(
        f"/auth/users/{user['user_id']}/departments", headers=_headers(),
        json={"items": [
            {"dept_id": "A1", "is_primary": True},
            {"dept_id": "B", "is_primary": False},
        ]},
    )
    children = client.get(
        "/departments/A/members?include_children=true", headers=_headers(),
    ).json()["items"]
    assert [(item["username"], item["dept_id"]) for item in children] == [("bob", "A1")]

    # 多主部门被拒绝；停用部门不能新归属。
    bad_primary = client.put(
        "/auth/users/bob/departments", headers=_headers(),
        json={"items": [
            {"dept_id": "A", "is_primary": True},
            {"dept_id": "B", "is_primary": True},
        ]},
    )
    assert bad_primary.status_code == 400
    assert client.patch(
        "/departments/C", headers=_headers(), json={"status": "disabled"},
    ).status_code == 200
    bad_disabled = client.put(
        "/auth/users/bob/departments", headers=_headers(),
        json={"items": [{"dept_id": "C", "is_primary": True}]},
    )
    assert bad_disabled.status_code == 409

    # 移除主部门后自动把剩余部门提升为主部门。
    removed = client.delete(
        f"/departments/A1/members/{user['user_id']}", headers=_headers(),
    )
    assert removed.status_code == 200, removed.text
    row = db.query(
        "SELECT department_id FROM auth_user WHERE tenant_id='default' AND username='bob'"
    )
    assert row == [("B",)]
    deps = db.query(
        "SELECT dept_id, is_primary FROM user_department "
        "WHERE tenant_id='default' AND user_id=? ORDER BY dept_id",
        (user["user_id"],),
    )
    assert deps == [("B", 1)]


def test_department_members_manager_and_delete_guard(db):
    client = _kernel()
    _create_dept(client, "D1", "研发部")
    _create_dept(client, "D2", "市场部")
    manager = _create_user(client, "carol", display_name="王负责")

    patched = client.patch(
        "/departments/D1", headers=_headers(),
        json={"manager_user_id": manager["user_id"]},
    )
    assert patched.status_code == 200, patched.text
    dept = patched.json()["department"]
    assert dept["manager_user_id"] == manager["user_id"]
    assert dept["manager_username"] == "carol"
    assert dept["manager_display_name"] == "王负责"
    flat = {item["dept_id"]: item for item in client.get("/departments", headers=_headers()).json()["flat"]}
    assert flat["D1"]["manager_display_name"] == "王负责"

    added = client.post(
        "/departments/D2/members", headers=_headers(),
        json={"username": "carol", "is_primary": True, "position": "市场经理"},
    )
    assert added.status_code == 200, added.text
    assert added.json()["member"]["is_primary"] is True
    members = client.get("/departments/D2/members", headers=_headers()).json()["items"]
    assert len(members) == 1
    assert members[0]["username"] == "carol"
    assert members[0]["position"] == "市场经理"
    assert members[0]["is_primary"] is True

    # 部门下仍有成员时禁止删除；移除后可删。
    assert client.delete("/departments/D2", headers=_headers()).status_code == 409
    assert client.delete(
        "/departments/D2/members/carol", headers=_headers(),
    ).status_code == 200
    assert client.delete("/departments/D2", headers=_headers()).status_code == 200

    # 不存在成员/负责人映射为 404，成员读写需要管理员。
    assert client.post(
        "/departments/D1/members", headers=_headers(),
        json={"username": "ghost"},
    ).status_code == 404
    member_headers = _headers(role="member")
    assert client.post(
        "/departments/D1/members", headers=member_headers, json={"username": "carol"},
    ).status_code == 403
    assert client.put(
        "/auth/users/carol/departments", headers=member_headers, json={"items": []},
    ).status_code == 403


def test_environment_account_can_join_department(db, monkeypatch):
    monkeypatch.setenv("CQ_AUTH_USERS", json.dumps({
        "root": {"password": "root-pass", "role": "admin", "tenant_id": "default"},
        "envuser": {"password": "env-pass", "role": "member", "tenant_id": "default"},
    }))
    client = _kernel()
    _create_dept(client, "D1", "研发部")

    # 环境变量账号此前无法挂部门；现在写入 user_department + 确定性 user_id。
    assigned = client.put(
        "/auth/users/envuser/departments", headers=_headers(),
        json={"items": [{"dept_id": "D1", "is_primary": True, "position": "环境成员"}]},
    )
    assert assigned.status_code == 200, assigned.text
    user_id = assigned.json()["user_id"]
    assert len(user_id) == 32 and assigned.json()["department_id"] == "D1"

    directory = {item["username"]: item for item in client.get(
        "/auth/users", headers=_headers(),
    ).json()["items"]}
    env_row = directory["envuser"]
    assert env_row["source"] == "environment"
    assert env_row["user_id"] == user_id
    assert env_row["department_name"] == "研发部"
    assert [dep["dept_id"] for dep in env_row["departments"]] == ["D1"]

    members = client.get("/departments/D1/members", headers=_headers()).json()["items"]
    assert any(item["username"] == "envuser" for item in members)

    # 旧单部门接口同样支持环境账号。
    assert client.post(
        "/auth/users/envuser/department", headers=_headers(),
        json={"department_id": ""},
    ).status_code == 200
    assert client.get("/departments/D1/members", headers=_headers()).json()["items"] == []
    # 环境账号的账号资料仍由 CQ_AUTH_USERS 管理。
    assert client.patch(
        "/auth/users/envuser", headers=_headers(), json={"role": "admin"},
    ).status_code == 409
