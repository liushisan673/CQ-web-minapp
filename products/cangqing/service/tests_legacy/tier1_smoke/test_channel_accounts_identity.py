"""渠道多实例与统一身份回归（docs/42 §6.6）。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from cangqing_product.runtime.channels.accounts import ChannelAccountStore
from cangqing_product.runtime.channels.config import ChannelConfigStore
from cangqing_product.runtime.channels.identity import UserIdentityStore
from cangqing_product.runtime.channels.inbox import RunnerInbox
from cangqing_product.runtime.channels.manager import ChannelManager
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    database = Database(f"sqlite:///{tmp_path}/channels.db")
    database.init()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES ('e1', '员工一', 'p', '1', 'active', '{}')"
    )
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES ('e2', '员工二', 'p', '1', 'active', '{}')"
    )
    return database


def test_credentials_encrypted_and_employee_binding_injected(db):
    store = ChannelAccountStore(db)
    account = store.create(
        "wecom", label="销售企微", employee_id="e2",
        credentials={"bot_id": "bot-1", "secret": "very-secret"},
    )
    assert account["credential_keys"] == ["bot_id", "secret"]
    assert "credentials" not in account
    raw = db.query(
        "SELECT credentials FROM channel_account WHERE id = ?", (account["id"],)
    )[0][0]
    assert "very-secret" not in raw
    runtime = store.runtime_credentials(account["id"])
    assert runtime["employee_id"] == "e2"
    assert runtime["secret"] == "very-secret"

    updated = store.update(account["id"], enabled=False)
    assert updated is not None and updated["enabled"] is False
    # 只改开关时保留密文与凭据。
    assert store.runtime_credentials(account["id"])["secret"] == "very-secret"
    store.update(account["id"], credentials={"secret": "rotated"})
    rotated = store.runtime_credentials(account["id"])
    assert rotated["secret"] == "rotated" and rotated["bot_id"] == "bot-1"
    store.update(account["id"], credentials={}, keep_old_credentials=False)
    assert store.runtime_credentials(account["id"])["employee_id"] == "e2"
    assert "secret" not in store.runtime_credentials(account["id"])
    assert store.delete(account["id"]) is True
    assert store.get(account["id"]) is None


def test_account_cross_tenant_direct_id_is_invisible(db):
    from cangqing_product.runtime.storage.tenant import tenant_scope

    with tenant_scope("tenant-a"):
        store_a = ChannelAccountStore(Database(db.url, tenant_id="tenant-a"))
        account = store_a.create(
            "wecom", label="A 私有", employee_id="e1",
            credentials={"secret": "a-secret"},
        )
    with tenant_scope("tenant-b"):
        store_b = ChannelAccountStore(Database(db.url, tenant_id="tenant-b"))
        assert store_b.list() == []
        assert store_b.get(account["id"]) is None
        assert store_b.runtime_credentials(account["id"]) == {}
        assert store_b.update(account["id"], label="越权改名") is None
        assert store_b.delete(account["id"]) is False
    with tenant_scope("tenant-a"):
        store_a = ChannelAccountStore(Database(db.url, tenant_id="tenant-a"))
        assert store_a.get(account["id"])["label"] == "A 私有"
        assert store_a.runtime_credentials(account["id"])["secret"] == "a-secret"


def test_external_identity_observation_binding_and_isolation(db):
    identity = UserIdentityStore(db)
    anonymous = identity.resolve_external("wecom", "zhangsan")
    assert anonymous == "anon:wecom:zhangsan"
    pending = identity.list_bindings("wecom")
    assert len(pending) == 1 and pending[0]["user_id"] == ""

    identity.bind("wecom", "zhangsan", "local-user", display_name="张三")
    assert identity.resolve_external("wecom", "zhangsan") == "local-user"
    assert identity.resolve_external("feishu", "zhangsan") == "anon:feishu:zhangsan"
    assert {u["id"] for u in identity.list_app_users()} == {"local-user"}


def test_inbox_uses_unified_identity_for_external_only(db):
    calls = []

    class Runner:
        async def run(self, employee_id, text, **kwargs):
            calls.append((employee_id, text, kwargs))
            return SimpleNamespace(final_text=None)

    identity = UserIdentityStore(db)
    identity.bind("wecom", "external-1", "local-1")
    inbox = RunnerInbox(Runner(), identity_store=identity)

    async def scenario():
        from cangqing_product.runtime.channels.base import ChannelEnvelope

        await inbox("e1", ChannelEnvelope(
            channel="wecom", chat_id="c1", sender="external-1", content="你好"
        ))
        await inbox("e1", ChannelEnvelope(
            channel="web", chat_id="c2", sender="web-user", content="你好"
        ))

    asyncio.run(scenario())
    assert calls[0][2]["user_id"] == "local-1"
    assert calls[1][2]["user_id"] == "web-user"


def test_manager_instances_independent_and_reload(monkeypatch, db):
    """不建立真实连接：用假运行时验证同类型账号 key 与停用隔离。"""
    import cangqing_product.runtime.channels.manager as manager_module

    started: list[str] = []
    stopped: list[str] = []

    class FakeRuntime:
        def __init__(self, inbox, credentials):
            self.credentials = credentials
            self.employee_id = credentials.get("employee_id")

        async def start(self):
            started.append(self.employee_id)

        async def stop(self):
            stopped.append(self.employee_id)

    monkeypatch.setattr(manager_module, "RUNTIME_READY", {"wecom"})
    monkeypatch.setattr(manager_module, "load_runtime", lambda _path: FakeRuntime)
    config = ChannelConfigStore(db)
    manager = ChannelManager(db, runner=object(), config=config)
    # 避免 discover_plugins 影响：只保留 wecom。
    manager.plugins = {"wecom": SimpleNamespace(runtime="fake")}
    a1 = manager.accounts.create("wecom", label="A", employee_id="e1",
                                 credentials={"bot_id": "a"})
    a2 = manager.accounts.create("wecom", label="B", employee_id="e2",
                                 credentials={"bot_id": "b"})

    async def scenario():
        await manager.start_all()
        assert set(manager.channels) == {
            f"account:{a1['id']}", f"account:{a2['id']}"
        }
        await manager.stop_account(a1["id"])
        assert f"account:{a1['id']}" not in manager.channels
        assert f"account:{a2['id']}" in manager.channels
        await manager.stop_all()

    asyncio.run(scenario())
    assert started == ["e1", "e2"]
    assert stopped == ["e1", "e2"]


def test_channel_employee_fallback_is_tenant_scoped(db):
    now = "2026-01-01T00:00:00+00:00"
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config, created_at, "
        "updated_at, tenant_id) VALUES ('other-first', '其他租户', 'pack', '1', 'active', '{}', ?, ?, 'tenant-b')",
        (now, now),
    )
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config, created_at, "
        "updated_at, tenant_id) VALUES ('own-first', '本租户', 'pack', '1', 'active', '{}', ?, ?, 'default')",
        (now, now),
    )
    manager = ChannelManager(db, runner=object(), config=ChannelConfigStore(db))
    resolved = manager._resolve_employee("wecom", {})
    assert resolved["employee_id"] == "own-first"
    other = manager._resolve_employee("wecom", {"tenant_id": "tenant-b"})
    assert other["employee_id"] == "own-first"  # 凭据里的租户字段不覆盖数据库上下文
    db_b = db.for_tenant("tenant-b")
    manager_b = ChannelManager(db_b, runner=object(), config=ChannelConfigStore(db_b))
    assert manager_b._resolve_employee("wecom", {})["employee_id"] == "other-first"


def test_hung_channel_stop_does_not_block_account_control(monkeypatch, db):
    """外部 SDK 停止超时时，实例先摘除，管理操作不被无限阻塞。"""
    import time

    import cangqing_product.runtime.channels.manager as manager_module

    release_stop = None
    stop_entered = None

    class HungStopRuntime:
        def __init__(self, inbox, credentials):
            pass

        async def start(self):
            return None

        async def stop(self):
            assert stop_entered is not None
            stop_entered.set()
            assert release_stop is not None
            await release_stop.wait()

    monkeypatch.setenv("CQ_CHANNEL_STOP_TIMEOUT", "0.1")
    monkeypatch.setattr(manager_module, "RUNTIME_READY", {"wecom"})
    monkeypatch.setattr(manager_module, "load_runtime", lambda _path: HungStopRuntime)
    manager = ChannelManager(db, runner=object(), config=ChannelConfigStore(db))
    manager.plugins = {"wecom": SimpleNamespace(runtime="fake")}
    account = manager.accounts.create(
        "wecom", label="停止超时", employee_id="e1", credentials={"bot_id": "a"}
    )

    async def scenario():
        nonlocal release_stop, stop_entered
        release_stop = asyncio.Event()
        stop_entered = asyncio.Event()
        await manager.start_account(account["id"])
        started_at = time.monotonic()
        await asyncio.wait_for(manager.stop_account(account["id"]), timeout=1.0)
        assert time.monotonic() - started_at < 0.8
        assert f"account:{account['id']}" not in manager.channels
        assert stop_entered.is_set()
        assert len(manager._detached_stops) == 1
        detached = list(manager._detached_stops)
        release_stop.set()
        await asyncio.gather(*detached)
        await asyncio.sleep(0)
        assert not manager._detached_stops

    asyncio.run(scenario())


def test_channel_runtime_employee_fallback_is_tenant_scoped(tmp_path, monkeypatch):
    """未绑定员工时不能回退到其他租户的第一个 active 员工。"""
    from cangqing_product.runtime.channels.dingtalk.runtime import _first_active_employee as dingtalk
    from cangqing_product.runtime.channels.feishu.runtime import _first_active_employee as feishu
    from cangqing_product.runtime.channels.wecom.runtime import _first_active_employee as wecom
    from cangqing_product.runtime.channels.weixin.runtime import _first_active_employee as weixin
    from cangqing_product.runtime.storage.tenant import tenant_scope

    url = f"sqlite:///{tmp_path}/channel-fallback.db"
    database = Database(url)
    database.init()
    database.execute(
        "INSERT INTO employee (tenant_id, id, name, pack_id, pack_version, status, "
        "config, created_at, updated_at) "
        "VALUES ('tenant-b','emp-b','B','p','1','active','{}','2026-01-01','2026-01-01')"
    )
    monkeypatch.setenv("CQ_DB_URL", url)

    with tenant_scope("tenant-a"):
        assert [fn() for fn in (wecom, feishu, dingtalk, weixin)] == [""] * 4
    with tenant_scope("tenant-b"):
        assert [fn() for fn in (wecom, feishu, dingtalk, weixin)] == ["emp-b"] * 4
