"""M2 渠道消息运行时入站解析回归（不建立真实平台连接）。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from cangqing_product.runtime.channels.dingtalk.runtime import DingTalkChannel
from cangqing_product.runtime.channels.feishu.runtime import FeishuChannel
from cangqing_product.runtime.channels.manager import RUNTIME_READY
from cangqing_product.runtime.channels.registry import discover_plugins, load_runtime
from cangqing_product.runtime.channels.wecom.runtime import WecomChannel


class FakeInbox:
    def __init__(self) -> None:
        self.calls = []
        self.streams = []

    async def __call__(self, employee_id, envelope, *, session_id=None, stream=None):
        self.calls.append((employee_id, envelope))
        self.streams.append(stream)
        return SimpleNamespace(final_text=None)


def feishu_event(text: str = "帮我看付款条款") -> SimpleNamespace:
    return SimpleNamespace(
        event=SimpleNamespace(
            sender=SimpleNamespace(
                sender_type="user",
                sender_id=SimpleNamespace(open_id="ou_demo"),
            ),
            message=SimpleNamespace(
                message_id="om_1",
                message_type="text",
                chat_id="oc_demo",
                chat_type="p2p",
                content=json.dumps({"text": text}, ensure_ascii=False),
            ),
        )
    )


def test_feishu_runtime_parses_text():
    inbox = FakeInbox()
    channel = FeishuChannel(inbox, {"employee_id": "contract-reviewer"})
    asyncio.run(channel._on_event(feishu_event("帮我看付款条款")))
    assert len(inbox.calls) == 1
    employee_id, envelope = inbox.calls[0]
    assert employee_id == "contract-reviewer"
    assert envelope.channel == "feishu"
    assert envelope.chat_id == "oc_demo"
    assert envelope.sender == "ou_demo"
    assert envelope.content == "帮我看付款条款"


def test_wecom_runtime_parses_text_and_dedupes():
    inbox = FakeInbox()
    channel = WecomChannel(inbox, {"employee_id": "contract-reviewer"})
    frame = SimpleNamespace(
        body={
            "msgtype": "text",
            "text": {"content": "合同风险"},
            "msgid": "msg-1",
            "from": {"userid": "zhangsan"},
            "chatid": "chat-1",
        }
    )
    asyncio.run(channel._on_message(frame))
    asyncio.run(channel._on_message(frame))
    assert len(inbox.calls) == 1
    _employee_id, envelope = inbox.calls[0]
    assert envelope.channel == "wecom"
    assert envelope.sender == "zhangsan"
    assert envelope.chat_id == "chat-1"
    assert envelope.content == "合同风险"


def test_dingtalk_runtime_parses_text_and_stores_webhook():
    inbox = FakeInbox()
    channel = DingTalkChannel(inbox, {"employee_id": "contract-reviewer"})
    callback = SimpleNamespace(
        data={
            "msgtype": "text",
            "text": {"content": "帮我查客户"},
            "msgId": "ding-1",
            "senderStaffId": "staff-1",
            "senderId": "sender-1",
            "conversationId": "cid-1",
            "conversationType": "1",
            "sessionWebhook": "https://example.invalid/webhook",
        }
    )
    code, _msg = asyncio.run(channel._on_chatbot(callback))
    assert code == 200
    assert len(inbox.calls) == 1
    _employee_id, envelope = inbox.calls[0]
    assert envelope.channel == "dingtalk"
    assert envelope.chat_id == "cid-1"
    assert envelope.sender == "staff-1"
    assert channel._webhooks["cid-1"].startswith("https://example.invalid/")


def test_all_four_runtimes_registered_and_ready():
    plugins = discover_plugins()
    for name in ("feishu", "wecom", "dingtalk"):
        assert name in plugins
        cls = load_runtime(plugins[name].runtime)
        assert cls.name == name
        assert name in RUNTIME_READY


def _wecom_frame(
    text: str = "合同风险",
    msgid: str = "msg-1",
    chattype: str = "single",
    chatid: str = "chat-1",
) -> SimpleNamespace:
    return SimpleNamespace(
        body={
            "msgtype": "text",
            "text": {"content": text},
            "msgid": msgid,
            "chattype": chattype,
            "from": {"userid": "zhangsan"},
            "chatid": chatid,
        }
    )


def test_wecom_group_policy_ignore_and_all():
    ignored = FakeInbox()
    channel = WecomChannel(ignored, {"employee_id": "emp", "group_policy": "ignore"})
    asyncio.run(channel._on_message(_wecom_frame(chattype="group")))
    assert ignored.calls == []

    allowed = FakeInbox()
    channel = WecomChannel(allowed, {"employee_id": "emp", "group_policy": "all"})
    asyncio.run(channel._on_message(_wecom_frame(chattype="group")))
    assert len(allowed.calls) == 1


def test_wecom_group_mention_requires_at():
    skipped = FakeInbox()
    channel = WecomChannel(
        skipped, {"employee_id": "emp", "group_policy": "mention", "bot_name": "合同助手"}
    )
    asyncio.run(channel._on_message(_wecom_frame("帮我看合同", chattype="group")))
    assert skipped.calls == []

    mentioned = FakeInbox()
    channel = WecomChannel(
        mentioned, {"employee_id": "emp", "group_policy": "mention", "bot_name": "合同助手"}
    )
    asyncio.run(channel._on_message(_wecom_frame("@合同助手 帮我看合同", chattype="group")))
    assert len(mentioned.calls) == 1


def test_wecom_multiturn_same_chat_keeps_two_messages():
    inbox = FakeInbox()
    channel = WecomChannel(inbox, {"employee_id": "emp"})
    asyncio.run(channel._on_message(_wecom_frame("第一轮", msgid="m1")))
    asyncio.run(channel._on_message(_wecom_frame("第二轮", msgid="m2")))
    assert [call[1].content for call in inbox.calls] == ["第一轮", "第二轮"]
    assert {call[1].chat_id for call in inbox.calls} == {"chat-1"}


def test_wecom_failed_message_can_be_retried_after_reconnect():
    class FlakyInbox(FakeInbox):
        def __init__(self) -> None:
            super().__init__()
            self.fail_once = True

        async def __call__(self, employee_id, envelope, *, session_id=None, stream=None):
            if self.fail_once:
                self.fail_once = False
                raise RuntimeError("模拟断线")
            return await super().__call__(
                employee_id, envelope, session_id=session_id, stream=stream
            )

    inbox = FlakyInbox()
    channel = WecomChannel(inbox, {"employee_id": "emp"})
    frame = _wecom_frame("重连后重投", msgid="retry-1")
    asyncio.run(channel._on_message(frame))
    assert inbox.calls == []  # 第一次失败，未标记为已处理
    asyncio.run(channel._on_message(frame))
    assert len(inbox.calls) == 1  # 重投可重新入站


def test_wecom_send_falls_back_to_proactive_when_reply_fails():
    class FailingClient:
        def __init__(self) -> None:
            self.sent = []

        async def reply(self, frame, body):
            raise RuntimeError("旧帧失效")

        async def send_message(self, chat_id, body):
            self.sent.append((chat_id, body))

    channel = WecomChannel(FakeInbox(), {"employee_id": "emp"})
    channel._client = FailingClient()
    channel._frames["chat-1"] = object()
    from cangqing_product.runtime.channels.base import OutboxMessage

    asyncio.run(channel.send(OutboxMessage(chat_id="chat-1", content="回复")))
    assert channel._client.sent[0][0] == "chat-1"


def test_wecom_voice_uses_transcribed_text():
    inbox = FakeInbox()
    channel = WecomChannel(inbox, {"employee_id": "emp"})
    frame = SimpleNamespace(
        body={
            "msgtype": "voice",
            "voice": {"content": "语音转写内容"},
            "msgid": "voice-1",
            "from": {"userid": "zhangsan"},
            "chatid": "chat-1",
        }
    )
    asyncio.run(channel._on_message(frame))
    assert inbox.calls[0][1].content == "语音转写内容"


class FakeDownloadClient:
    def __init__(self, payload: bytes, filename: str) -> None:
        self.payload = payload
        self.filename = filename
        self.calls: list[tuple[str, str | None]] = []

    async def download_file(self, url: str, aes_key: str | None = None):
        self.calls.append((url, aes_key))
        return self.payload, self.filename


def test_wecom_image_downloads_and_attaches(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path))
    inbox = FakeInbox()
    channel = WecomChannel(inbox, {"employee_id": "emp", "tenant_id": "default"})
    channel._client = FakeDownloadClient(b"IMG-BYTES", "photo.jpg")
    frame = SimpleNamespace(
        body={
            "msgtype": "image",
            "image": {"url": "https://example.invalid/img", "aeskey": "aes-1"},
            "msgid": "img-1",
            "from": {"userid": "zhangsan"},
            "chatid": "chat-1",
        }
    )
    asyncio.run(channel._on_message(frame))
    envelope = inbox.calls[0][1]
    assert envelope.attachments[0].name == "photo.jpg"
    assert envelope.attachments[0].mime_type == "image/jpeg"
    assert envelope.attachments[0].size == len(b"IMG-BYTES")
    assert Path(envelope.attachments[0].ref).read_bytes() == b"IMG-BYTES"
    assert channel._client.calls == [("https://example.invalid/img", "aes-1")]


def test_wecom_file_downloads_and_attaches(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path))
    inbox = FakeInbox()
    channel = WecomChannel(inbox, {"employee_id": "emp", "tenant_id": "default"})
    channel._client = FakeDownloadClient(b"PDF-BYTES", "合同.pdf")
    frame = SimpleNamespace(
        body={
            "msgtype": "file",
            "file": {"url": "https://example.invalid/file", "aeskey": "aes-2", "name": "合同.pdf"},
            "msgid": "file-1",
            "from": {"userid": "zhangsan"},
            "chatid": "chat-1",
        }
    )
    asyncio.run(channel._on_message(frame))
    envelope = inbox.calls[0][1]
    assert envelope.attachments[0].mime_type == "application/pdf"
    assert Path(envelope.attachments[0].ref).exists()


def test_wecom_mixed_message_combines_text_and_image(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path))
    inbox = FakeInbox()
    channel = WecomChannel(inbox, {"employee_id": "emp", "tenant_id": "default"})
    channel._client = FakeDownloadClient(b"IMG", "mixed.png")
    frame = SimpleNamespace(
        body={
            "msgtype": "mixed",
            "mixed": {
                "msg_item": [
                    {"type": "text", "text": {"content": "看下这张图"}},
                    {"type": "image", "image": {"url": "https://example.invalid/m", "aeskey": "k"}},
                ]
            },
            "msgid": "mixed-1",
            "from": {"userid": "zhangsan"},
            "chatid": "chat-1",
        }
    )
    asyncio.run(channel._on_message(frame))
    envelope = inbox.calls[0][1]
    assert envelope.content == "看下这张图"
    assert len(envelope.attachments) == 1
    assert envelope.attachments[0].mime_type == "image/png"


def test_wecom_group_mention_accepts_raw_mention_fields():
    inbox = FakeInbox()
    channel = WecomChannel(
        inbox, {"employee_id": "emp", "group_policy": "mention", "bot_id": "bot-1"}
    )
    frame = SimpleNamespace(
        body={
            "msgtype": "text",
            "text": {"content": "看下"},
            "msgid": "g-1",
            "chattype": "group",
            "at_list": [{"userid": "bot-1"}],
            "from": {"userid": "zhangsan"},
            "chatid": "group-1",
        }
    )
    asyncio.run(channel._on_message(frame))
    assert len(inbox.calls) == 1


def test_runner_inbox_hints_attachments(tmp_path):
    from cangqing_product.runtime.channels.base import ChannelEnvelope, FileRef
    from cangqing_product.runtime.channels.inbox import RunnerInbox

    calls = []

    class Runner:
        async def run(self, employee_id, text, **kwargs):
            calls.append((text, kwargs))
            return SimpleNamespace(final_text=None)

    envelope = ChannelEnvelope(
        channel="wecom",
        chat_id="chat-1",
        sender="zhangsan",
        content="请查收",
        attachments=[
            FileRef(name="合同.pdf", size=3, mime_type="application/pdf", ref=str(tmp_path / "a.pdf"))
        ],
    )
    asyncio.run(RunnerInbox(Runner())(("emp"), envelope))
    text, kwargs = calls[0]
    assert "请查收" in text
    assert "[用户发送了附件]" in text
    assert "合同.pdf" in text
    assert kwargs["attachments"][0]["name"] == "合同.pdf"


# ---------------------------------------------------------------- G5b 附件/流式
class FakeMediaClient:
    """企微发送替身：记录 reply / reply_media / send_media_message 调用。"""

    def __init__(self, *, media_error: bool = False) -> None:
        self.replied: list[Any] = []
        self.media_replies: list[str] = []
        self.media_sent: list[str] = []
        self.media_error = media_error

    async def reply(self, frame, body):
        self.replied.append(body)

    async def send_message(self, chat_id, body):
        self.replied.append(body)

    async def reply_media(self, frame, file_path):
        if self.media_error:
            raise RuntimeError("原帧已失效")
        self.media_replies.append(file_path)

    async def send_media_message(self, chat_id, file_path):
        self.media_sent.append(file_path)


def test_wecom_sends_attachment_and_text(tmp_path):
    from cangqing_product.runtime.channels.base import FileRef, OutboxMessage

    doc = tmp_path / "报告.docx"
    doc.write_bytes(b"DOCX")
    channel = WecomChannel(FakeInbox(), {"employee_id": "emp"})
    channel._client = FakeMediaClient()
    channel._frames["chat-1"] = object()

    asyncio.run(channel.send(OutboxMessage(
        chat_id="chat-1", content="报告已生成",
        attachments=[FileRef(name="报告.docx", size=4, mime_type=None, ref=str(doc))],
    )))
    assert channel._client.replied[0]["msgtype"] == "markdown"
    # 文本已占用原帧回复，附件走主动发送，不与其他回复争抢原帧
    assert channel._client.media_sent == [str(doc)]


def test_wecom_attachment_only_uses_reply_media(tmp_path):
    from cangqing_product.runtime.channels.base import FileRef, OutboxMessage

    image = tmp_path / "photo.png"
    image.write_bytes(b"PNG")
    channel = WecomChannel(FakeInbox(), {"employee_id": "emp"})
    channel._client = FakeMediaClient()
    channel._frames["chat-1"] = object()

    asyncio.run(channel.send(OutboxMessage(
        chat_id="chat-1", content="",
        attachments=[FileRef(name="photo.png", size=3, mime_type="image/png", ref=str(image))],
    )))
    assert channel._client.media_replies == [str(image)]
    assert channel._client.replied == []


def test_wecom_attachment_reply_media_falls_back(tmp_path):
    from cangqing_product.runtime.channels.base import FileRef, OutboxMessage

    doc = tmp_path / "合同.pdf"
    doc.write_bytes(b"PDF")
    channel = WecomChannel(FakeInbox(), {"employee_id": "emp"})
    channel._client = FakeMediaClient(media_error=True)
    channel._frames["chat-1"] = object()

    asyncio.run(channel.send(OutboxMessage(
        chat_id="chat-1", content="",
        attachments=[FileRef(name="合同.pdf", size=3, mime_type="application/pdf", ref=str(doc))],
    )))
    assert channel._client.media_sent == [str(doc)]


class FakeStreamClient(FakeMediaClient):
    def __init__(self) -> None:
        super().__init__()
        self.streams: list[tuple[str, str, bool]] = []

    async def reply_stream(self, frame, stream_id, content, finish=False):
        self.streams.append((stream_id, content, finish))


class StreamingInbox(FakeInbox):
    """模拟内核：把模型 delta 推给渠道 sink，返回最终文本与附件。"""

    async def __call__(self, employee_id, envelope, *, session_id=None, stream=None):
        self.calls.append((employee_id, envelope))
        self.streams.append(stream)
        if stream is not None:
            await stream.turn()
            await stream.push("你好")
            await stream.push("，世界")
        return SimpleNamespace(final_text="你好，世界", attachments=[])


def test_wecom_streams_deltas_and_skips_duplicate_final(monkeypatch):
    monkeypatch.setenv("CQ_CHANNEL_STREAM_INTERVAL_MS", "0")
    inbox = StreamingInbox()
    channel = WecomChannel(inbox, {"employee_id": "emp"})
    channel._client = FakeStreamClient()
    channel._frames["chat-1"] = object()
    from cangqing_product.runtime.channels.base import ChannelEnvelope

    asyncio.run(channel.deliver(
        ChannelEnvelope(channel="wecom", chat_id="chat-1", sender="zhangsan", content="打个招呼"),
        "emp",
    ))
    streams = channel._client.streams
    assert streams[0][2] is False  # 边生成边推送
    assert streams[-1][2] is True  # 结束帧
    assert streams[-1][1] == "你好，世界"
    assert {item[0] for item in streams} == {streams[0][0]}  # 同一流 id
    assert channel._client.replied == []  # 不重复发送最终文本


def test_wecom_stream_without_frame_falls_back_to_send(monkeypatch):
    monkeypatch.setenv("CQ_CHANNEL_STREAM_INTERVAL_MS", "0")
    inbox = StreamingInbox()
    channel = WecomChannel(inbox, {"employee_id": "emp"})
    channel._client = FakeStreamClient()
    from cangqing_product.runtime.channels.base import ChannelEnvelope

    asyncio.run(channel.deliver(
        ChannelEnvelope(channel="wecom", chat_id="chat-1", sender="zhangsan", content="打个招呼"),
        "emp",
    ))
    assert channel._client.streams == []  # 无原帧 → 不开流
    assert inbox.streams == [None]
    assert channel._client.replied[0]["msgtype"] == "markdown"


def test_runner_inbox_collects_produced_files(tmp_path, monkeypatch):
    import cangqing_product.runtime.channels.inbox as inbox_module
    from cangqing_product.runtime.channels.base import ChannelEnvelope
    from cangqing_product.runtime.channels.inbox import RunnerInbox

    target = tmp_path / "交付" / "报告.docx"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"DOCX")

    class Store:
        def file_path(self, project_id, rel_path):
            assert project_id == "p1"
            assert rel_path == "交付/报告.docx"
            return target

    monkeypatch.setattr(inbox_module, "_project_store", lambda runner: Store())
    seen: list[dict] = []

    class Runner:
        async def run(self, employee_id, text, **kwargs):
            seen.append(kwargs)
            observer = kwargs["tool_observer"]
            await observer({
                "phase": "finished", "tool": "office.write_docx",
                "result": {"ok": True, "path": "交付/报告.docx"},
            })
            await observer({"phase": "started", "tool": "office.write_docx"})
            return SimpleNamespace(final_text="已生成")

    envelope = ChannelEnvelope(
        channel="wecom", chat_id="c1", sender="u1",
        content="出一份报告", raw={"project_id": "p1"},
    )
    result = asyncio.run(RunnerInbox(Runner())(("emp"), envelope))
    assert seen[0]["project_id"] == "p1"
    assert result.attachments[0]["name"] == "报告.docx"
    assert result.attachments[0]["ref"] == str(target)
    assert result.attachments[0]["size"] == 4


def test_runner_inbox_prefers_deliverables_over_staged_scripts(tmp_path, monkeypatch):
    import cangqing_product.runtime.channels.inbox as inbox_module
    from cangqing_product.runtime.channels.base import ChannelEnvelope
    from cangqing_product.runtime.channels.inbox import RunnerInbox

    files = {}
    for name in ("交付/企微电路.py", "交付/企微电路.png"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
        files[name] = path

    class Store:
        def file_path(self, project_id, rel_path):
            return files[rel_path]

    monkeypatch.setattr(inbox_module, "_project_store", lambda runner: Store())

    class Runner:
        async def run(self, employee_id, text, **kwargs):
            observer = kwargs["tool_observer"]
            await observer({
                "phase": "finished", "tool": "project.write_file",
                "result": {"ok": True, "path": "交付/企微电路.py"},
            })
            await observer({
                "phase": "finished", "tool": "skill.exec",
                "result": {"files": [{"path": "交付/企微电路.png"}]},
            })
            return SimpleNamespace(final_text="已生成")

    envelope = ChannelEnvelope(
        channel="wecom", chat_id="c1", sender="u1",
        content="画个电路图", raw={"project_id": "p1"},
    )
    result = asyncio.run(RunnerInbox(Runner())(("emp"), envelope))
    # 有技能成品时，只发 PNG，不发暂存脚本
    assert [item["name"] for item in result.attachments] == ["企微电路.png"]


def test_runner_inbox_sends_text_file_when_it_is_the_only_output(tmp_path, monkeypatch):
    import cangqing_product.runtime.channels.inbox as inbox_module
    from cangqing_product.runtime.channels.base import ChannelEnvelope
    from cangqing_product.runtime.channels.inbox import RunnerInbox

    md = tmp_path / "交付" / "方案.md"
    md.parent.mkdir(parents=True)
    md.write_bytes("# 方案".encode())

    class Store:
        def file_path(self, project_id, rel_path):
            return md

    monkeypatch.setattr(inbox_module, "_project_store", lambda runner: Store())

    class Runner:
        async def run(self, employee_id, text, **kwargs):
            await kwargs["tool_observer"]({
                "phase": "finished", "tool": "project.write_file",
                "result": {"ok": True, "path": "交付/方案.md"},
            })
            return SimpleNamespace(final_text="已生成方案")

    envelope = ChannelEnvelope(
        channel="wecom", chat_id="c1", sender="u1",
        content="写个方案 md 发我", raw={"project_id": "p1"},
    )
    result = asyncio.run(RunnerInbox(Runner())(("emp"), envelope))
    assert [item["name"] for item in result.attachments] == ["方案.md"]


def test_tool_file_paths_extracts_only_produced_files():
    from cangqing_product.runtime.channels.inbox import _tool_file_paths

    assert _tool_file_paths("skill.exec", {"files": [{"path": "交付/a.docx"}, {"size": 1}]}) == [
        "交付/a.docx"
    ]
    assert _tool_file_paths("office.write_xlsx", {"path": "交付/b.xlsx"}) == ["交付/b.xlsx"]
    assert _tool_file_paths("project.list_files", {"files": [{"path": "x"}]}) == []
    assert _tool_file_paths("skill.exec", {"files": None}) == []
