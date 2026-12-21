"""P3 第 3 步：外部平台 union_id/部门映射 + 资源 username/user_id 兼容读取。"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.channels.accounts import ChannelAccountStore
from cangqing_product.runtime.channels.identity import UserIdentityStore
from cangqing_product.runtime.kernel import channel_sessions
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.runner.sessions import get_or_create_session
from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database

NOW = datetime.now(timezone.utc).isoformat()


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/step3.db")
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


def _insert_user(db: Database, username: str, user_id: str) -> None:
    db.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at, user_id, display_name, source) "
        "VALUES ('default', ?, 'x', 'member', 'active', ?, ?, ?, ?, 'local')",
        (username, NOW, NOW, user_id, username),
    )


def _headers(user: str = "platform", role: str = "admin") -> dict:
    return {"x-cq-user": user, "x-cq-role": role, "X-CQ-Tenant-ID": "default"}


def test_external_union_id_and_department_mapping_api(db):
    _insert_user(db, "alice", "uid-alice")
    store = UserIdentityStore(db)
    store.bind(
        "wecom", "ext-openid-1", "alice",
        external_union_id="union-alice-1",
    )
    bindings = store.list_bindings("wecom")
    assert bindings[0]["external_union_id"] == "union-alice-1"
    assert bindings[0]["user_id"] == "uid-alice"
    # 同一 union_id 下不同 open_id 兜底命中已绑定用户。
    assert store.resolve_external(
        "wecom", "ext-openid-other", external_union_id="union-alice-1",
    ) == "alice"
    # 新观察到的外部身份带上 union_id，后续可直接通过 union 识别。
    assert store.resolve_external(
        "feishu", "open-new", external_union_id="union-bob-1",
    ) == "anon:feishu:open-new"
    observed = [
        item for item in store.list_bindings("feishu")
        if item["external_user_id"] == "open-new"
    ]
    assert observed[0]["external_union_id"] == "union-bob-1"

    from cangqing_product.runtime.storage.org import create_department

    create_department("default", "D1", "研发部")
    client = TestClient(build_component_app("channel"))
    bound = client.put(
        "/channel-departments/bind", headers=_headers(),
        json={"channel": "wecom", "external_dept_id": "ext-d1", "department_id": "D1"},
    )
    assert bound.status_code == 200, bound.text
    assert bound.json()["binding"]["department_name"] == "研发部"
    assert store.resolve_department("wecom", "ext-d1") == "D1"
    listed = client.get("/channel-departments", headers=_headers()).json()["items"]
    assert [(item["channel"], item["external_dept_id"], item["department_id"])
            for item in listed] == [("wecom", "ext-d1", "D1")]

    assert client.put(
        "/channel-departments/bind", headers=_headers(),
        json={"channel": "wecom", "external_dept_id": "ext-x", "department_id": "NOPE"},
    ).status_code == 404
    assert client.put(
        "/channel-departments/bind", headers=_headers(),
        json={"channel": "web", "external_dept_id": "ext-d1", "department_id": "D1"},
    ).status_code == 400
    assert client.delete(
        "/channel-departments/wecom/ext-d1", headers=_headers(),
    ).status_code == 200
    assert store.resolve_department("wecom", "ext-d1") == ""
    assert client.delete(
        "/channel-departments/wecom/ext-d1", headers=_headers(),
    ).status_code == 404


def test_project_and_channel_accounts_accept_both_username_and_user_id(db):
    _insert_user(db, "alice", "uid-alice")
    _insert_user(db, "bob", "uid-bob")

    # 项目：owner/member 可能存 username 或 user_id，ACL 双向兼容。
    projects = ProjectStore(db)
    project = projects.create(name="兼容项目", employee_id="emp-1", owner_id="alice")
    assert projects.role(project["id"], "uid-alice") == "owner"
    projects.add_member(project["id"], "uid-bob", role="viewer")
    assert projects.role(project["id"], "bob") == "viewer"
    updated = projects.update_member_role(project["id"], "bob", "member")
    assert updated["user_id"] == "uid-bob"
    assert projects.role(project["id"], "bob") == "member"
    assert projects.remove_member(project["id"], "bob") is True
    assert projects.role(project["id"], "uid-bob") is None

    project2 = projects.create(name="反向兼容", employee_id="emp-1", owner_id="uid-alice")
    assert projects.role(project2["id"], "alice") == "owner"

    # 渠道账号：owner/member 同样双向兼容。
    accounts = ChannelAccountStore(db)
    bot = accounts.create(
        "wecom", label="Alice 机器人", owner_user_id="alice",
        employee_id="emp-1", enabled=False, mode="bot", visibility="private",
    )
    owner_view = accounts.get_for_user(bot["id"], "uid-alice")
    assert owner_view is not None and owner_view["my_role"] == "owner"
    assert [item["id"] for item in accounts.list_visible("uid-alice")] == [bot["id"]]
    accounts.add_member(bot["id"], "uid-bob", role="member")
    bob_view = accounts.get_for_user(bot["id"], "bob")
    assert bob_view is not None and bob_view["my_role"] == "member"
    assert accounts.remove_member(bot["id"], "bob") is True

    bot2 = accounts.create(
        "wecom", label="Alice 机器人2", owner_user_id="uid-alice",
        employee_id="emp-1", enabled=False, mode="bot", visibility="private",
    )
    assert accounts.get_for_user(bot2["id"], "alice")["my_role"] == "owner"


def test_channel_sessions_visibility_accepts_both_user_identifiers(db):
    _insert_user(db, "alice", "uid-alice")
    _insert_user(db, "bob", "uid-bob")
    accounts = ChannelAccountStore(db)
    bot = accounts.create(
        "wecom", label="Alice 机器人", owner_user_id="uid-alice",
        employee_id="emp-1", enabled=False, mode="bot", visibility="private",
    )
    # 账号 owner 存 user_id，用 username 也能判定可见。
    assert channel_sessions.account_visible(db, "default", bot["id"], "alice") is True

    session_a = get_or_create_session(
        db, "emp-1", "wecom", "chat-a", "ext-a",
        tenant_id="default", account_id=bot["id"], chat_type="single",
    )
    # 会话 user_id 存 username，用 user_id 访问可见。
    db.execute(
        "UPDATE session SET user_id = ? WHERE id = ?",
        ("alice", session_a),
    )
    assert channel_sessions.session_visible(db, "default", session_a, "uid-alice") is not None

    session_b = get_or_create_session(
        db, "emp-1", "wecom", "chat-b", "ext-b",
        tenant_id="default", account_id=bot["id"], chat_type="single",
    )
    # 会话 user_id 存 user_id，用 username 访问可见。
    db.execute(
        "UPDATE session SET user_id = ? WHERE id = ?",
        ("uid-bob", session_b),
    )
    assert channel_sessions.session_visible(db, "default", session_b, "bob") is not None
    listed = channel_sessions.list_channel_sessions(
        db, "default", "bob", account_id=bot["id"],
    )["items"]
    assert any(item["id"] == session_b for item in listed)
