"""P2.5：会话按账号成员可见 + 渠道会话消息落库 + per-session SSE。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.channels.inbox import RunnerInbox
from cangqing_product.runtime.channels.accounts import ChannelAccountStore
from cangqing_product.runtime.channels.base import ChannelEnvelope, FileRef
from cangqing_product.runtime.kernel import channel_sessions
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.runner.sessions import get_or_create_session
from cangqing_product.runtime.storage.db import Database

ADMIN = {"x-cq-user": "admin", "x-cq-role": "admin", "x-cq-tenant-id": "default"}
ALICE = {"x-cq-user": "alice", "x-cq-role": "member", "x-cq-tenant-id": "default"}
BOB = {"x-cq-user": "bob", "x-cq-role": "member", "x-cq-tenant-id": "default"}


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    database = Database(f"sqlite:///{tmp_path}/session-visibility.db")
    database.init()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status) "
        "VALUES ('emp-1', '员工', 'p', '1', 'active')"
    )
    return database


def _make_accounts(db):
    store = ChannelAccountStore(db)
    bot = store.create(
        "wecom", label="Alice 的机器人", owner_user_id="alice",
        employee_id="emp-1", enabled=False, mode="bot", visibility="private",
    )
    app = store.create(
        "wecom", label="企业应用", employee_id="emp-1",
        enabled=False, mode="app",
    )
    return store, bot, app


def test_get_or_create_session_binds_account_and_chat_type(db):
    session_id = get_or_create_session(
        db, "emp-1", "wecom", "chat-a", "ext-user-1",
        tenant_id="default", account_id="acc-1", chat_type="group",
    )
    rows = db.query(
        "SELECT account_id, chat_type FROM session WHERE id = ?", (session_id,)
    )
    assert rows[0][0] == "acc-1"
    assert rows[0][1] == "group"

    # 幂等：同键复用；缺失账号时补写，已有 chat_type 不被覆盖。
    again = get_or_create_session(
        db, "emp-1", "wecom", "chat-a", "ext-user-1", tenant_id="default",
    )
    assert again == session_id
    backfill = get_or_create_session(
        db, "emp-1", "wecom", "chat-b", "ext-user-1",
        tenant_id="default", account_id="acc-2",
    )
    rows = db.query(
        "SELECT account_id, chat_type FROM session WHERE id = ?", (backfill,)
    )
    assert rows[0][0] == "acc-2"
    assert rows[0][1] == ""


def test_inbox_persists_channel_turn(db):
    get_or_create_session(
        db, "emp-1", "wecom", "chat-x", "ext-user-1",
        tenant_id="default", account_id="acc-1",
    )
    rows = db.query("SELECT id FROM session WHERE chat_id = 'chat-x'")
    session_id = str(rows[0][0])
    runner = SimpleNamespace(db=db, tenant_id="default")
    inbox = RunnerInbox(runner)
    result = SimpleNamespace(
        session_id=session_id, final_text="你好，我是员工", attachments=[],
    )
    inbox._persist_turn("wecom", result, "你好")
    rows = db.query(
        "SELECT role, content FROM session_message WHERE session_id = ? "
        "ORDER BY created_at ASC",
        (session_id,),
    )
    assert [(r[0], r[1]) for r in rows] == [
        ("user", "你好"), ("assistant", "你好，我是员工"),
    ]

    # web 渠道与无会话结果不落库（web 由 /channels/web/message 自己持久化）
    inbox._persist_turn("web", result, "你好")
    inbox._persist_turn("wecom", SimpleNamespace(final_text=""), "hi")
    rows = db.query(
        "SELECT COUNT(*) FROM session_message WHERE session_id = ?", (session_id,)
    )
    assert int(rows[0][0]) == 2


def test_channel_session_visibility_matrix(db):
    _store, bot, app = _make_accounts(db)
    alice_session = get_or_create_session(
        db, "emp-1", "wecom", "chat-a", "ext-alice",
        tenant_id="default", account_id=bot["id"], chat_type="single",
    )
    app_session = get_or_create_session(
        db, "emp-1", "wecom", "chat-app", "ext-someone",
        tenant_id="default", account_id=app["id"],
    )

    # 私有机器人：owner 可见，其他成员不可见
    assert channel_sessions.session_visible(
        db, "default", alice_session, "alice"
    ) is not None
    assert channel_sessions.session_visible(
        db, "default", alice_session, "bob"
    ) is None
    # 企业应用：所有成员可见
    assert channel_sessions.session_visible(
        db, "default", app_session, "bob"
    ) is not None
    assert channel_sessions.session_visible(
        db, "default", alice_session, "admin", is_admin=True
    ) is not None

    # 成员授权后 bob 可见共享机器人会话
    ChannelAccountStore(db).add_member(bot["id"], "bob", role="member")
    assert channel_sessions.session_visible(
        db, "default", alice_session, "bob"
    ) is not None

    # 列表过滤：alice 看到两条，bob（未授权前）只看到 app 会话
    ChannelAccountStore(db).remove_member(bot["id"], "bob")
    mine = channel_sessions.list_channel_sessions(db, "default", "alice")
    assert mine["total"] == 2
    bob_items = channel_sessions.list_channel_sessions(db, "default", "bob")
    assert [item["id"] for item in bob_items["items"]] == [app_session]
    admin_items = channel_sessions.list_channel_sessions(
        db, "default", "admin", is_admin=True
    )
    assert admin_items["total"] == 2


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'session-api.db'}")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_AUTH_ENABLED", "0")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_RUNTIME_INPROCESS", "1")
    monkeypatch.setenv("CQ_CHANNEL_OUTBOX_INTERVAL", "0")
    database = Database()
    database.init()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status) "
        "VALUES ('emp-1', '员工', 'p', '1', 'active')"
    )
    from cangqing_product.bff import create_app
    from cangqing_product.runtime.services.app import reset_channel_runtime

    reset_channel_runtime()
    application = create_app()
    yield application
    reset_channel_runtime()


def test_my_sessions_and_message_visibility_api(app):
    with TestClient(app) as client:
        created = client.post(
            "/api/channel-accounts", headers=ALICE,
            json={
                "channel_name": "wecom", "label": "Alice 机器人",
                "employee_id": "emp-1", "enabled": False,
                "mode": "bot", "visibility": "private",
            },
        )
        assert created.status_code == 200, created.text
        account_id = created.json()["account"]["id"]

        db = Database()
        alice_session = get_or_create_session(
            db, "emp-1", "wecom", "chat-a", "ext-alice",
            tenant_id="default", account_id=account_id,
        )

        # alice 看到自己的会话；bob 看不到
        mine = client.get("/api/my/sessions", headers=ALICE)
        assert mine.status_code == 200, mine.text
        assert [item["id"] for item in mine.json()["items"]] == [alice_session]
        assert mine.json()["items"][0]["account_id"] == account_id

        other = client.get("/api/my/sessions", headers=BOB)
        assert other.status_code == 200
        assert other.json()["items"] == []

        # 消息可见性：alice 可读，bob 403，admin 可读
        ProjectStore(db).append_message(alice_session, "user", "你好")
        ok = client.get(f"/api/sessions/{alice_session}/messages", headers=ALICE)
        assert ok.status_code == 200
        assert ok.json()["items"][0]["content"] == "你好"
        denied = client.get(
            f"/api/sessions/{alice_session}/messages", headers=BOB
        )
        assert denied.status_code == 403
        admin_ok = client.get(
            f"/api/sessions/{alice_session}/messages", headers=ADMIN
        )
        assert admin_ok.status_code == 200


@pytest.mark.asyncio
async def test_inbox_persists_sender_attachments_meta_and_title(db):
    """P2：入站用户消息写 meta（发送者/群聊/附件）并补会话标题，模型仍收附件提示。"""
    from cangqing_product.runtime.kernel.projects import ProjectStore

    get_or_create_session(
        db, "emp-1", "wecom", "group-1", "ext-1",
        tenant_id="default", account_id="acc-g", chat_type="group",
    )
    rows = db.query("SELECT id FROM session WHERE chat_id = 'group-1'")
    session_id = str(rows[0][0])
    now = "2026-12-15T00:00:00+00:00"
    db.execute(
        "INSERT INTO channel_identity (channel, external_user_id, user_id, display_name, "
        "created_at, updated_at, tenant_id) VALUES (?,?,?,?,?,?,?)",
        ("wecom", "ext-1", "", "张三", now, now, "default"),
    )

    captured: dict[str, str] = {}

    class FakeRunner:
        def __init__(self) -> None:
            self.db = db
            self.tenant_id = "default"

        async def run(self, employee_id, text, **kwargs):
            captured["text"] = text
            return SimpleNamespace(
                session_id=session_id, final_text="已处理", attachments=[],
            )

    inbox = RunnerInbox(FakeRunner())
    envelope = ChannelEnvelope(
        channel="wecom", chat_id="group-1", sender="ext-1", msg_type="image",
        content="",
        attachments=[
            FileRef(name="图片.png", size=123, mime_type="image/png", ref="/tmp/x.png")
        ],
        raw={"chat_type": "group", "chat_name": "项目群"},
    )
    await inbox("emp-1", envelope)

    # 模型侧仍收到附件文字提示，落库内容为干净的用户原文（附件单独进 meta）。
    assert "[用户发送了附件]" in captured["text"]
    stored = ProjectStore(db).messages(session_id)
    assert [item["role"] for item in stored] == ["user", "assistant"]
    assert stored[0]["content"] == ""
    meta = stored[0]["meta"]
    assert meta["entry"] == "channel"
    assert meta["channel"] == "wecom"
    assert meta["chat_type"] == "group"
    assert meta["sender_id"] == "ext-1"
    assert meta["sender_name"] == "张三"
    assert meta["attachments"] == [
        {"name": "图片.png", "mime_type": "image/png", "size": 123}
    ]
    assert stored[1]["meta"]["entry"] == "channel"
    title_rows = db.query("SELECT title FROM session WHERE id = ?", (session_id,))
    assert title_rows[0][0] == "项目群"


def test_session_messages_and_stream_return_meta(app):
    with TestClient(app) as client:
        db = Database()
        created = client.post(
            "/api/channel-accounts", headers=ALICE,
            json={
                "channel_name": "wecom", "label": "Alice 机器人",
                "employee_id": "emp-1", "enabled": False,
                "mode": "bot", "visibility": "private",
            },
        )
        assert created.status_code == 200, created.text
        account_id = created.json()["account"]["id"]
        session_id = get_or_create_session(
            db, "emp-1", "wecom", "chat-meta", "ext-alice",
            tenant_id="default", account_id=account_id, chat_type="group",
        )
        ProjectStore(db).append_message(
            session_id, "user", "", meta={
                "entry": "channel",
                "sender_name": "张三",
                "attachments": [{"name": "报告.pdf", "mime_type": "application/pdf", "size": 2048}],
            },
        )

        messages = client.get(f"/api/sessions/{session_id}/messages", headers=ALICE)
        assert messages.status_code == 200, messages.text
        item = messages.json()["items"][0]
        assert item["meta"]["sender_name"] == "张三"
        assert item["meta"]["attachments"][0]["name"] == "报告.pdf"

        events = client.get(
            f"/api/sessions/{session_id}/stream",
            params={"once": 1, "after": "2000-01-01T00:00:00+00:00"},
            headers=ALICE,
        )
        assert events.status_code == 200, events.text
        assert '"sender_name": "张三"' in events.text or '"sender_name":"张三"' in events.text
        assert "报告.pdf" in events.text
        message_id = messages.json()["items"][0]["id"]
        assert f"id: {message_id}" in events.text


def test_channel_session_list_excludes_web_and_unbound_legacy_sessions(app):
    """PG 空字符串 account_id 不得把 web 会话/未绑定历史外部会话混入外部会话列表。"""
    with TestClient(app) as client:
        db = Database()
        created = client.post(
            "/api/channel-accounts", headers=ALICE,
            json={
                "channel_name": "wecom", "label": "Alice 机器人",
                "employee_id": "emp-1", "enabled": False,
                "mode": "bot", "visibility": "private",
            },
        )
        assert created.status_code == 200, created.text
        account_id = created.json()["account"]["id"]
        bound = get_or_create_session(
            db, "emp-1", "wecom", "chat-bound", "ext-alice",
            tenant_id="default", account_id=account_id, chat_type="single",
        )
        # 模拟 PG 默认值：未绑定账号的 web 会话与历史 wecom 会话 account_id 为 ''。
        web_legacy = get_or_create_session(
            db, "emp-1", "web", "project:demo:web", "alice",
            tenant_id="default", account_id="",
        )
        external_legacy = get_or_create_session(
            db, "emp-1", "wecom", "chat-legacy", "alice",
            tenant_id="default", account_id="",
        )

        mine = client.get("/api/my/sessions?limit=50", headers=ALICE)
        assert mine.status_code == 200, mine.text
        items = mine.json()["items"]
        assert [item["id"] for item in items] == [bound]
        assert mine.json()["total"] == 1
        assert web_legacy not in [item["id"] for item in items]
        assert external_legacy not in [item["id"] for item in items]

        admin_mine = client.get("/api/my/sessions?limit=50", headers=ADMIN)
        assert admin_mine.status_code == 200, admin_mine.text
        assert [item["id"] for item in admin_mine.json()["items"]] == [bound]


def test_bound_project_channel_session_shares_workspace(app):
    """绑定工作区的外部渠道会话：与苍擎会话同权，来源仅标签；非项目成员不可见。"""
    with TestClient(app) as client:
        db = Database()
        project = ProjectStore(db).create(
            name="绑定项目", employee_id="emp-1", owner_id="bob",
        )
        ProjectStore(db).add_member(project["id"], "alice", role="member")
        created = client.post(
            "/api/channel-accounts", headers=BOB,
            json={
                "channel_name": "wecom", "label": "Bob 私有机器人",
                "employee_id": "emp-1", "enabled": False,
                "mode": "bot", "visibility": "private",
            },
        )
        assert created.status_code == 200, created.text
        account_id = created.json()["account"]["id"]
        session_id = get_or_create_session(
            db, "emp-1", "wecom", "chat-bound", "ext-bob",
            project_id=project["id"], tenant_id="default",
            account_id=account_id, chat_type="single",
        )
        ProjectStore(db).append_message(session_id, "user", "外部消息")

        # 共享工作区：项目成员 alice 可读该会话；非成员不可读。
        ok = client.get(f"/api/sessions/{session_id}/messages", headers=BOB)
        assert ok.status_code == 200, ok.text
        assert ok.json()["items"][0]["content"] == "外部消息"
        member_ok = client.get(f"/api/sessions/{session_id}/messages", headers=ALICE)
        assert member_ok.status_code == 200, member_ok.text
        stream = client.get(f"/api/sessions/{session_id}/stream?once=1", headers=ALICE)
        assert stream.status_code == 200
        outsider = {"x-cq-user": "carol", "x-cq-role": "member", "x-cq-tenant-id": "default"}
        denied = client.get(f"/api/sessions/{session_id}/messages", headers=outsider)
        assert denied.status_code in (403, 404)

        # 统一会话列表：绑定工作区的外部会话进入项目会话列表并带来源标签。
        listed = client.get(f"/api/projects/{project['id']}/sessions", headers=BOB)
        assert listed.status_code == 200, listed.text
        items = listed.json()["items"]
        assert [item["session_id"] for item in items] == [session_id]
        assert items[0]["channel"] == "wecom"

        # 与工作区会话同等操作：重命名、置顶、分支、删除。
        patched = client.patch(
            f"/api/sessions/{session_id}", headers=BOB, json={"title": "改名"},
        )
        assert patched.status_code == 200, patched.text
        branch = ProjectStore(db).branch_session(session_id, "bob")
        assert branch["project_id"] == project["id"]
        deleted = client.delete(f"/api/sessions/{session_id}", headers=BOB)
        assert deleted.status_code == 200, deleted.text


def test_workspace_can_continue_external_session(app):
    """P3a：授权用户在苍擎工作区向外部会话发消息，同一会话落库且保持来源账号。"""
    from cangqing_product.runtime.services import app as runtime_app

    with TestClient(app) as client:
        db = Database()
        project = ProjectStore(db).create(
            name="外部续聊项目", employee_id="emp-1", owner_id="bob",
        )
        ProjectStore(db).add_member(project["id"], "alice", role="member")
        created = client.post(
            "/api/channel-accounts", headers=BOB,
            json={
                "channel_name": "wecom", "label": "Bob 私有机器人",
                "employee_id": "emp-1", "enabled": False,
                "mode": "bot", "visibility": "private",
            },
        )
        assert created.status_code == 200, created.text
        account_id = created.json()["account"]["id"]
        session_id = get_or_create_session(
            db, "emp-1", "wecom", "chat-workspace", "ext-bob",
            project_id=project["id"], tenant_id="default",
            account_id=account_id, chat_type="single",
        )
        state = runtime_app._channel_runtime("default")
        captured: dict[str, object] = {}

        async def fake_console_chat(
            employee_id, chat_id, user_id, text, *,
            session_id=None, reasoning_effort=None,
        ):
            captured.update(
                employee_id=employee_id, chat_id=chat_id,
                user_id=user_id, text=text, session_id=session_id,
            )
            return SimpleNamespace(
                employee_id=employee_id,
                session_id=session_id or chat_id,
                status="completed",
                final_text="工作区回复",
                interrupts=[],
                event_ids=[],
                meta={},
            )

        state["web"].console_chat = fake_console_chat
        body = {
            "employee_id": "emp-1",
            "chat_id": session_id,
            "user_id": "console-user",
            "text": "在苍擎继续",
            "session_id": session_id,
        }
        resp = client.post("/api/chat/message", headers=BOB, json=body)
        assert resp.status_code == 200, resp.text
        assert captured["text"] == "在苍擎继续"
        assert captured["session_id"] == session_id

        stored = ProjectStore(db).messages(session_id)
        assert [(item["role"], item["content"]) for item in stored] == [
            ("user", "在苍擎继续"), ("assistant", "工作区回复"),
        ]
        assert stored[0]["meta"]["entry"] == "workspace"
        assert stored[1]["meta"]["entry"] == "workspace"
        row = db.query(
            "SELECT channel, account_id FROM session WHERE id = ?", (session_id,),
        )[0]
        assert tuple(row) == ("wecom", account_id)

        # 非项目成员不能在共享工作区的绑定会话发消息。
        outsider = {"x-cq-user": "carol", "x-cq-role": "member", "x-cq-tenant-id": "default"}
        denied = client.post("/api/chat/message", headers=outsider, json=body)
        assert denied.status_code in (403, 404)


def test_session_stream_reflects_streaming_message_updates(app):
    """流式助手消息更新同一 id 的正文与 meta 后，SSE 再次返回新内容。"""
    with TestClient(app) as client:
        created = client.post(
            "/api/channel-accounts", headers=ALICE,
            json={
                "channel_name": "wecom", "label": "Alice 机器人",
                "employee_id": "emp-1", "enabled": False,
                "mode": "bot", "visibility": "private",
            },
        )
        assert created.status_code == 200, created.text
        account_id = created.json()["account"]["id"]
        db = Database()
        session_id = get_or_create_session(
            db, "emp-1", "wecom", "chat-stream-update", "ext-alice",
            tenant_id="default", account_id=account_id,
        )
        store = ProjectStore(db)
        message_id = store.append_message(
            session_id, "assistant", "你",
            meta={"entry": "channel", "channel": "wecom", "streaming": True},
        )
        params = {"once": 1, "after": "2000-01-01T00:00:00+00:00"}
        first = client.get(
            f"/api/sessions/{session_id}/stream", params=params, headers=ALICE,
        )
        assert first.status_code == 200, first.text
        assert f"id: {message_id}" in first.text
        assert "streaming" in first.text

        store.update_message(
            session_id, message_id, "你好，世界",
            meta={"entry": "channel", "channel": "wecom"},
        )
        second = client.get(
            f"/api/sessions/{session_id}/stream", params=params, headers=ALICE,
        )
        assert second.status_code == 200, second.text
        assert f"id: {message_id}" in second.text
        assert "你好，世界" in second.text
        assert "streaming" not in second.text


def test_session_stream_sse(app):
    with TestClient(app) as client:
        created = client.post(
            "/api/channel-accounts", headers=ALICE,
            json={
                "channel_name": "wecom", "label": "Alice 机器人",
                "employee_id": "emp-1", "enabled": False,
                "mode": "bot", "visibility": "shared",
            },
        )
        account_id = created.json()["account"]["id"]
        client.post(
            f"/api/channel-accounts/{account_id}/members", headers=ALICE,
            json={"user_id": "bob", "role": "member"},
        )

        db = Database()
        session_id = get_or_create_session(
            db, "emp-1", "wecom", "chat-stream", "ext-alice",
            tenant_id="default", account_id=account_id,
        )
        ProjectStore(db).append_message(session_id, "user", "第一条")

        # 成员 bob 可以订阅共享机器人会话：after 指定历史起点（REST 拉过历史）
        history = client.get(
            f"/api/sessions/{session_id}/messages", headers=BOB
        )
        assert history.status_code == 200
        after = history.json()["items"][-1]["created_at"]
        events = client.get(
            f"/api/sessions/{session_id}/stream?once=1&interval=0.2&after={after}",
            headers=BOB,
        )
        assert events.status_code == 200, events.text
        assert "event: message" in events.text
        assert "第一条" in events.text

        # 私有会话对无关成员 403
        private = client.post(
            "/api/channel-accounts", headers=ALICE,
            json={
                "channel_name": "wecom", "label": "私有机器人",
                "employee_id": "emp-1", "enabled": False,
                "mode": "bot", "visibility": "private",
            },
        )
        private_id = private.json()["account"]["id"]
        private_session = get_or_create_session(
            db, "emp-1", "wecom", "chat-private", "ext-alice",
            tenant_id="default", account_id=private_id,
        )
        forbidden = client.get(
            f"/api/sessions/{private_session}/stream?once=1", headers=BOB
        )
        assert forbidden.status_code == 403

        # 只推新消息：连接前已存在的消息由 REST 拉取，流里不出现
        fresh_only = client.get(
            f"/api/sessions/{session_id}/stream?once=1&interval=0.2",
            headers=ALICE,
        )
        assert fresh_only.status_code == 200
        assert "第一条" not in fresh_only.text

        # Last-Event-ID 续传：从已读消息之后增量获取
        rows = db.query(
            "SELECT id FROM session_message WHERE session_id = ? ORDER BY created_at ASC",
            (session_id,),
        )
        last_id = str(rows[0][0])
        ProjectStore(db).append_message(session_id, "assistant", "回复第一条")
        resumed = client.get(
            f"/api/sessions/{session_id}/stream?once=1&interval=0.2"
            f"&last_event_id={last_id}",
            headers=ALICE,
        )
        assert resumed.status_code == 200
        assert "回复第一条" in resumed.text
        assert "第一条\n" not in resumed.text.replace("回复第一条", "")
