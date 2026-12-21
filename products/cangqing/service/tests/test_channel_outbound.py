"""渠道主动出站：outbox 状态机、统一 send 寻址、管理 API。"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.channels.config import ChannelConfigStore
from cangqing_product.runtime.channels.manager import ChannelManager, ChannelNotRunning
from cangqing_product.runtime.channels.outbox import (
    ChannelOutboxStore,
    dispatch_outbox_row,
)
from cangqing_product.runtime.storage.db import Database

IDENTITY = {"x-cq-user": "dev", "x-cq-role": "admin", "x-cq-tenant-id": "default"}


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    database = Database(f"sqlite:///{tmp_path}/channel-outbox.db")
    database.init()
    return database


class FakeChannel:
    def __init__(self) -> None:
        self.sent: list[Any] = []

    async def send(self, out: Any) -> None:
        self.sent.append(out)


class FakeManager:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def send(self, name: str, chat_id: str, content: str, **kwargs: Any) -> str:
        self.calls.append(
            {"name": name, "chat_id": chat_id, "content": content, **kwargs}
        )
        if self.error is not None:
            raise self.error
        return "legacy:test"


def test_outbox_enqueue_is_idempotent_and_listed(db):
    store = ChannelOutboxStore(db)
    first = store.enqueue(
        channel_name="wecom", chat_id="chat-1", content="你好",
        idempotency_key="k-1",
    )
    second = store.enqueue(
        channel_name="wecom", chat_id="chat-1", content="你好",
        idempotency_key="k-1",
    )

    assert first["id"] == second["id"]
    assert first["status"] == "pending"
    assert first["attachments"] == []
    items = store.list()
    assert [item["id"] for item in items] == [first["id"]]


@pytest.mark.asyncio
async def test_dispatch_marks_sent_and_failed(db):
    store = ChannelOutboxStore(db)
    item = store.enqueue(channel_name="wecom", chat_id="chat-1", content="hi")

    sent = await dispatch_outbox_row(store, FakeManager(), item)
    assert sent["status"] == "sent" and sent["sent_at"]

    failing = store.enqueue(channel_name="wecom", chat_id="chat-2", content="hi")
    failed = await dispatch_outbox_row(
        store, FakeManager(RuntimeError("平台不可达")), failing, max_attempts=1,
    )
    assert failed["status"] == "failed"
    assert failed["attempts"] == 1
    assert "平台不可达" in (failed["last_error"] or "")

    retried = store.reset_for_retry(failed["id"])
    assert retried is not None
    assert retried["status"] == "pending"
    assert retried["last_error"] is None


@pytest.mark.asyncio
async def test_dispatch_backs_off_before_max_attempts(db):
    store = ChannelOutboxStore(db)
    item = store.enqueue(channel_name="wecom", chat_id="chat-1", content="hi")

    pending = await dispatch_outbox_row(
        store, FakeManager(RuntimeError("暂时失败")), item, max_attempts=3,
    )
    assert pending["status"] == "pending"
    assert pending["attempts"] == 1
    assert pending["next_attempt_at"]
    # 未到下次重试时间时不应被领取。
    assert store.claim_due() == []


@pytest.mark.asyncio
async def test_manager_send_resolves_legacy_and_rejects_missing(db):
    manager = ChannelManager(db, None, ChannelConfigStore(db))
    channel = FakeChannel()
    manager.channels["legacy:wecom"] = channel
    manager._instance_meta["legacy:wecom"] = {
        "channel_name": "wecom", "account_id": "", "label": "",
        "employee_id": "e1",
    }

    key = await manager.send("wecom", "chat-1", "hello")
    assert key == "legacy:wecom"
    assert channel.sent[0].chat_id == "chat-1"
    assert channel.sent[0].content == "hello"

    with pytest.raises(ChannelNotRunning):
        await manager.send("feishu", "chat-1", "hello")
    with pytest.raises(ChannelNotRunning):
        await manager.send("wecom", "chat-1", "hello", account_id="missing")


@pytest.fixture
def channel_app(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'channel-api.db'}")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_AUTH_ENABLED", "0")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_RUNTIME_INPROCESS", "1")
    # 关闭后台循环，API 行为不受异步 tick 影响。
    monkeypatch.setenv("CQ_CHANNEL_OUTBOX_INTERVAL", "0")
    Database().init()
    from cangqing_product.bff import create_app
    from cangqing_product.runtime.services.app import reset_channel_runtime

    reset_channel_runtime()
    app = create_app()
    yield app
    reset_channel_runtime()


def test_send_api_validates_and_enqueues(channel_app):
    with TestClient(channel_app) as client:
        unknown = client.post(
            "/api/channels/nope/messages", headers=IDENTITY,
            json={"chat_id": "c1", "content": "hi"},
        )
        assert unknown.status_code == 404

        web = client.post(
            "/api/channels/web/messages", headers=IDENTITY,
            json={"chat_id": "c1", "content": "hi"},
        )
        assert web.status_code == 400

        created = client.post(
            "/api/channels/wecom/messages", headers=IDENTITY,
            json={"chat_id": "chat-1", "content": "hello", "idempotency_key": "api-1"},
        )
        assert created.status_code == 200, created.text
        message = created.json()["message"]
        assert message["status"] == "pending"
        assert message["source"] == "api"

        repeated = client.post(
            "/api/channels/wecom/messages", headers=IDENTITY,
            json={"chat_id": "chat-1", "content": "hello", "idempotency_key": "api-1"},
        )
        assert repeated.json()["message"]["id"] == message["id"]

        listed = client.get("/api/channel-messages", headers=IDENTITY)
        assert listed.status_code == 200
        assert [item["id"] for item in listed.json()["items"]] == [message["id"]]

        retried = client.post(
            f"/api/channel-messages/{message['id']}/retry", headers=IDENTITY,
        )
        assert retried.status_code == 200
        assert retried.json()["message"]["status"] == "pending"


def test_schedule_target_requires_channel_and_chat_pair():
    from cangqing_product.runtime.kernel.scheduler.store import (
        ScheduleError,
        ScheduleStore,
    )

    assert ScheduleStore._validate_target("wecom", "chat-1") == ("wecom", "chat-1")
    assert ScheduleStore._validate_target(None, None) == (None, None)
    with pytest.raises(ScheduleError):
        ScheduleStore._validate_target("wecom", "")
    with pytest.raises(ScheduleError):
        ScheduleStore._validate_target("", "chat-1")


def test_scheduler_push_result_enqueues_once_per_run(db):
    from cangqing_product.runtime.kernel.scheduler.store import ScheduleStore
    from cangqing_product.runtime.services.scheduler_runtime import SchedulerService

    service = SchedulerService(db)
    item = {
        "id": "sch-1", "tenant_id": "default",
        "target_channel": "wecom", "target_chat_id": "chat-1",
        "target_account_id": None,
    }
    store = ScheduleStore(db)

    service._push_result(item, "本周经营简报", "run-1", store)
    service._push_result(item, "本周经营简报", "run-1", store)

    items = ChannelOutboxStore(db).list()
    assert len(items) == 1
    assert items[0]["source"] == "schedule"
    assert items[0]["source_id"] == "sch-1"
    assert items[0]["content"] == "本周经营简报"
