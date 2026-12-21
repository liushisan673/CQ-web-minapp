"""企微应用回调：服务解析/投递 + 通道路由验证。"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.wecom.crypto import WecomCrypto
from cangqing_product.runtime.wecom.inbound import WecomCallbackService, build_envelope

AES_KEY = "jWmYm7qr5nMoAUwZRjGtBxmz3KA1tkAj3ykkR6q2B2C"
CORP_ID = "corp-1"
TOKEN = "token-1"


def _inner_xml(
    *, msg_type: str = "text", content: str = "你好", chat_id: str = "",
) -> str:
    chat = f"<ChatId><![CDATA[{chat_id}]]></ChatId>" if chat_id else ""
    return (
        f"<xml><ToUserName><![CDATA[{CORP_ID}]]></ToUserName>"
        "<FromUserName><![CDATA[zhangsan]]></FromUserName>"
        "<CreateTime>1700000000</CreateTime>"
        f"<MsgType><![CDATA[{msg_type}]]></MsgType>"
        f"<Content><![CDATA[{content}]]></Content>"
        "<MsgId>123456</MsgId><AgentID>1000002</AgentID>"
        f"{chat}</xml>"
    )


def _encrypted_body(crypto: WecomCrypto, inner: str) -> tuple[str, dict[str, str]]:
    timestamp = str(int(time.time()))
    nonce = "nonce-1"
    encrypted, signature = crypto.encrypt(
        inner, timestamp, nonce, random16=b"0123456789abcdef"
    )
    body = f"<xml><Encrypt><![CDATA[{encrypted}]]></Encrypt></xml>"
    return body, {"msg_signature": signature, "timestamp": timestamp, "nonce": nonce}


@pytest.mark.asyncio
async def test_callback_service_delivers_replies_and_dedupes():
    crypto = WecomCrypto(TOKEN, AES_KEY, CORP_ID)
    delivered: list[tuple[str, object]] = []
    replies: list[tuple[str, str]] = []

    async def deliver(employee_id: str, envelope) -> object:
        delivered.append((employee_id, envelope))
        return SimpleNamespace(final_text="收到", session_id="session-1")

    async def reply(parsed: dict, text: str) -> None:
        replies.append((str(parsed.get("msg_id")), text))

    service = WecomCallbackService(
        crypto=crypto,
        employee_id="emp-1",
        project_id="proj-1",
        deliver=deliver,
        reply=reply,
    )
    body, params = _encrypted_body(crypto, _inner_xml())
    parsed = service.parse(body, params)
    result = await service.process(parsed)

    assert result["session_id"] == "session-1"
    employee_id, envelope = delivered[0]
    assert employee_id == "emp-1"
    assert envelope.channel == "wecom"
    assert envelope.chat_id == "zhangsan"
    assert envelope.sender == "zhangsan"
    assert envelope.content == "你好"
    assert envelope.raw["chat_type"] == "single"
    assert envelope.raw["project_id"] == "proj-1"
    assert replies == [("123456", "收到")]

    duplicate = await service.process(parsed)
    assert duplicate["duplicate"] is True
    assert len(delivered) == 1


@pytest.mark.asyncio
async def test_callback_service_ignores_non_text_and_verifies_url():
    crypto = WecomCrypto(TOKEN, AES_KEY, CORP_ID)
    service = WecomCallbackService(crypto=crypto, employee_id="emp-1")
    body, params = _encrypted_body(crypto, _inner_xml(msg_type="event", content=""))
    parsed = service.parse(body, params)
    assert (await service.process(parsed))["ignored"] is True

    timestamp = str(int(time.time()))
    echo, signature = crypto.encrypt(
        "echo-123", timestamp, "n", random16=b"fedcba9876543210"
    )
    assert service.verify(
        {"msg_signature": signature, "timestamp": timestamp, "nonce": "n"},
        echo,
    ) == "echo-123"


def test_build_envelope_for_group_chat():
    parsed = {
        "from_user": "zhangsan",
        "chat_id": "group-chat-1",
        "msg_id": "m1",
        "content": "群消息",
        "agent_id": "1000002",
    }
    envelope = build_envelope(parsed, "emp-1")
    assert envelope.chat_id == "group-chat-1"
    assert envelope.sender == "zhangsan"
    assert envelope.raw["chat_type"] == "group"


@pytest.fixture
def callback_app(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'wecom-callback.db'}")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_AUTH_ENABLED", "0")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_CHANNEL_OUTBOX_INTERVAL", "0")
    monkeypatch.setenv("CQ_WECOM_APP_CORP_ID", CORP_ID)
    monkeypatch.setenv("CQ_WECOM_APP_SECRET", "secret-1")
    monkeypatch.setenv("CQ_WECOM_APP_AGENT_ID", "1000002")
    monkeypatch.setenv("CQ_WECOM_CALLBACK_TOKEN", TOKEN)
    monkeypatch.setenv("CQ_WECOM_ENCODING_AES_KEY", AES_KEY)
    monkeypatch.setenv("CQ_WECOM_EMPLOYEE_ID", "emp-1")
    Database().init()
    from cangqing_product.runtime.services.app import (
        build_component_app,
        reset_channel_runtime,
    )

    reset_channel_runtime()
    app = build_component_app("channel")
    yield app
    reset_channel_runtime()


def test_callback_route_verify_and_event_ack(callback_app):
    crypto = WecomCrypto(TOKEN, AES_KEY, CORP_ID)
    timestamp = str(int(time.time()))
    echo, signature = crypto.encrypt(
        "echo-route", timestamp, "n", random16=b"0123456789abcdef"
    )
    body, params = _encrypted_body(
        crypto, _inner_xml(msg_type="event", content="")
    )
    with TestClient(callback_app) as client:
        verified = client.get(
            "/channels/wecom/callback",
            params={
                "msg_signature": signature,
                "timestamp": timestamp,
                "nonce": "n",
                "echostr": echo,
            },
        )
        assert verified.status_code == 200
        assert verified.text == "echo-route"

        ack = client.post(
            "/channels/wecom/callback", params=params, content=body,
            headers={"content-type": "text/xml"},
        )
        assert ack.status_code == 200
        assert ack.text == "success"

        bad = client.post(
            "/channels/wecom/callback",
            params={**params, "msg_signature": "0" * 40},
            content=body,
            headers={"content-type": "text/xml"},
        )
        assert bad.status_code == 403
