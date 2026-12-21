"""P4：统一资源授权视图、用户详情概览、批量导入用户+部门与权限审计。"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.channels.accounts import ChannelAccountStore
from cangqing_product.runtime.channels.identity import UserIdentityStore
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/p4.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_AUTH_USERS", "{}")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_TRUST_TENANT_HEADER", "1")
    database = Database(tenant_id="default")
    database.init()
    database.execute(
        "INSERT INTO employee (tenant_id, id, name, pack_id, pack_version, status) "
        "VALUES ('default', 'emp-1', '员工', 'p', '1', 'active')"
    )
    return database


def _headers() -> dict:
    return {"x-cq-user": "platform", "x-cq-role": "admin", "X-CQ-Tenant-ID": "default"}


def _client() -> TestClient:
    return TestClient(build_component_app("kernel"))


def _create_dept(client: TestClient, dept_id: str, name: str) -> None:
    response = client.post(
        "/departments", headers=_headers(),
        json={"dept_id": dept_id, "name": name},
    )
    assert response.status_code == 200, response.text


def _create_user(client: TestClient, username: str, **extra) -> dict:
    response = client.post(
        "/auth/users", headers=_headers(),
        json={
            "username": username, "password": "password-1", "role": "member",
            **extra,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["user"]


def test_user_overview_and_unified_resource_grants(db):
    client = _client()
    _create_dept(client, "D1", "研发部")
    alice = _create_user(client, "alice", display_name="爱丽丝", department_id="D1")
    bob = _create_user(client, "bob", display_name="鲍勃", department_id="D1")

    assigned = client.put(
        "/authz/users/alice/roles", headers=_headers(),
        json={"items": [{
            "role_id": "department_admin",
            "scope_type": "department",
            "scope_id": "D1",
        }]},
    )
    assert assigned.status_code == 200, assigned.text

    projects = ProjectStore(db)
    project = projects.create(name="合同管理项目", employee_id="emp-1", owner_id="alice")
    projects.add_member(project["id"], "bob", role="viewer")
    accounts = ChannelAccountStore(db)
    bot = accounts.create(
        "wecom", label="销售企微机器人", owner_user_id="alice",
        employee_id="emp-1", enabled=False, mode="bot", visibility="private",
    )
    accounts.add_member(bot["id"], "bob", role="member")

    identity = UserIdentityStore(db)
    identity.bind("wecom", "ext-alice", "alice")
    db.execute(
        "INSERT INTO auth_identity (provider, subject, tenant_id, username, user_id, "
        "claims_json, created_at, updated_at) VALUES "
        "('corp', 'sub-alice', 'default', 'alice', ?, '{}', ?, ?)",
        (alice["user_id"], "2026-12-15T00:00:00+00:00", "2026-12-15T00:00:00+00:00"),
    )

    overview = client.get(
        "/authz/users/alice/overview", headers=_headers(),
    )
    assert overview.status_code == 200, overview.text
    data = overview.json()
    assert data["user"]["username"] == "alice"
    assert data["user"]["user_id"] == alice["user_id"]
    assert "org.member.manage" in data["permissions"]
    assert "admin.access" in data["permissions"]
    assert [grant["role_id"] for grant in data["role_grants"]] == ["department_admin"]
    assert [dep["dept_id"] for dep in data["managed_departments"]] == ["D1"]
    assert [dep["dept_id"] for dep in data["user"]["departments"]] == ["D1"]

    resource_grants = data["resource_grants"]
    assert [(item["resource_id"], item["role"]) for item in resource_grants["projects"]] == [
        (project["id"], "owner"),
    ]
    assert [(item["resource_id"], item["role"]) for item in resource_grants["channels"]] == [
        (bot["id"], "owner"),
    ]
    assert any(
        item["channel"] == "wecom" and item["external_user_id"] == "ext-alice"
        for item in data["external_identities"]["channel"]
    )
    assert any(
        item["provider"] == "corp" and item["subject"] == "sub-alice"
        for item in data["external_identities"]["sso"]
    )
    role_audit = [
        item for item in data["audit_history"]
        if item.get("action") == "auth_user_roles"
    ]
    assert role_audit
    # 权限变更审计包含变更前后授权快照。
    assert "before" in role_audit[0]["detail"]
    assert role_audit[0]["detail"]["grants"][0]["role_id"] == "department_admin"

    bob_overview = client.get(
        "/authz/users/bob/overview", headers=_headers(),
    ).json()
    bob_projects = {
        item["resource_id"]: item["role"]
        for item in bob_overview["resource_grants"]["projects"]
    }
    bob_channels = {
        item["resource_id"]: item["role"]
        for item in bob_overview["resource_grants"]["channels"]
    }
    assert bob_projects == {project["id"]: "viewer"}
    assert bob_channels == {bot["id"]: "member"}
    assert bob_overview["user"]["user_id"] == bob["user_id"]

    # 单个资源的统一授权主体视图。
    proj_grants = client.get(
        f"/authz/resources/project/{project['id']}/grants", headers=_headers(),
    )
    assert proj_grants.status_code == 200, proj_grants.text
    items = {item["username"]: item for item in proj_grants.json()["items"]}
    assert items["alice"]["role"] == "owner"
    assert items["bob"]["role"] == "viewer"
    assert items["alice"]["display_name"] == "爱丽丝"

    channel_grants = client.get(
        f"/authz/resources/channel_account/{bot['id']}/grants", headers=_headers(),
    )
    assert channel_grants.status_code == 200
    channel_items = {item["username"]: item for item in channel_grants.json()["items"]}
    assert channel_items["alice"]["role"] == "owner"
    assert channel_items["bob"]["role"] == "member"

    assert client.get(
        "/authz/resources/project/NOPE/grants", headers=_headers(),
    ).status_code == 404
    assert client.get(
        "/authz/resources/unknown/x/grants", headers=_headers(),
    ).status_code == 400


def test_batch_import_departments_and_users(db):
    client = _client()
    _create_dept(client, "D-EXIST", "已有部门")
    _create_user(client, "existing", display_name="已有用户")

    payload = {
        "departments": [{"dept_id": "D-NEW", "name": "新部门"}],
        "users": [
            {
                "username": "new1",
                "password": "password-1",
                "role": "member",
                "display_name": "新用户一",
                "email": "n1@example.com",
                "department_ids": ["D-NEW"],
                "primary_department_id": "D-NEW",
                "position": "工程师",
            },
            {
                "username": "existing",
                "password": "password-1",
                "role": "member",
            },
            {
                "username": "new2",
                "password": "password-2",
                "role": "admin",
                "display_name": "新用户二",
                "department_ids": ["D-EXIST", "D-NEW"],
                "primary_department_id": "D-NEW",
            },
        ],
    }
    preview = client.post(
        "/auth/users/import", headers=_headers(),
        json={**payload, "dry_run": True},
    )
    assert preview.status_code == 200, preview.text
    result = preview.json()
    assert result["dry_run"] is True
    assert result["departments"] == {"created": 1, "updated": 0}
    assert result["users"] == {"created": 2, "skipped": 1}
    assert result["members"] == 2
    # 预览不落库。
    assert db.query(
        "SELECT COUNT(*) FROM department WHERE tenant_id='default' AND dept_id='D-NEW'"
    ) == [(0,)]
    assert db.query(
        "SELECT COUNT(*) FROM auth_user WHERE tenant_id='default' AND username IN ('new1','new2')"
    ) == [(0,)]

    applied = client.post(
        "/auth/users/import", headers=_headers(),
        json={**payload, "dry_run": False},
    )
    assert applied.status_code == 200, applied.text
    result = applied.json()
    assert result["departments"] == {"created": 1, "updated": 0}
    assert result["users"] == {"created": 2, "skipped": 1}
    assert db.query(
        "SELECT name FROM department WHERE tenant_id='default' AND dept_id='D-NEW'"
    ) == [("新部门",)]

    directory = {
        item["username"]: item
        for item in client.get("/auth/users", headers=_headers()).json()["items"]
    }
    assert directory["new1"]["display_name"] == "新用户一"
    assert [dep["dept_id"] for dep in directory["new1"]["departments"]] == ["D-NEW"]
    assert directory["new1"]["departments"][0]["position"] == "工程师"
    assert directory["new2"]["role"] == "admin"
    assert {dep["dept_id"] for dep in directory["new2"]["departments"]} == {
        "D-EXIST", "D-NEW",
    }
    assert next(
        dep for dep in directory["new2"]["departments"] if dep["is_primary"]
    )["dept_id"] == "D-NEW"
    assert directory["existing"]["display_name"] == "已有用户"

    # 非法批次：整批拒绝且不写入。
    bad = client.post(
        "/auth/users/import", headers=_headers(),
        json={
            "departments": [{"dept_id": "D-BAD", "name": "坏部门"}],
            "users": [{
                "username": "baduser",
                "password": "password-1",
                "role": "member",
                "department_ids": ["NO-SUCH"],
            }],
            "dry_run": False,
        },
    )
    assert bad.status_code == 400
    assert db.query(
        "SELECT COUNT(*) FROM department WHERE dept_id='D-BAD'"
    ) == [(0,)]
    assert db.query(
        "SELECT COUNT(*) FROM auth_user WHERE username='baduser'"
    ) == [(0,)]

    assert client.post(
        "/auth/users/import", headers=_headers(),
        json={
            "users": [{
                "username": "shortpw", "password": "123", "role": "member",
            }],
        },
    ).status_code == 400
    assert client.post(
        "/auth/users/import", headers=_headers(),
        json={
            "users": [
                {"username": "dup1", "password": "password-1", "role": "member"},
                {"username": "dup1", "password": "password-2", "role": "member"},
            ],
        },
    ).status_code == 400

    # 导入审计落库（不记录密码）。
    rows = db.query(
        "SELECT payload FROM audit_event "
        "WHERE event_type='admin_action' AND payload LIKE '%auth_user_import%'"
    )
    assert rows
    payload_text = "\n".join(str(row[0]) for row in rows)
    assert "new1" in payload_text and "password-1" not in payload_text
    assert json.loads(rows[0][0])["action"] == "auth_user_import"
