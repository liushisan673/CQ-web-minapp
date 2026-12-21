"""外部渠道会话按对话聚合（渠道 + 账号 + chat_id）与出站落会话。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from cangqing_product.runtime.channels.accounts import ChannelAccountStore
from cangqing_product.runtime.channels.outbox import (
    ChannelOutboxStore,
    dispatch_outbox_row,
)
from cangqing_product.runtime.kernel.channel_sessions import record_outbound_message
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.runner.sessions import get_or_create_session
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    database = Database(f"sqlite:///{tmp_path}/external-sessions.db")
    database.init()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status) "
        "VALUES ('emp-1', '员工', 'p', '1', 'active')"
    )
    return database


def _accounts(db):
    store = ChannelAccountStore(db)
    bot_a = store.create(
        "wecom", label="机器人 A", owner_user_id="alice",
        employee_id="emp-1", enabled=True, mode="bot", visibility="private",
    )
    bot_b = store.create(
        "wecom", label="机器人 B", owner_user_id="alice",
        employee_id="emp-1", enabled=True, mode="bot", visibility="private",
    )
    return bot_a, bot_b


def test_external_session_is_conversation_scoped(db):
    bot_a, bot_b = _accounts(db)
    # 同一群里的两位发言人共享同一会话（不再按 user_id 拆成多个会话）
    group_first = get_or_create_session(
        db, "emp-1", "wecom", "group-1", "ext-alice", tenant_id="default",
        account_id=bot_a["id"], chat_type="group",
    )
    group_second = get_or_create_session(
        db, "emp-1", "wecom", "group-1", "ext-bob", tenant_id="default",
        account_id=bot_a["id"], chat_type="group",
    )
    assert group_second == group_first

    # 外部身份重新绑定（user_id 变化）仍复用同一会话
    rebound = get_or_create_session(
        db, "emp-1", "wecom", "group-1", "alice", tenant_id="default",
        account_id=bot_a["id"], chat_type="group",
    )
    assert rebound == group_first

    # 不同外部会话各自独立
    other_chat = get_or_create_session(
        db, "emp-1", "wecom", "group-2", "ext-alice", tenant_id="default",
        account_id=bot_a["id"], chat_type="group",
    )
    assert other_chat != group_first

    # 同一 chat_id 在不同渠道账号下互不串会话
    other_account = get_or_create_session(
        db, "emp-1", "wecom", "group-1", "ext-alice", tenant_id="default",
        account_id=bot_b["id"], chat_type="group",
    )
    assert other_account not in (group_first, other_chat)
    rows = db.query("SELECT id, account_id, chat_type FROM session")
    assert len(rows) == 3
    assert {str(row[1]) for row in rows} == {bot_a["id"], bot_b["id"]}


def test_external_session_adopts_legacy_row_without_account(db):
    bot_a, _bot_b = _accounts(db)
    legacy = get_or_create_session(
        db, "emp-1", "weixin", "peer-1", "anon:weixin:peer-1", tenant_id="default",
        chat_type="single",
    )
    adopted = get_or_create_session(
        db, "emp-1", "weixin", "peer-1", "admin", tenant_id="default",
        account_id=bot_a["id"], chat_type="single",
    )
    assert adopted == legacy
    rows = db.query(
        "SELECT account_id, chat_type FROM session WHERE id = ?", (legacy,)
    )
    assert rows[0][0] == bot_a["id"]
    assert rows[0][1] == "single"


def test_web_session_keeps_user_scoped_behavior(db):
    first = get_or_create_session(
        db, "emp-1", "web", "same-chat", "alice", tenant_id="default",
    )
    second = get_or_create_session(
        db, "emp-1", "web", "same-chat", "bob", tenant_id="default",
    )
    assert first != second


def test_outbound_message_creates_and_reuses_external_session(db):
    bot_a, bot_b = _accounts(db)
    session_id = record_outbound_message(
        db, "default", channel="wecom", chat_id="peer-x",
        content="主动通知", account_id=bot_a["id"], created_by="alice",
    )
    assert session_id
    rows = db.query(
        "SELECT channel, chat_id, account_id, user_id FROM session WHERE id = ?",
        (session_id,),
    )
    assert rows[0][0] == "wecom"
    assert rows[0][1] == "peer-x"
    assert rows[0][2] == bot_a["id"]
    assert rows[0][3] == "alice"
    messages = ProjectStore(db, tenant_id="default").messages(session_id)
    assert [(item["role"], item["content"]) for item in messages] == [
        ("assistant", "主动通知"),
    ]
    meta = messages[0]["meta"]
    assert meta["entry"] == "channel"
    assert meta["direction"] == "outbound"
    assert meta["account_id"] == bot_a["id"]

    # 再次发送复用同一会话
    again = record_outbound_message(
        db, "default", channel="wecom", chat_id="peer-x",
        content="第二条通知", account_id=bot_a["id"], created_by="bob",
    )
    assert again == session_id

    # 入站消息（不同发言人字段）也落入该会话
    inbound = get_or_create_session(
        db, "emp-1", "wecom", "peer-x", "admin", tenant_id="default",
        account_id=bot_a["id"], chat_type="single",
    )
    assert inbound == session_id

    # 不同账号相同 chat_id 互不影响
    other = record_outbound_message(
        db, "default", channel="wecom", chat_id="peer-x",
        content="另一账号通知", account_id=bot_b["id"], created_by="alice",
    )
    assert other and other != session_id


@pytest.mark.asyncio
async def test_outbox_dispatch_records_external_session(db):
    bot_a, _bot_b = _accounts(db)
    store = ChannelOutboxStore(db)
    item = store.enqueue(
        channel_name="wecom", chat_id="peer-out",
        content="定时推送结果", account_id=bot_a["id"],
        created_by="scheduler", source="schedule",
    )
    sent: list[tuple[str, str, str]] = []

    class FakeManager:
        def __init__(self) -> None:
            self.db = db

        async def send(self, name, chat_id, content, **kwargs):
            sent.append((name, chat_id, content))
            return "legacy:wecom"

    result = await dispatch_outbox_row(store, FakeManager(), item)
    assert result["status"] == "sent"
    assert sent == [("wecom", "peer-out", "定时推送结果")]
    rows = db.query(
        "SELECT id FROM session WHERE tenant_id = ? AND channel = ? AND chat_id = ? "
        "AND account_id = ?",
        ("default", "wecom", "peer-out", bot_a["id"]),
    )
    assert len(rows) == 1
    messages = ProjectStore(db, tenant_id="default").messages(str(rows[0][0]))
    assert messages[-1]["content"] == "定时推送结果"
    assert messages[-1]["meta"]["direction"] == "outbound"
