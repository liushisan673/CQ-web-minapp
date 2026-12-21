"""P2 RBAC：权限码、内置/自定义角色、部门管理员作用域与数据范围。"""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.audit.admin import record_admin_action
from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/rbac.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_TRUST_TENANT_HEADER", "1")
    monkeypatch.setenv("CQ_AUTH_USERS", "{}")
    database = Database(tenant_id="default")
    database.init()
    return database


def _headers(tenant: str = "default", user: str = "platform", role: str = "admin") -> dict:
    return {"x-cq-user": user, "x-cq-role": role, "X-CQ-Tenant-ID": tenant}


def _kernel() -> TestClient:
    return TestClient(build_component_app("kernel"))


def _dept(client: TestClient, dept_id: str, name: str, **extra) -> None:
    response = client.post(
        "/departments", headers=_headers(),
        json={"dept_id": dept_id, "name": name, **extra},
    )
    assert response.status_code == 200, response.text


def _user(client: TestClient, username: str, **extra) -> dict:
    response = client.post(
        "/auth/users", headers=_headers(),
        json={
            "username": username, "password": "password-1", "role": "member",
            **extra,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["user"]


def _user_depts(client: TestClient, username: str, dept_ids: list[str], primary: str = "") -> None:
    items = [
        {"dept_id": dept_id, "is_primary": dept_id == (primary or dept_ids[0])}
        for dept_id in dept_ids
    ]
    response = client.put(
        f"/auth/users/{username}/departments", headers=_headers(),
        json={"items": items},
    )
    assert response.status_code == 200, response.text


def _grant(client: TestClient, username: str, items: list[dict]) -> dict:
    response = client.put(
        f"/authz/users/{username}/roles", headers=_headers(),
        json={"items": items},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_roles_list_and_department_admin_permission_boundaries(db):
    client = _kernel()
    _dept(client, "D1", "研发部")
    alice = _user(client, "alice", display_name="部门管理员")

    roles = client.get("/authz/roles", headers=_headers()).json()["items"]
    role_ids = {item["role_id"] for item in roles}
    assert {"tenant_admin", "department_admin", "member"} <= role_ids
    dept_role = next(item for item in roles if item["role_id"] == "department_admin")
    assert dept_role["builtin"] is True
    assert "org.member.manage" in dept_role["permissions"]
    assert "admin.access" in dept_role["permissions"]
    assert dept_role["data_scope"] == "dept_and_children"

    perms = client.get("/authz/permissions", headers=_headers()).json()
    assert any(item["code"] == "org.member.manage" for item in perms["items"])
    assert any(item["value"] == "dept_and_children" for item in perms["data_scopes"])

    granted = _grant(client, "alice", [
        {"role_id": "department_admin", "scope_type": "department", "scope_id": "D1"},
    ])
    assert granted["user_id"] == alice["user_id"]
    assert set(granted["permissions"]) == {
        "admin.access", "org.member.manage", "audit.read", "channel.department.manage",
    }
    assert [item["dept_id"] for item in granted["managed_departments"]] == ["D1"]

    dept_admin_headers = _headers(user="alice", role="member")
    # 可进入管理面查看角色清单；但不能管理用户/角色/组织定义。
    assert client.get("/authz/roles", headers=dept_admin_headers).status_code == 200
    assert client.post(
        "/authz/roles", headers=dept_admin_headers,
        json={
            "role_id": "x_role", "name": "X", "data_scope": "company",
            "permissions": [],
        },
    ).status_code == 403
    assert client.post(
        "/auth/users", headers=dept_admin_headers,
        json={"username": "bob", "password": "password-1", "role": "member"},
    ).status_code == 403
    assert client.post(
        "/departments", headers=dept_admin_headers,
        json={"dept_id": "D2", "name": "市场部"},
    ).status_code == 403
    # 旧管理员角色（header role=admin）仍保持全量权限。
    assert client.post(
        "/departments", headers=_headers(),
        json={"dept_id": "D2", "name": "市场部"},
    ).status_code == 200


def test_department_admin_data_scope_and_member_management(db):
    client = _kernel()
    _dept(client, "A", "甲部")
    _dept(client, "A1", "甲一组", parent_id="A")
    _dept(client, "B", "乙部")
    _user(client, "dadmin")
    _user(client, "amember")
    _user(client, "a1member")
    _user(client, "bmember")
    _user(client, "newbie")
    _user(client, "badmin")
    _user_depts(client, "dadmin", ["A"])
    _user_depts(client, "amember", ["A"])
    _user_depts(client, "a1member", ["A1"])
    _user_depts(client, "bmember", ["B"])
    _user_depts(client, "badmin", ["B"])
    _grant(client, "dadmin", [
        {"role_id": "department_admin", "scope_type": "department", "scope_id": "A"},
    ])

    alice = _headers(user="dadmin", role="member")
    # 组织树数据范围：只看到授权部门及其子部门。
    flat = client.get("/departments", headers=alice).json()["flat"]
    assert {item["dept_id"] for item in flat} == {"A", "A1"}
    # 用户目录数据范围：授权部门内用户 + 自己，看不到 B 部门用户。
    users = client.get("/auth/users", headers=alice).json()["items"]
    names = {item["username"] for item in users}
    assert {"dadmin", "amember", "a1member"} <= names
    assert "bmember" not in names and "badmin" not in names

    # 成员管理：授权部门及子部门可写，范围外 403。
    assert client.get("/departments/A/members", headers=alice).status_code == 200
    assert client.get("/departments/B/members", headers=alice).status_code == 403
    added = client.post(
        "/departments/A/members", headers=alice,
        json={"username": "newbie", "is_primary": True},
    )
    assert added.status_code == 200, added.text
    added_child = client.post(
        "/departments/A1/members", headers=alice,
        json={"username": "newbie"},
    )
    assert added_child.status_code == 200, added_child.text
    assert client.post(
        "/departments/B/members", headers=alice,
        json={"username": "newbie"},
    ).status_code == 403
    assert client.delete(
        "/departments/B/members/bmember", headers=alice,
    ).status_code == 403
    # 整量分配部门：目标/既有部门必须都在授权范围内。
    assert client.put(
        "/auth/users/amember/departments", headers=alice,
        json={"items": [{"dept_id": "A1", "is_primary": True}]},
    ).status_code == 200
    assert client.put(
        "/auth/users/bmember/departments", headers=alice,
        json={"items": [{"dept_id": "A", "is_primary": True}]},
    ).status_code == 403
    assert client.put(
        "/auth/users/newbie/departments", headers=alice,
        json={"items": [{"dept_id": "B", "is_primary": True}]},
    ).status_code == 403
    assert client.post(
        "/auth/users/newbie/department", headers=alice,
        json={"department_id": "B"},
    ).status_code == 403

    # 审计数据范围：部门管理员可看授权部门成员的管理操作，看不到其他部门。
    record_admin_action(
        db, actor="amember", action="scope_test", target="A", detail={"mark": "in-scope"},
    )
    record_admin_action(
        db, actor="bmember", action="scope_test", target="B", detail={"mark": "out-scope"},
    )
    audit = client.get("/audit/events", headers=alice).json()["items"]
    actors = {item["actor"] for item in audit}
    assert "human:amember" in actors
    assert "human:bmember" not in actors


def test_custom_role_crud_and_validation(db):
    client = _kernel()
    _dept(client, "B", "乙部")
    _user(client, "bob")

    created = client.post(
        "/authz/roles", headers=_headers(),
        json={
            "role_id": "dept_auditor",
            "name": "部门审计员",
            "description": "只读审计",
            "data_scope": "dept_only",
            "permissions": ["admin.access", "audit.read"],
        },
    )
    assert created.status_code == 200, created.text
    role = created.json()["role"]
    assert role["builtin"] is False
    assert role["data_scope"] == "dept_only"
    assert set(role["permissions"]) == {"admin.access", "audit.read"}

    assert client.post(
        "/authz/roles", headers=_headers(),
        json={
            "role_id": "bad_role", "name": "Bad", "data_scope": "company",
            "permissions": ["not.a.permission"],
        },
    ).status_code == 400
    assert client.post(
        "/authz/roles", headers=_headers(),
        json={
            "role_id": "tenant_admin", "name": "重复", "data_scope": "all",
            "permissions": [],
        },
    ).status_code == 409
    assert client.patch(
        "/authz/roles/tenant_admin", headers=_headers(), json={"name": "改内置"},
    ).status_code == 400
    assert client.delete("/authz/roles/member", headers=_headers()).status_code == 400

    updated = client.patch(
        "/authz/roles/dept_auditor", headers=_headers(),
        json={"name": "部门审计", "permissions": ["admin.access", "audit.read", "org.member.manage"]},
    )
    assert updated.status_code == 200, updated.text
    assert set(updated.json()["role"]["permissions"]) == {
        "admin.access", "audit.read", "org.member.manage",
    }

    assigned = _grant(client, "bob", [
        {"role_id": "dept_auditor", "scope_type": "department", "scope_id": "B"},
    ])
    assert set(assigned["permissions"]) == {
        "admin.access", "audit.read", "org.member.manage",
    }
    assert [item["dept_id"] for item in assigned["managed_departments"]] == ["B"]

    fetched = client.get("/authz/users/bob/roles", headers=_headers()).json()
    assert len(fetched["grants"]) == 1
    assert fetched["grants"][0]["role_id"] == "dept_auditor"
    assert fetched["grants"][0]["scope_id"] == "B"

    # 未知部门 / 重复部门归属校验。
    assert client.put(
        "/authz/users/bob/roles", headers=_headers(),
        json={"items": [{
            "role_id": "dept_auditor", "scope_type": "department", "scope_id": "NOPE",
        }]},
    ).status_code == 404
    assert client.put(
        "/authz/users/bob/roles", headers=_headers(),
        json={"items": [{
            "role_id": "missing_role", "scope_type": "company", "scope_id": "",
        }]},
    ).status_code == 404

    # 删除自定义角色会级联清理授权。
    assert client.delete("/authz/roles/dept_auditor", headers=_headers()).status_code == 200
    cleared = client.get("/authz/users/bob/roles", headers=_headers()).json()
    assert cleared["grants"] == []


def test_console_user_public_includes_permissions_and_roles(db, monkeypatch):
    client = _kernel()
    _dept(client, "D1", "研发部")
    _user(client, "alice", display_name="部门管理员")
    _user(client, "bob", display_name="普通成员")
    _grant(client, "alice", [
        {"role_id": "department_admin", "scope_type": "department", "scope_id": "D1"},
    ])

    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("CQ_AUTH_USERS", "{}")
    from cangqing_product.runtime.services.auth import authenticate

    alice = authenticate("alice", "password-1", "default")
    assert alice is not None
    public = alice.public()
    assert public["can_manage"] is True
    assert "admin.access" in public["permissions"]
    assert "org.member.manage" in public["permissions"]
    assert public["roles"][0]["role_id"] == "department_admin"
    assert [item["dept_id"] for item in public["managed_departments"]] == ["D1"]

    bob = authenticate("bob", "password-1", "default")
    assert bob is not None
    assert bob.public()["can_manage"] is False
    assert bob.public()["permissions"] == []


@pytest.mark.asyncio
async def test_bff_gateway_allows_dept_admin_write_but_not_plain_member(db, monkeypatch):
    client = _kernel()
    _dept(client, "D1", "研发部")
    _user(client, "alice")
    _user(client, "bob")
    _grant(client, "alice", [
        {"role_id": "department_admin", "scope_type": "department", "scope_id": "D1"},
    ])

    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("AICORE_JWT_SECRET", "test-secret")
    from cangqing_product.bff import create_app

    calls: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"detail": "ok"})

    app = create_app(kernel_transport=httpx.MockTransport(handler))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://bff") as http:
        allowed = await http.post(
            "/api/authz/roles",
            headers={"x-cq-user": "alice", "x-cq-role": "member", "x-cq-tenant-id": "default"},
            json={"role_id": "x", "name": "x"},
        )
        denied = await http.post(
            "/api/auth/users",
            headers={"x-cq-user": "bob", "x-cq-role": "member", "x-cq-tenant-id": "default"},
            json={"username": "c", "password": "password-1"},
        )
    assert allowed.status_code == 200
    assert denied.status_code == 403
    assert denied.json()["code"] == "forbidden"
    assert [call.url.path for call in calls] == ["/authz/roles"]
