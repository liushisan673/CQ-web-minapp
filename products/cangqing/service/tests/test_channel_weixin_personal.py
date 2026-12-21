"""微信个人号：只属于用户个人，仅个人级机器人且只能本人创建/绑定/管理。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.channels.manager import ChannelManager
from cangqing_product.runtime.channels.weixin import connect as weixin_connect
from cangqing_product.runtime.services.app import (
    build_component_app,
    reset_channel_runtime,
)
from cangqing_product.runtime.storage.db import Database

ADMIN = {"x-cq-user": "platform", "x-cq-role": "admin", "X-CQ-Tenant-ID": "default"}


def _headers(user: str, role: str = "member", tenant: str = "default") -> dict:
    return {"x-cq-user": user, "x-cq-role": role, "X-CQ-Tenant-ID": tenant}


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'weixin-personal.db'}")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_AUTH_USERS", "{}")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_TRUST_TENANT_HEADER", "1")
    monkeypatch.setenv("CQ_CHANNEL_OUTBOX_INTERVAL", "0")
    monkeypatch.setenv("CQ_RUNTIME_INPROCESS", "1")
    database = Database(tenant_id="default")
    database.init()
    database.execute(
        "INSERT INTO employee (tenant_id, id, name, pack_id, pack_version, status) "
        "VALUES ('default', 'emp-1', '员工', 'p', '1', 'active')"
    )
    reset_channel_runtime()
    yield database
    reset_channel_runtime()


def _create(channel: TestClient, headers: dict, **over):
    payload = {
        "channel_name": "weixin",
        "label": "微信机器人",
        "employee_id": "emp-1",
        "enabled": False,
        "mode": "bot",
        **over,
    }
    return channel.post("/channel-accounts", headers=headers, json=payload)


def test_weixin_personal_only_and_owner_bound(db, monkeypatch):
    kernel = TestClient(build_component_app("kernel"))
    users: dict[str, dict] = {}
    for name in ("alice", "bob"):
        resp = kernel.post(
            "/auth/users", headers=ADMIN,
            json={"username": name, "password": "password-1", "role": "member"},
        )
        assert resp.status_code == 200, resp.text
        users[name] = resp.json()["user"]
    channel = TestClient(build_component_app("channel"))
    alice = _headers("alice")

    # 微信个人号只能个人级机器人：公司级/部门级/自建应用均拒绝（管理员也不行）。
    assert _create(channel, ADMIN, scope="company").status_code == 400
    assert _create(
        channel, ADMIN, scope="department", department_id="D1",
    ).status_code == 400
    assert _create(channel, ADMIN, mode="app", scope="company").status_code == 400
    # 管理员不能替他人创建/绑定微信个人号。
    assert _create(channel, ADMIN, owner_user_id="bob").status_code == 403

    # 用户本人可创建多个个人微信机器人（无数量上限），归属规范为 auth_user.user_id。
    one_resp = _create(channel, alice, label="爱丽丝微信一")
    assert one_resp.status_code == 200, one_resp.text
    one = one_resp.json()["account"]
    assert one["scope"] == "personal" and one["mode"] == "bot"
    assert one["owner_user_id"] == users["alice"]["user_id"]
    two = _create(channel, alice, label="爱丽丝微信二").json()["account"]

    # 管理员/他人不能管理、删除或扫码绑定归属人的微信个人号。
    assert channel.patch(
        f"/channel-accounts/{one['id']}", headers=ADMIN, json={"label": "管理员改"},
    ).status_code == 403
    assert channel.delete(
        f"/channel-accounts/{one['id']}", headers=ADMIN,
    ).status_code == 403
    assert channel.post(
        f"/channel-accounts/{one['id']}/connect/start", headers=ADMIN, json={},
    ).status_code == 403
    assert channel.post(
        f"/channel-accounts/{one['id']}/connect/start",
        headers=_headers("bob"), json={},
    ).status_code == 404

    # 归属人不能把微信个人号改成公司级/部门级或转移归属。
    assert channel.patch(
        f"/channel-accounts/{one['id']}", headers=alice,
        json={"scope": "company"},
    ).status_code == 400
    assert channel.patch(
        f"/channel-accounts/{one['id']}", headers=alice,
        json={"owner_user_id": users["bob"]["user_id"]},
    ).status_code == 403
    patched = channel.patch(
        f"/channel-accounts/{one['id']}", headers=alice,
        json={"label": "爱丽丝微信（改）"},
    )
    assert patched.status_code == 200, patched.text

    # 归属人本人才可扫码绑定（mock 连接器，不访问真实微信）。
    async def fake_start(self, *, force=False, domain=None, **kw):
        return {
            "session_id": "sess-wx", "status": "pending",
            "qr_url": "https://qr.example/wx",
        }

    async def noop_reload(self, account_id):
        return None

    monkeypatch.setattr(weixin_connect.WeixinConnect, "start", fake_start)
    monkeypatch.setattr(ChannelManager, "reload_account", noop_reload)
    started = channel.post(
        f"/channel-accounts/{one['id']}/connect/start", headers=alice, json={},
    )
    assert started.status_code == 200, started.text
    assert started.json()["qr_url"] == "https://qr.example/wx"
    assert channel.post(
        f"/channel-accounts/{one['id']}/connect/poll", headers=ADMIN,
        json={"session_id": "sess-wx"},
    ).status_code == 403

    # 列表可见性：管理员列表不暴露他人个人微信机器人；本人能看到自己的多个机器人。
    admin_ids = {
        item["id"]
        for item in channel.get("/channels", headers=ADMIN).json()["accounts"]
    }
    assert one["id"] not in admin_ids
    alice_ids = {
        item["id"]
        for item in channel.get("/channels", headers=alice).json()["accounts"]
    }
    assert {one["id"], two["id"]} <= alice_ids

    # 授权只能由归属人操作；被授权用户只读、不能扫码/管理。
    assert channel.put(
        f"/channel-accounts/{one['id']}/grants", headers=ADMIN,
        json={"items": []},
    ).status_code == 404
    grants = channel.put(
        f"/channel-accounts/{one['id']}/grants", headers=alice,
        json={"items": [
            {"principal_type": "user", "principal_id": "bob", "role": "use"},
        ]},
    )
    assert grants.status_code == 200, grants.text
    bob_item = next(
        (
            item for item in channel.get(
                "/channels", headers=_headers("bob"),
            ).json()["accounts"]
            if item["id"] == one["id"]
        ),
        None,
    )
    assert bob_item is not None
    assert bob_item["permissions"]["can_connect"] is False
    assert bob_item["permissions"]["can_manage"] is False
    assert channel.patch(
        f"/channel-accounts/{one['id']}", headers=_headers("bob"),
        json={"label": "越权"},
    ).status_code == 403

    # 归属人可删除自己的微信个人号。
    assert channel.delete(
        f"/channel-accounts/{one['id']}", headers=alice,
    ).status_code == 200

    # 旧「渠道管理」后台入口不再允许管理员连接/配置微信。
    assert channel.post(
        "/channels/weixin/connect/start", headers=ADMIN, json={},
    ).status_code == 400
    assert channel.put(
        "/channels/weixin/config", headers=ADMIN,
        json={"enabled": True, "credentials": {"token": "wx-token"}},
    ).status_code == 400
