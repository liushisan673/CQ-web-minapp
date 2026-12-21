"""边界 1：渠道部门共享机器人作用域（company/department/personal）与统一授权。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.channels.accounts import (
    DEFAULT_UNAUTH_REPLY,
    ChannelAccountStore,
)
from cangqing_product.runtime.channels.base import ChannelEnvelope
from cangqing_product.runtime.channels.identity import UserIdentityStore
from cangqing_product.runtime.channels.inbox import RunnerInbox
from cangqing_product.runtime.channels.manager import ChannelManager
from cangqing_product.runtime.services.app import (
    build_component_app,
    reset_channel_runtime,
)
from cangqing_product.runtime.storage.db import Database

ADMIN = {"x-cq-user": "platform", "x-cq-role": "admin", "X-CQ-Tenant-ID": "default"}
OTHER_ADMIN = {"x-cq-user": "other-admin", "x-cq-role": "admin", "X-CQ-Tenant-ID": "tenant-b"}


def _headers(user: str, role: str = "member", tenant: str = "default") -> dict:
    return {"x-cq-user": user, "x-cq-role": role, "X-CQ-Tenant-ID": tenant}


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'scope.db'}")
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


def _kernel() -> TestClient:
    return TestClient(build_component_app("kernel"))


def _channel() -> TestClient:
    return TestClient(build_component_app("channel"))


def _setup_org(client: TestClient) -> dict[str, dict]:
    def dept(dept_id: str, name: str, **extra) -> None:
        resp = client.post(
            "/departments", headers=ADMIN,
            json={"dept_id": dept_id, "name": name, **extra},
        )
        assert resp.status_code == 200, resp.text

    def user(username: str, **extra) -> dict:
        resp = client.post(
            "/auth/users", headers=ADMIN,
            json={
                "username": username, "password": "password-1", "role": "member",
                **extra,
            },
        )
        assert resp.status_code == 200, resp.text
        return resp.json()["user"]

    def user_depts(username: str, dept_ids: list[str], primary: str = "") -> None:
        resp = client.put(
            f"/auth/users/{username}/departments", headers=ADMIN,
            json={"items": [
                {"dept_id": d, "is_primary": d == (primary or dept_ids[0])}
                for d in dept_ids
            ]},
        )
        assert resp.status_code == 200, resp.text

    def grant(username: str, items: list[dict]) -> None:
        resp = client.put(
            f"/authz/users/{username}/roles", headers=ADMIN,
            json={"items": items},
        )
        assert resp.status_code == 200, resp.text

    dept("D1", "研发部")
    dept("D1A", "研发一组", parent_id="D1")
    dept("D2", "市场部")
    users = {
        "dadmin": user("dadmin", display_name="部门管理员"),
        "amember": user("amember", display_name="研发成员"),
        "bmember": user("bmember", display_name="市场成员"),
        "alice": user("alice", display_name="爱丽丝"),
        "bob": user("bob", display_name="鲍勃"),
    }
    user_depts("dadmin", ["D1"])
    user_depts("amember", ["D1A"])
    user_depts("bmember", ["D2"])
    user_depts("alice", ["D1A"])
    user_depts("bob", ["D2"])
    grant("dadmin", [{
        "role_id": "department_admin",
        "scope_type": "department",
        "scope_id": "D1",
    }])
    return users


def _create(client: TestClient, headers: dict, **body) -> SimpleNamespace:
    payload = {
        "channel_name": "wecom",
        "label": body.pop("label", "机器人"),
        "employee_id": "emp-1",
        "enabled": False,
        "mode": "bot",
        **body,
    }
    resp = client.post("/channel-accounts", headers=headers, json=payload)
    return resp


def test_scope_crud_permissions_and_grants(db):
    kernel = _kernel()
    users = _setup_org(kernel)
    channel = _channel()
    dadmin = _headers("dadmin")

    # 租户管理员配置公司级应用与公司级机器人。
    app_resp = _create(
        channel, ADMIN, label="企业应用", mode="app",
        credentials={"corp_id": "corp-1", "app_secret": "s"},
    )
    assert app_resp.status_code == 200, app_resp.text
    company_app = app_resp.json()["account"]
    assert company_app["scope"] == "company" and company_app["mode"] == "app"

    company_bot_resp = _create(channel, ADMIN, label="公司机器人", scope="company")
    assert company_bot_resp.status_code == 200, company_bot_resp.text
    company_bot = company_bot_resp.json()["account"]
    assert company_bot["scope"] == "company"

    # 普通成员不能创建公司级 / 部门级账号；部门管理员可在授权部门及子部门创建。
    assert _create(channel, _headers("alice"), scope="company").status_code == 403
    dept_bot_resp = _create(
        channel, dadmin, label="研发共享", scope="department", department_id="D1",
    )
    assert dept_bot_resp.status_code == 200, dept_bot_resp.text
    dept_bot = dept_bot_resp.json()["account"]
    assert dept_bot["scope"] == "department" and dept_bot["department_id"] == "D1"
    assert dept_bot["visibility"] == "shared"
    sub_bot_resp = _create(
        channel, dadmin, label="一组共享", scope="department", department_id="D1A",
    )
    assert sub_bot_resp.status_code == 200, sub_bot_resp.text
    assert _create(
        channel, dadmin, label="越权部门", scope="department", department_id="D2",
    ).status_code == 403
    assert _create(
        channel, dadmin, label="越权公司", scope="company",
    ).status_code == 403

    # 列表可见性合并：公司级 + 部门授权范围 + 个人归属/授权。
    amember_items = {
        item["id"]: item
        for item in channel.get("/channels", headers=_headers("amember")).json()["accounts"]
    }
    assert {company_app["id"], company_bot["id"], dept_bot["id"], sub_bot_resp.json()["account"]["id"]} <= set(amember_items)
    assert amember_items[company_app["id"]]["permissions"]["can_use"] is True
    assert amember_items[company_app["id"]]["permissions"]["can_manage"] is False
    assert amember_items[dept_bot["id"]]["permissions"]["can_use"] is True

    bmember_items = {
        item["id"]: item
        for item in channel.get("/channels", headers=_headers("bmember")).json()["accounts"]
    }
    assert {company_app["id"], company_bot["id"]} <= set(bmember_items)
    assert dept_bot["id"] not in bmember_items

    dadmin_items = {
        item["id"]: item
        for item in channel.get("/channels", headers=dadmin).json()["accounts"]
    }
    assert dadmin_items[dept_bot["id"]]["permissions"]["can_manage"] is True
    assert dadmin_items[company_app["id"]]["permissions"]["can_manage"] is False
    assert bmember_items.keys() >= {company_app["id"], company_bot["id"]}

    # 越权操作：部门管理员不能改/删公司级账号，也不能动其他部门账号。
    assert channel.patch(
        f"/channel-accounts/{company_app['id']}", headers=dadmin,
        json={"label": "越权"},
    ).status_code == 403
    assert channel.delete(
        f"/channel-accounts/{company_app['id']}", headers=dadmin,
    ).status_code == 403
    other_dept = _create(
        channel, ADMIN, label="市场共享", scope="department", department_id="D2",
    ).json()["account"]
    assert channel.patch(
        f"/channel-accounts/{other_dept['id']}", headers=dadmin,
        json={"label": "越权"},
    ).status_code == 404
    assert channel.delete(
        f"/channel-accounts/{other_dept['id']}", headers=dadmin,
    ).status_code == 404

    # 部门管理员可编辑/删除授权部门内账号。
    patched = channel.patch(
        f"/channel-accounts/{dept_bot['id']}", headers=dadmin,
        json={"label": "研发共享机器人", "unauth_reply": "请联系管理员开通"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["account"]["label"] == "研发共享机器人"
    assert patched.json()["account"]["unauth_reply"] == "请联系管理员开通"

    # 普通成员自助创建个人机器人：owner 落库规范为 auth_user.user_id。
    forbid = _create(
        channel, _headers("alice"), label="代配他人", owner_user_id="bob",
    )
    assert forbid.status_code == 403
    personal_resp = _create(channel, _headers("alice"), label="爱丽丝机器人")
    assert personal_resp.status_code == 200, personal_resp.text
    personal = personal_resp.json()["account"]
    assert personal["scope"] == "personal"
    assert personal["owner_user_id"] == users["alice"]["user_id"]

    # 管理员代配 + 授权用户/部门（含子部门成员可用）。
    on_behalf = _create(
        channel, ADMIN, label="管理员代配", owner_user_id="bob",
    )
    assert on_behalf.status_code == 200, on_behalf.text
    proxy_bot = on_behalf.json()["account"]
    assert proxy_bot["owner_user_id"] == users["bob"]["user_id"]
    bob_items = {
        item["id"] for item in channel.get("/channels", headers=_headers("bob")).json()["accounts"]
    }
    assert proxy_bot["id"] in bob_items

    grants = channel.put(
        f"/channel-accounts/{proxy_bot['id']}/grants", headers=ADMIN,
        json={"items": [
            {"principal_type": "user", "principal_id": "alice", "role": "use"},
            {"principal_type": "department", "principal_id": "D1", "role": "manager"},
        ]},
    )
    assert grants.status_code == 200, grants.text
    grant_items = grants.json()["items"]
    assert {(g["principal_type"], g["principal_id"], g["role"]) for g in grant_items} == {
        ("user", users["alice"]["user_id"], "use"),
        ("department", "D1", "manager"),
    }
    amember_items = {
        item["id"]: item
        for item in channel.get("/channels", headers=_headers("amember")).json()["accounts"]
    }
    assert proxy_bot["id"] in amember_items
    bmember_items = {
        item["id"] for item in channel.get("/channels", headers=_headers("bmember")).json()["accounts"]
    }
    assert proxy_bot["id"] not in bmember_items

    # 移除单个授权主体（支持 query 参数）与整量替换。
    removed = channel.delete(
        f"/channel-accounts/{proxy_bot['id']}/grants",
        headers=ADMIN,
        params={"principal_type": "user", "principal_id": "alice"},
    )
    assert removed.status_code == 200, removed.text
    assert all(
        item["principal_type"] == "department"
        for item in removed.json()["items"]
    )
    replace = channel.put(
        f"/channel-accounts/{proxy_bot['id']}/grants", headers=ADMIN,
        json={"items": []},
    )
    assert replace.status_code == 200 and replace.json()["items"] == []
    assert channel.put(
        f"/channel-accounts/{proxy_bot['id']}/grants", headers=_headers("alice"),
        json={"items": []},
    ).status_code in (403, 404)  # alice 已无授权

    # 外租户不可见且不可操作。
    assert channel.get("/channels", headers=OTHER_ADMIN).json()["accounts"] == []
    assert channel.patch(
        f"/channel-accounts/{company_bot['id']}", headers=OTHER_ADMIN,
        json={"label": "跨租户"},
    ).status_code == 404
    assert channel.delete(
        f"/channel-accounts/{company_bot['id']}", headers=OTHER_ADMIN,
    ).status_code == 404

    # 部门管理员可删除授权部门内账号。
    assert channel.delete(
        f"/channel-accounts/{dept_bot['id']}", headers=dadmin,
    ).status_code == 200


def test_account_connect_routes_scope_and_credentials(db, monkeypatch):
    kernel = _kernel()
    users = _setup_org(kernel)
    channel = _channel()
    store = ChannelAccountStore(Database(tenant_id="default"))
    personal = store.create(
        "feishu", label="爱丽丝飞书", owner_user_id="alice", employee_id="emp-1",
        enabled=False, mode="bot", scope="personal",
    )
    company = store.create(
        "feishu", label="公司飞书", employee_id="emp-1", enabled=False,
        mode="bot", scope="company",
    )
    wecom = store.create(
        "wecom", label="爱丽丝企微", owner_user_id="alice", employee_id="emp-1",
        enabled=False, mode="bot", scope="personal",
    )

    from cangqing_product.runtime.channels.feishu import connect as feishu_connect

    async def fake_start(self, *, force=False, domain=None, **kw):
        return {"session_id": "sess-1", "status": "pending", "qr_url": "https://qr.example/1"}

    async def fake_poll(self, session_id, **kw):
        self.config.upsert(
            "feishu", enabled=True,
            credentials={"app_id": "cli_alice", "app_secret": "sec_alice", "domain": "feishu"},
        )
        return {"session_id": session_id, "status": "succeeded", "message": "飞书已连接。"}

    async def fake_cancel(self, session_id):
        return {"session_id": session_id, "status": "cancelled"}

    async def noop_reload(self, account_id):
        return None

    monkeypatch.setattr(feishu_connect.FeishuConnect, "start", fake_start)
    monkeypatch.setattr(feishu_connect.FeishuConnect, "poll", fake_poll)
    monkeypatch.setattr(feishu_connect.FeishuConnect, "cancel", fake_cancel)
    monkeypatch.setattr(ChannelManager, "reload_account", noop_reload)

    alice = _headers("alice")
    started = channel.post(
        f"/channel-accounts/{personal['id']}/connect/start", headers=alice, json={},
    )
    assert started.status_code == 200, started.text
    assert started.json()["session_id"] == "sess-1"
    polled = channel.post(
        f"/channel-accounts/{personal['id']}/connect/poll", headers=alice,
        json={"session_id": "sess-1"},
    )
    assert polled.status_code == 200 and polled.json()["status"] == "succeeded"
    creds = store.account_credentials(personal["id"])
    assert creds["app_id"] == "cli_alice" and creds["app_secret"] == "sec_alice"
    # 连接结果只写入该账号凭据，不写 legacy channel_config。
    from cangqing_product.runtime.channels.config import ChannelConfigStore

    assert ChannelConfigStore(Database(tenant_id="default")).get("feishu") is None
    assert store.account_credentials(company["id"]) == {}

    # 非管理员只能操作自己的个人账号：他人账号 404，公司级可用但不可连接 403。
    assert channel.post(
        f"/channel-accounts/{personal['id']}/connect/start",
        headers=_headers("bob"), json={},
    ).status_code == 404
    assert channel.post(
        f"/channel-accounts/{company['id']}/connect/start",
        headers=alice, json={},
    ).status_code == 403
    # 管理员可代为操作任意账号连接。
    assert channel.post(
        f"/channel-accounts/{personal['id']}/connect/start",
        headers=ADMIN, json={},
    ).status_code == 200
    assert channel.post(
        f"/channel-accounts/{personal['id']}/connect/cancel", headers=alice,
        json={"session_id": "sess-1"},
    ).status_code == 200
    # 使用凭据连接的渠道不支持扫码连接。
    assert channel.post(
        f"/channel-accounts/{wecom['id']}/connect/start", headers=alice, json={},
    ).status_code == 400
    assert store.get(personal["id"])["owner_user_id"] == users["alice"]["user_id"]


def test_inbound_authz_blocks_unbound_and_unauthorized(db, monkeypatch):
    kernel = _kernel()
    users = _setup_org(kernel)
    database = Database(tenant_id="default")
    store = ChannelAccountStore(database)
    identity = UserIdentityStore(database)
    identity.bind("wecom", "ext-alice", "alice")
    identity.bind("wecom", "ext-amember", "amember")
    identity.bind("wecom", "ext-bmember", "bmember")

    personal = store.create(
        "wecom", label="爱丽丝机器人", owner_user_id="alice", employee_id="emp-1",
        enabled=False, mode="bot", scope="personal",
    )
    dept_bot = store.create(
        "wecom", label="研发共享", employee_id="emp-1", enabled=False,
        mode="bot", scope="department", department_id="D1",
        unauth_reply="该机器人仅研发部可用",
    )

    calls: list[dict] = []

    class Runner:
        def __init__(self) -> None:
            self.db = database
            self.tenant_id = "default"

        async def run(self, employee_id, text, **kwargs):
            calls.append({"employee_id": employee_id, "text": text, **kwargs})
            return SimpleNamespace(
                final_text="回复", session_id=None, attachments=[],
            )

    inbox = RunnerInbox(Runner(), identity_store=identity)

    async def ask(sender: str, account_id: str, channel_name: str = "wecom"):
        return await inbox(
            "emp-1",
            ChannelEnvelope(
                channel=channel_name,
                chat_id="chat-1",
                sender=sender,
                content="你好",
                raw={"account_id": account_id},
            ),
        )

    # 未绑定外部用户：不触发智能体，返回账号默认提示语并留 permission_denied 审计。
    result = asyncio.run(ask("ext-unknown", personal["id"]))
    assert not calls
    assert result.final_text == DEFAULT_UNAUTH_REPLY
    assert result.status == "permission_denied"

    # 未授权成员访问部门共享机器人：返回账号配置的统一提示语。
    result = asyncio.run(ask("ext-bmember", dept_bot["id"]))
    assert not calls
    assert result.final_text == "该机器人仅研发部可用"

    # 四渠道未绑定用户均不触发智能体。
    for channel_name in ("wecom", "feishu", "dingtalk", "weixin"):
        account = store.create(
            channel_name, label=f"{channel_name} 公司", employee_id="emp-1",
            enabled=False, mode="bot", scope="company",
        )
        anonymous = asyncio.run(ask("ext-unbound", account["id"], channel_name))
        assert anonymous.final_text == DEFAULT_UNAUTH_REPLY
    assert not calls

    rows = database.query(
        "SELECT payload FROM audit_event WHERE event_type = 'permission_denied' "
        "AND tenant_id = 'default'"
    )
    assert len(rows) >= 6
    assert any("channel_account_unauthorized" in str(row[0]) for row in rows)

    # 已绑定 owner：正常进入智能体。
    result = asyncio.run(ask("ext-alice", personal["id"]))
    assert calls and calls[0]["user_id"] == "alice"
    assert result.final_text == "回复"

    # 部门及子部门成员可使用、被授权部门可使用。
    result = asyncio.run(ask("ext-amember", dept_bot["id"]))
    assert len(calls) == 2

    store.set_grants(
        personal["id"],
        [{"principal_type": "department", "principal_id": "D1", "role": "use"}],
        granted_by="bob",
    )
    result = asyncio.run(ask("ext-amember", personal["id"]))
    assert len(calls) == 3
    # 停用账号用户不可用。
    disabled = store.create(
        "wecom", label="停用用户机器人", owner_user_id="bob", employee_id="emp-1",
        enabled=False, mode="bot", scope="personal",
    )
    database.execute(
        "UPDATE auth_user SET status = 'disabled' WHERE tenant_id = 'default' "
        "AND username = 'bob'"
    )
    identity.bind("wecom", "ext-bob", "bob")
    result = asyncio.run(ask("ext-bob", disabled["id"]))
    assert result.final_text == DEFAULT_UNAUTH_REPLY
    assert len(calls) == 3


def test_outbound_messages_allow_usable_account_members(db):
    kernel = _kernel()
    users = _setup_org(kernel)
    channel = _channel()
    alice = _headers("alice")
    bob = _headers("bob")
    created = _create(
        channel, alice, label="爱丽丝机器人", channel_name="wecom",
    )
    assert created.status_code == 200, created.text
    account_id = created.json()["account"]["id"]

    ok = channel.post(
        "/channels/wecom/messages", headers=alice,
        json={"chat_id": "chat-1", "content": "hello", "account_id": account_id},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["message"]["account_id"] == account_id

    denied = channel.post(
        "/channels/wecom/messages", headers=bob,
        json={"chat_id": "chat-1", "content": "hello", "account_id": account_id},
    )
    assert denied.status_code == 403
    denied_no_account = channel.post(
        "/channels/wecom/messages", headers=bob,
        json={"chat_id": "chat-1", "content": "hello"},
    )
    assert denied_no_account.status_code == 403

    # 管理员授权 use 后可用；部门授权 D2 后同部门成员也可用。
    granted = channel.put(
        f"/channel-accounts/{account_id}/grants", headers=alice,
        json={"items": [
            {"principal_type": "user", "principal_id": "bob", "role": "use"},
        ]},
    )
    assert granted.status_code == 200, granted.text
    assert channel.post(
        "/channels/wecom/messages", headers=bob,
        json={"chat_id": "chat-1", "content": "hello", "account_id": account_id},
    ).status_code == 200
    assert channel.post(
        "/channels/wecom/messages", headers=bob,
        json={"chat_id": "chat-1", "content": "hello"},
    ).status_code == 200

    # 管理员保留 legacy 无账号出站能力。
    assert channel.post(
        "/channels/wecom/messages", headers=ADMIN,
        json={"chat_id": "chat-1", "content": "legacy"},
    ).status_code == 200
