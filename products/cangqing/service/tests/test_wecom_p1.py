"""企微 P1：应用消息、回调解析、日程/会议/会议室/待办/审批客户端与工具。"""

from __future__ import annotations

import json
import time

import httpx
import pytest

from cangqing_product.runtime.wecom.callback import parse_callback, verify_url
from cangqing_product.runtime.wecom.client import WecomClient, reset_token_cache
from cangqing_product.runtime.wecom.crypto import WecomCrypto
from cangqing_product.runtime.wecom.errors import WecomError
from cangqing_product.runtime.wecom.message import send_text, split_text_by_bytes
from cangqing_product.runtime.wecom.settings import WecomAppSettings

AES_KEY = "jWmYm7qr5nMoAUwZRjGtBxmz3KA1tkAj3ykkR6q2B2C"


@pytest.fixture(autouse=True)
def _clear_token_cache():
    reset_token_cache()
    yield
    reset_token_cache()


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=5.0)


def _wecom(http_client: httpx.AsyncClient) -> WecomClient:
    return WecomClient("corp-1", "secret-1", agent_id=1000002, http_client=http_client)


def test_split_text_by_bytes_preserves_utf8():
    text = "汉" * 1000
    chunks = split_text_by_bytes(text, 2048)
    assert len(chunks) == 2
    assert "".join(chunks) == text
    assert all(len(chunk.encode("utf-8")) <= 2048 for chunk in chunks)


async def test_send_text_user_and_chat_chunking():
    calls: list[dict[str, object]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cgi-bin/gettoken":
            return httpx.Response(200, json={"errcode": 0, "access_token": "T1", "expires_in": 7200})
        calls.append(
            {
                "path": request.url.path,
                "body": json.loads(request.content.decode("utf-8")),
            }
        )
        return httpx.Response(200, json={"errcode": 0})

    async with _client(handler) as http:
        client = _wecom(http)
        result = await send_text(client, "汉" * 1000, to_user="zhangsan")
        assert result["chunks"] == 2
        assert [call["path"] for call in calls] == ["/cgi-bin/message/send"] * 2
        first = calls[0]["body"]
        assert first["touser"] == "zhangsan"
        assert first["agentid"] == 1000002
        assert first["msgtype"] == "text"

        calls.clear()
        await send_text(client, "hello", chat_id="chat-1", markdown=True)
        body = calls[0]["body"]
        assert calls[0]["path"] == "/cgi-bin/appchat/send"
        assert body["chatid"] == "chat-1"
        assert body["msgtype"] == "markdown"
        assert "agentid" not in body


async def test_send_text_invalid_recipients_is_error():
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cgi-bin/gettoken":
            return httpx.Response(200, json={"errcode": 0, "access_token": "T1", "expires_in": 7200})
        return httpx.Response(200, json={"errcode": 0, "invaliduser": "u2"})

    async with _client(handler) as http:
        with pytest.raises(WecomError) as exc:
            await send_text(_wecom(http), "hello", to_user="u1")
    assert "invaliduser" in exc.value.message


def test_callback_parse_and_verify_url():
    crypto = WecomCrypto("token-1", AES_KEY, "corp-1")
    timestamp = str(int(time.time()))
    nonce = "nonce-1"
    inner = (
        "<xml><ToUserName><![CDATA[corp-1]]></ToUserName>"
        "<FromUserName><![CDATA[zhangsan]]></FromUserName>"
        "<CreateTime>1700000000</CreateTime>"
        "<MsgType><![CDATA[text]]></MsgType>"
        "<Content><![CDATA[你好]]></Content>"
        "<MsgId>123456</MsgId><AgentID>1000002</AgentID></xml>"
    )
    encrypted, signature = crypto.encrypt(
        inner, timestamp, nonce, random16=b"0123456789abcdef"
    )
    body = f"<xml><Encrypt><![CDATA[{encrypted}]]></Encrypt></xml>"
    params = {"msg_signature": signature, "timestamp": timestamp, "nonce": nonce}

    parsed = parse_callback(body, params, crypto)
    assert parsed["from_user"] == "zhangsan"
    assert parsed["msg_type"] == "text"
    assert parsed["content"] == "你好"
    assert parsed["msg_id"] == "123456"

    echo, echo_sig = crypto.encrypt(
        "echo-123", timestamp, nonce, random16=b"fedcba9876543210"
    )
    assert verify_url(
        echo, {"msg_signature": echo_sig, "timestamp": timestamp, "nonce": nonce}, crypto
    ) == "echo-123"

    with pytest.raises(WecomError):
        parse_callback(
            body,
            {**params, "msg_signature": "0" * 40},
            crypto,
        )

    expired = str(int(time.time()) - 1000)
    enc2, sig2 = crypto.encrypt(inner, expired, nonce, random16=b"0123456789abcdef")
    with pytest.raises(WecomError):
        parse_callback(
            f"<xml><Encrypt><![CDATA[{enc2}]]></Encrypt></xml>",
            {"msg_signature": sig2, "timestamp": expired, "nonce": nonce},
            crypto,
        )



