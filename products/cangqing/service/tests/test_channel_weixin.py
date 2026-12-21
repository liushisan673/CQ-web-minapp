"""微信个人号渠道：iLink 长轮询/媒体/引用/burst/持久化（移植自 D:\\project\\weixin）。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from types import SimpleNamespace

import httpx
import pytest

from cangqing_product.runtime.channels.base import FileRef, OutboxMessage
from cangqing_product.runtime.channels.weixin import media
from cangqing_product.runtime.channels.weixin.manifest import PLUGIN as WEIXIN_PLUGIN
from cangqing_product.runtime.channels.weixin.api import WeixinApiClient
from cangqing_product.runtime.channels.weixin.burst import (
    BurstCollector,
    BurstConfig,
    resolve_burst_config,
)
from cangqing_product.runtime.channels.weixin.runtime import WeixinChannel
from cangqing_product.runtime.channels.weixin.state import WeixinStateStore
from cangqing_product.runtime.channels.weixin.text import format_message_text
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'weixin.db'}")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    database = Database(tenant_id="default")
    database.init()
    return database


def test_weixin_manifest_hides_protocol_fields_from_user_form():
    fields = {field.name: field for field in WEIXIN_PLUGIN.setup.fields}
    # API/CDN 地址及可选高级项不进入用户端「我的机器人」表单
    for name in (
        "allow_from", "send_progress", "streaming", "base_url", "cdn_base_url",
    ):
        assert fields[name].advanced is True


def test_markdown_to_plain_text_formats_and_protects_urls():
    raw = (
        "**粗体** 和 *斜体*，`code`\n\n"
        "| 列1 | 列2 |\n| --- | --- |\n| a | b |\n\n"
        "见 [文档](https://example.com/a_b_c) 与 https://x.com/a_b_c\n\n"
        "```python\nprint(1)\n```\n"
        "![图](https://img.example/x.png)"
    )
    plain = format_message_text(raw, "plain")
    assert "**" not in plain and "`" not in plain
    assert "粗体" in plain and "斜体" in plain and "code" in plain
    assert "列1  列2" in plain and "a  b" in plain
    assert "https://example.com/a_b_c" in plain
    assert "https://x.com/a_b_c" in plain
    assert "打印" not in plain and "print(1)" in plain
    assert "![图]" not in plain


async def test_weixin_owner_identity_auto_bound_on_start(db):
    from cangqing_product.runtime.channels.identity import UserIdentityStore

    now = "2026-12-16T00:00:00+00:00"
    db.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at, user_id, display_name, source) "
        "VALUES ('default', 'alice', 'x', 'member', 'active', ?, ?, 'uid-alice', '爱丽丝', 'local')",
        (now, now),
    )
    identity = UserIdentityStore(db, tenant_id="default")
    # 模拟先收到消息留下的未绑定观察行
    assert identity.resolve_external("weixin", "o9cq@im.wechat").startswith("anon:weixin:")
    store = WeixinStateStore(db, "default")
    channel = WeixinChannel(
        lambda *a, **k: None,
        {
            "token": "t", "employee_id": "emp", "account_id": "acc-wx",
            "tenant_id": "default", "ilink_user_id": "o9cq@im.wechat",
            "owner_user_id": "uid-alice",
        },
        state_store=store,
    )
    channel._bind_owner_identity()
    row = db.query(
        "SELECT user_id FROM channel_identity "
        "WHERE tenant_id='default' AND channel='weixin' AND external_user_id='o9cq@im.wechat'"
    )
    assert row == [("uid-alice",)]
    assert identity.resolve_external("weixin", "o9cq@im.wechat") == "alice"

    # 已有明确绑定时不覆盖
    channel.owner_user_id = "uid-someone-else"
    channel._bind_owner_identity()
    row = db.query(
        "SELECT user_id FROM channel_identity "
        "WHERE tenant_id='default' AND channel='weixin' AND external_user_id='o9cq@im.wechat'"
    )
    assert row == [("uid-alice",)]


async def test_state_store_persists_sync_buf_tokens_and_quotes(db):
    store = WeixinStateStore(db, "default")
    store.save_sync_buf("acc-1", "buf-1")
    store.set_context_token("acc-1", "peer@im.wechat", "ctx-1")
    store.put_quote(
        account_id="acc-1",
        conversation_id="peer@im.wechat",
        message_id="msg-1",
        direction="inbound",
        body="原始消息",
        media_path="/tmp/a.png",
        media_mime="image/png",
        media_name="a.png",
        raw_item='{"type":1}',
    )
    store.add_quote_alias("acc-1", "peer@im.wechat", "msg-1", "item-1")

    # 新实例（模拟重启）仍能从库读到状态
    fresh = WeixinStateStore(db, "default")
    assert fresh.load_sync_buf("acc-1") == "buf-1"
    assert fresh.get_context_token("acc-1", "peer@im.wechat") == "ctx-1"
    record = fresh.find_quote("acc-1", "peer@im.wechat", "msg-1")
    assert record and record["body"] == "原始消息"
    assert fresh.find_quote("acc-1", "peer@im.wechat", "item-1")["body"] == "原始消息"
    assert db.query(
        "SELECT version FROM schema_migrations WHERE version='061'"
    )
    # 数据库不可用时降级内存
    memory_store = WeixinStateStore(None, "default")
    memory_store.save_sync_buf("acc-1", "buf-mem")
    memory_store.set_context_token("acc-1", "p", "ctx-mem")
    assert memory_store.load_sync_buf("acc-1") == "buf-mem"
    assert memory_store.get_context_token("acc-1", "p") == "ctx-mem"


async def test_inbound_burst_merges_text_image_decrypts_and_persists(db):
    key = bytes(range(16))
    png = b"\x89PNG\r\n\x1a\n" + b"demo-image-bytes"
    ciphertext = media.aes_ecb_encrypt(png, key)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/download"):
            return httpx.Response(200, content=ciphertext)
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    api = WeixinApiClient(
        base_url="http://api.test",
        cdn_base_url="http://cdn.test/c2c",
        token="bot-token",
        http_client=http,
    )
    delivered: list[SimpleNamespace] = []

    async def fake_inbox(employee_id, envelope, *, session_id=None, stream=None):
        delivered.append(SimpleNamespace(employee_id=employee_id, envelope=envelope))
        return SimpleNamespace(final_text=None, attachments=[])

    store = WeixinStateStore(db, "default")
    channel = WeixinChannel(
        fake_inbox,
        {
            "token": "bot-token",
            "employee_id": "emp-1",
            "account_id": "acc-1",
            "tenant_id": "default",
        },
        state_store=store,
        api_client=api,
    )

    image_msg = {
        "message_id": "m-img",
        "from_user_id": "peer@im.wechat",
        "client_id": "peer@im.wechat@weclaw_1700000000_1_xwechat_1",
        "create_time_ms": 1000,
        "context_token": "ctx-9",
        "item_list": [
            {
                "type": 2,
                "msg_id": "img-item-1",
                "image_item": {
                    "aeskey": key.hex(),
                    "media": {"encrypt_query_param": "img-param"},
                },
            }
        ],
    }
    text_msg = {
        "message_id": "m-text",
        "from_user_id": "peer@im.wechat",
        "client_id": "peer@im.wechat@weclaw_1700000000_2_xwechat_2",
        "create_time_ms": 1100,
        "context_token": "ctx-10",
        "item_list": [{"type": 1, "text_item": {"text": "看这张图"}}],
    }

    # 故意乱序传入（文字先到、图片后到），burst 应按客户端序号排序合并
    await channel._process_burst([text_msg, image_msg])
    await http.aclose()

    assert len(delivered) == 1
    envelope = delivered[0].envelope
    assert envelope.channel == "weixin"
    assert envelope.chat_id == "peer@im.wechat"
    assert envelope.content == "看这张图"
    assert envelope.msg_type == "mixed"
    assert envelope.raw["account_id"] == "acc-1"
    assert envelope.raw["message_id"] == "m-text"
    assert len(envelope.attachments) == 1
    attachment = envelope.attachments[0]
    assert attachment.mime_type == "image/png"
    assert attachment.size == len(png)
    with open(attachment.ref, "rb") as fh:
        assert fh.read() == png
    # context_token 持久化（最后一条生效）且入站消息已进引用缓存
    assert store.get_context_token("acc-1", "peer@im.wechat") == "ctx-10"
    assert store.find_quote("acc-1", "peer@im.wechat", "m-text")["body"] == "看这张图"
    assert store.find_quote("acc-1", "peer@im.wechat", "img-item-1")["body"] == "[图片]"


async def test_inbound_group_uses_group_id_as_conversation(db):
    delivered: list[SimpleNamespace] = []

    async def fake_inbox(employee_id, envelope, *, session_id=None, stream=None):
        delivered.append(SimpleNamespace(employee_id=employee_id, envelope=envelope))
        return SimpleNamespace(final_text=None, attachments=[])

    store = WeixinStateStore(db, "default")
    channel = WeixinChannel(
        fake_inbox,
        {
            "token": "bot-token",
            "employee_id": "emp-1",
            "account_id": "acc-1",
            "tenant_id": "default",
        },
        state_store=store,
        api_client=SimpleNamespace(),
    )
    msg = {
        "message_id": "m-group",
        "from_user_id": "peer-a@im.wechat",
        "group_id": "group-xyz@im.wechat",
        "client_id": "peer-a@im.wechat@weclaw_1700000000_1_xwechat_1",
        "create_time_ms": 1000,
        "context_token": "ctx-group",
        "item_list": [{"type": 1, "text_item": {"text": "群里大家好"}}],
    }
    await channel._process_burst([msg])
    assert len(delivered) == 1
    envelope = delivered[0].envelope
    assert envelope.chat_id == "group-xyz@im.wechat"
    assert envelope.sender == "peer-a@im.wechat"
    assert envelope.raw["chat_type"] == "group"
    assert envelope.raw["group_id"] == "group-xyz@im.wechat"
    assert envelope.raw["account_id"] == "acc-1"


async def test_inbound_quote_voice_transcript_and_cached_quote(db):
    delivered: list[SimpleNamespace] = []

    async def fake_inbox(employee_id, envelope, *, session_id=None, stream=None):
        delivered.append(SimpleNamespace(employee_id=employee_id, envelope=envelope))
        return SimpleNamespace(final_text=None, attachments=[])

    store = WeixinStateStore(db, "default")
    store.put_quote(
        account_id="legacy",
        conversation_id="peer@im.wechat",
        message_id="old-1",
        direction="inbound",
        body="历史消息正文",
    )
    channel = WeixinChannel(
        fake_inbox,
        {"token": "bot-token", "employee_id": "emp-1", "tenant_id": "default"},
        state_store=store,
    )

    inline_quote_msg = {
        "message_id": "m-1",
        "from_user_id": "peer@im.wechat",
        "create_time_ms": 1000,
        "context_token": "ctx-1",
        "item_list": [
            {
                "type": 1,
                "text_item": {"text": "收到"},
                "ref_msg": {
                    "title": "标题",
                    "message_item": {"type": 1, "text_item": {"text": "原文"}},
                },
            }
        ],
    }
    cached_quote_msg = {
        "message_id": "m-2",
        "from_user_id": "peer@im.wechat",
        "create_time_ms": 2000,
        "context_token": "ctx-2",
        "item_list": [
            {
                "type": 1,
                "text_item": {"text": "补充"},
                "ref_msg": {"svr_id": "old-1"},
            }
        ],
    }
    voice_transcript_msg = {
        "message_id": "m-3",
        "from_user_id": "peer@im.wechat",
        "create_time_ms": 3000,
        "context_token": "ctx-3",
        "item_list": [{"type": 3, "voice_item": {"text": "语音转文字"}}],
    }

    await channel._process_burst([inline_quote_msg])
    await channel._process_burst([cached_quote_msg])
    await channel._process_burst([voice_transcript_msg])

    assert delivered[0].envelope.content == "[引用: 标题 | 原文]\n收到"
    assert delivered[1].envelope.content == "[引用: 历史消息正文]\n补充"
    assert delivered[2].envelope.content == "语音转文字"
    assert delivered[2].envelope.attachments == []
    assert delivered[2].envelope.msg_type == "text"


async def test_outbound_send_formats_markdown_and_uploads_media(db, tmp_path):
    state: dict = {"sent": [], "upload_req": [], "ciphers": []}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ilink/bot/sendmessage":
            payload = json.loads(request.content)
            state["sent"].append(payload)
            return httpx.Response(
                200, json={"ret": 0, "message_id": f"srv-{len(state['sent'])}"},
            )
        if request.url.path == "/ilink/bot/getuploadurl":
            state["upload_req"].append(json.loads(request.content))
            return httpx.Response(200, json={"upload_param": "up-param", "ret": 0})
        if request.url.path == "/c2c/upload":
            state["ciphers"].append(request.content)
            return httpx.Response(200, headers={"x-encrypted-param": "enc-param"})
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    api = WeixinApiClient(
        base_url="http://api.test",
        cdn_base_url="http://cdn.test/c2c",
        token="bot-token",
        http_client=http,
    )
    store = WeixinStateStore(db, "default")
    channel = WeixinChannel(
        lambda *a, **k: None,
        {"token": "bot-token", "employee_id": "emp-1", "account_id": "acc-1"},
        state_store=store,
        api_client=api,
    )
    store.set_context_token("acc-1", "peer@im.wechat", "ctx-1")

    png_path = tmp_path / "shot.png"
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"out-image"
    png_path.write_bytes(png_bytes)
    txt_path = tmp_path / "note.txt"
    txt_path.write_text("hello", encoding="utf-8")

    out = OutboxMessage(
        chat_id="peer@im.wechat",
        content="**完成**\n\n| 列1 | 列2 |\n",
        attachments=[
            FileRef(name="shot.png", size=len(png_bytes), mime_type="image/png", ref=str(png_path)),
            FileRef(name="note.txt", size=5, mime_type="text/plain", ref=str(txt_path)),
        ],
    )
    await channel.send(out)
    await http.aclose()

    # 1) 文本消息：Markdown 已降级，带 context_token
    text_payload = state["sent"][0]["msg"]
    assert text_payload["to_user_id"] == "peer@im.wechat"
    assert text_payload["context_token"] == "ctx-1"
    assert "**" not in text_payload["item_list"][0]["text_item"]["text"]
    assert "完成" in text_payload["item_list"][0]["text_item"]["text"]

    # 2) 图片：getuploadurl 参数 + CDN 密文可用 aeskey 还原
    img_upload = state["upload_req"][0]
    assert img_upload["media_type"] == media.UPLOAD_MEDIA_IMAGE
    assert img_upload["to_user_id"] == "peer@im.wechat"
    assert img_upload["rawsize"] == len(png_bytes)
    assert img_upload["rawfilemd5"] == hashlib.md5(png_bytes).hexdigest()
    assert img_upload["filesize"] == media.aes_ecb_padded_size(len(png_bytes))
    assert img_upload["no_need_thumb"] is True
    assert len(img_upload["aeskey"]) == 32
    key = bytes.fromhex(img_upload["aeskey"])
    assert media.aes_ecb_decrypt(state["ciphers"][0], key) == png_bytes

    img_item = state["sent"][1]["msg"]["item_list"][0]
    assert img_item["type"] == 2
    assert img_item["image_item"]["media"]["encrypt_query_param"] == "enc-param"
    assert img_item["image_item"]["media"]["aes_key"] == base64.b64encode(
        img_upload["aeskey"].encode("ascii")
    ).decode("ascii")
    assert img_item["image_item"]["mid_size"] == img_upload["filesize"]

    # 3) 普通文件：file_item 带文件名与明文长度
    file_upload = state["upload_req"][1]
    assert file_upload["media_type"] == media.UPLOAD_MEDIA_FILE
    file_key = bytes.fromhex(file_upload["aeskey"])
    assert media.aes_ecb_decrypt(state["ciphers"][1], file_key) == b"hello"
    file_item = state["sent"][2]["msg"]["item_list"][0]
    assert file_item["type"] == 4
    assert file_item["file_item"]["file_name"] == "note.txt"
    assert file_item["file_item"]["len"] == "5"
    # 出站消息已写引用缓存
    assert store.find_quote("acc-1", "peer@im.wechat", "srv-1")["body"].startswith("完成")


async def test_outbound_without_context_token_raises(db):
    channel = WeixinChannel(
        lambda *a, **k: None,
        {"token": "bot-token", "employee_id": "emp-1", "tenant_id": "default"},
        state_store=WeixinStateStore(db, "default"),
        api_client=SimpleNamespace(),
    )
    with pytest.raises(RuntimeError, match="context_token"):
        await channel.send(OutboxMessage(chat_id="peer@im.wechat", content="hi"))


async def test_burst_collector_merges_by_peer_and_orders_by_client_seq():
    flushed: list[list[dict]] = []
    collector = BurstCollector(
        flushed.append,
        BurstConfig(idle_ms=10, span_ms=1500, reorder_ms=20, max_messages=20, max_media=20),
    )
    peer = "peer@im.wechat"
    text_msg = {
        "from_user_id": peer,
        "client_id": f"{peer}@weclaw_1700000000_2_xwechat_2",
        "create_time_ms": 1200,
        "item_list": [{"type": 1, "text_item": {"text": "你好"}}],
    }
    image_msg = {
        "from_user_id": peer,
        "client_id": f"{peer}@weclaw_1700000000_1_xwechat_1",
        "create_time_ms": 1100,
        "item_list": [{"type": 2, "image_item": {}}],
    }
    collector.append(text_msg)
    collector.append(image_msg)
    await asyncio.sleep(0.08)
    assert len(flushed) == 1
    assert [m["client_id"] for m in flushed[0]] == [
        image_msg["client_id"], text_msg["client_id"],
    ]

    # slash 指令立即单独 flush，不参与合并
    flushed.clear()
    collector.append({
        "from_user_id": peer,
        "client_id": f"{peer}@weclaw_1700000000_3_xwechat_3",
        "create_time_ms": 1300,
        "item_list": [{"type": 1, "text_item": {"text": "/reset"}}],
    })
    assert len(flushed) == 1
    assert flushed[0][0]["item_list"][0]["text_item"]["text"] == "/reset"


async def test_burst_defaults_cover_picture_then_voice_text_gap():
    """图片先到、3 秒语音/文字后到（约 3012ms）应按一次发送合并。"""
    cfg = resolve_burst_config({})
    assert cfg.idle_ms == 1200
    assert cfg.span_ms == 12000
    assert cfg.reorder_ms == 8000

    flushed: list[list[dict]] = []
    collector = BurstCollector(
        flushed.append,
        BurstConfig(idle_ms=10, span_ms=12000, reorder_ms=30, max_messages=20, max_media=20),
    )
    peer = "peer@im.wechat"
    image_msg = {
        "from_user_id": peer,
        "client_id": f"{peer}@weclaw_1700000000_1_xwechat_1",
        "create_time_ms": 1000,
        "item_list": [{"type": 2, "image_item": {}}],
    }
    voice_text_msg = {
        "from_user_id": peer,
        "client_id": f"{peer}@weclaw_1700000000_2_xwechat_2",
        "create_time_ms": 4012,
        "item_list": [{"type": 3, "voice_item": {"text": "这是什么酒"}}],
    }
    collector.append(image_msg)
    collector.append(voice_text_msg)
    await asyncio.sleep(0.08)
    assert len(flushed) == 1
    assert [m["create_time_ms"] for m in flushed[0]] == [1000, 4012]


async def test_poll_loop_retries_backs_off_and_pauses_on_stale_token():
    channel = WeixinChannel(
        lambda *a, **k: None,
        {"token": "t", "employee_id": "emp", "tenant_id": "default"},
        state_store=WeixinStateStore(None),
    )

    class StopLoop(Exception):
        pass

    class FakeApi:
        def __init__(self, responses):
            self.responses = list(responses)

        async def get_updates(self, buf, timeout_ms=None):
            return self.responses.pop(0)

    sleeps: list[int] = []

    async def fake_sleep(ms: int) -> None:
        sleeps.append(ms)
        raise StopLoop()

    channel._sleep_ms = fake_sleep
    channel._running = True
    channel._api = FakeApi([{"ret": -14, "errcode": -14}])
    with pytest.raises(StopLoop):
        await channel._poll_loop()
    assert sleeps == [channel.stale_token_pause_ms]

    # 连续失败：前两次 retry，达到阈值后 backoff
    sleeps.clear()

    async def fake_sleep_three(ms: int) -> None:
        sleeps.append(ms)
        if len(sleeps) >= 3:
            raise StopLoop()

    channel._sleep_ms = fake_sleep_three
    channel._running = True
    channel._api = FakeApi([{"ret": 5, "errmsg": "err"}] * 3)
    with pytest.raises(StopLoop):
        await channel._poll_loop()
    assert sleeps == [channel.retry_ms, channel.retry_ms, channel.backoff_ms]


async def test_poll_loop_persists_buf_and_delivers_message(db):
    delivered: list[SimpleNamespace] = []

    async def fake_inbox(employee_id, envelope, *, session_id=None, stream=None):
        delivered.append(SimpleNamespace(employee_id=employee_id, envelope=envelope))
        return SimpleNamespace(final_text=None, attachments=[])

    store = WeixinStateStore(db, "default")
    channel = WeixinChannel(
        fake_inbox,
        {
            "token": "t",
            "employee_id": "emp",
            "tenant_id": "default",
            "burst_enabled": False,
        },
        state_store=store,
    )

    class StopLoop(Exception):
        pass

    msg = {
        "message_id": "m-1",
        "from_user_id": "peer@im.wechat",
        "create_time_ms": 1000,
        "context_token": "ctx-1",
        "item_list": [{"type": 1, "text_item": {"text": "你好"}}],
    }

    class FakeApi:
        def __init__(self):
            self.responses = [{
                "ret": 0,
                "msgs": [msg],
                "get_updates_buf": "buf-9",
                "longpolling_timeout_ms": 1234,
            }]

        async def get_updates(self, buf, timeout_ms=None):
            if self.responses:
                return self.responses.pop(0)
            raise StopLoop()

    async def fake_sleep(ms: int) -> None:
        raise StopLoop()

    channel._api = FakeApi()
    channel._running = True
    channel._sleep_ms = fake_sleep
    with pytest.raises(StopLoop):
        await channel._poll_loop()
    await asyncio.sleep(0.05)

    assert store.load_sync_buf("legacy") == "buf-9"
    assert store.get_context_token("legacy", "peer@im.wechat") == "ctx-1"
    assert channel.long_poll_timeout_ms == 1234
    assert len(delivered) == 1
    assert delivered[0].envelope.content == "你好"
