"""P2：渠道账号形态、归属与成员授权。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.channels.accounts import ChannelAccountStore
from cangqing_product.runtime.storage.db import Database

ADMIN = {"x-cq-user": "admin", "x-cq-role": "admin", "x-cq-tenant-id": "default"}
ALICE = {"x-cq-user": "alice", "x-cq-role": "member", "x-cq-tenant-id": "default"}
BOB = {"x-cq-user": "bob", "x-cq-role": "member", "x-cq-tenant-id": "default"}


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    database = Database(f"sqlite:///{tmp_path}/account-auth.db")
    database.init()
    return database


def test_account_modes_permissions_and_members(db):
    store = ChannelAccountStore(db)
    bot = store.create(
        "wecom", label="Alice 的机器人", owner_user_id="alice",
        employee_id="emp-1", enabled=False, mode="bot", visibility="private",
    )
    assert bot["mode"] == "bot"
    assert bot["visibility"] == "private"

    assert store.list_visible("bob") == []
    admin_items = store.list_visible("admin", is_admin=True)
    assert [item["id"] for item in admin_items] == [bot["id"]]
    assert admin_items[0]["permissions"]["can_manage"] is True

    owner_view = store.get_for_user(bot["id"], "alice")
    assert owner_view is not None
    assert owner_view["my_role"] == "owner"
    assert owner_view["permissions"]["can_manage_members"] is True

    store.update(bot["id"], visibility="shared")
    member = store.add_member(bot["id"], "bob", role="manager", granted_by="alice")
    assert member["role"] == "manager"
    bob_view = store.get_for_user(bot["id"], "bob")
    assert bob_view is not None
    assert bob_view["my_role"] == "manager"
    assert bob_view["permissions"]["can_operate"] is True
    assert bob_view["permissions"]["can_manage"] is False
    assert {item["user_id"] for item in store.list_members(bot["id"])} == {"alice", "bob"}

    app = store.create(
        "wecom", label="企业应用", employee_id="emp-1",
        enabled=False, mode="app", visibility="private",
    )
    assert app["mode"] == "app"
    assert app["visibility"] == "shared"
    assert app["owner_user_id"] is None
    bob_app = store.get_for_user(app["id"], "bob")
    assert bob_app is not None
    assert bob_app["my_role"] == "member"
    assert bob_app["permissions"]["can_use"] is True
    assert bob_app["permissions"]["can_manage"] is False

    assert store.remove_member(bot["id"], "alice") is False  # owner 不能移除
    assert store.remove_member(bot["id"], "bob") is True


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'account-api.db'}")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_AUTH_ENABLED", "0")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_RUNTIME_INPROCESS", "1")
    monkeypatch.setenv("CQ_CHANNEL_OUTBOX_INTERVAL", "0")
    Database().init()
    from cangqing_product.bff import create_app
    from cangqing_product.runtime.services.app import reset_channel_runtime

    reset_channel_runtime()
    application = create_app()
    yield application
    reset_channel_runtime()


def _create(client: TestClient, headers, **overrides):
    body = {
        "channel_name": "wecom",
        "label": overrides.pop("label", "机器人"),
        "employee_id": "",
        "enabled": False,
        "mode": "bot",
        "visibility": "private",
        **overrides,
    }
    return client.post("/api/channel-accounts", headers=headers, json=body)


def test_member_can_create_own_bot_but_not_app(app):
    with TestClient(app) as client:
        created = _create(client, ALICE, label="Alice 机器人")
        assert created.status_code == 200, created.text
        account = created.json()["account"]
        assert account["mode"] == "bot"
        assert account["owner_user_id"] == "alice"
        assert account["permissions"]["can_manage"] is True

        forbidden = _create(client, ALICE, mode="app", label="企业应用")
        assert forbidden.status_code == 403

        # 另一个成员看不到 Alice 的私有机器人
        listed = client.get("/api/channels", headers=BOB)
        assert listed.status_code == 200
        assert listed.json()["accounts"] == []


def test_admin_app_account_visible_to_members_but_not_manageable(app):
    with TestClient(app) as client:
        created = _create(
            client, ADMIN, mode="app", label="企业应用",
            credentials={"corp_id": "corp-1", "app_secret": "secret"},
        )
        assert created.status_code == 200, created.text
        app_id = created.json()["account"]["id"]

        listed = client.get("/api/channels", headers=ALICE)
        items = {item["id"]: item for item in listed.json()["accounts"]}
        assert app_id in items
        assert items[app_id]["mode"] == "app"
        assert items[app_id]["permissions"]["can_use"] is True
        assert items[app_id]["permissions"]["can_manage"] is False

        patch = client.patch(
            f"/api/channel-accounts/{app_id}", headers=ALICE, json={"label": "改名"}
        )
        assert patch.status_code == 403


def test_owner_and_manager_update_rules_and_member_api(app):
    with TestClient(app) as client:
        created = _create(client, ALICE, label="Alice 机器人")
        account_id = created.json()["account"]["id"]

        # owner 可以改配置
        owner_patch = client.patch(
            f"/api/channel-accounts/{account_id}", headers=ALICE,
            json={"label": "新名字", "visibility": "shared"},
        )
        assert owner_patch.status_code == 200, owner_patch.text
        assert owner_patch.json()["account"]["label"] == "新名字"

        # owner 添加 manager
        added = client.post(
            f"/api/channel-accounts/{account_id}/members", headers=ALICE,
            json={"user_id": "bob", "role": "manager"},
        )
        assert added.status_code == 200, added.text

        # manager 只能启停
        denied = client.patch(
            f"/api/channel-accounts/{account_id}", headers=BOB,
            json={"label": "越权改名"},
        )
        assert denied.status_code == 403
        toggled = client.patch(
            f"/api/channel-accounts/{account_id}", headers=BOB,
            json={"enabled": False},
        )
        assert toggled.status_code == 200, toggled.text

        members = client.get(
            f"/api/channel-accounts/{account_id}/members", headers=BOB
        )
        assert members.status_code == 200
        assert {item["user_id"] for item in members.json()["items"]} == {"alice", "bob"}

        removed = client.delete(
            f"/api/channel-accounts/{account_id}/members/bob", headers=ALICE
        )
        assert removed.status_code == 200
        assert client.get(
            f"/api/channel-accounts/{account_id}/members", headers=BOB
        ).status_code == 404
