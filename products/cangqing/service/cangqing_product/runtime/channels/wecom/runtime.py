"""企微渠道运行时（wecom-aibot-sdk WebSocket：文本/图片/文件收发 + 流式）。"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import os
import re
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any

from cangqing_product.runtime.channels.base import (
    BaseChannel,
    ChannelEnvelope,
    ChannelPolicy,
    FileRef,
    OutboxMessage,
)

logger = logging.getLogger("cangqing_product.runtime.channels.wecom")

#: 每个 chat 只保留最近的原帧用于 reply；断线后旧帧可能失效，回退到主动发送。
_MAX_FRAMES = 200
#: 单条消息最多处理多少个附件（mixed 消息可能带多个）。
_MAX_ATTACHMENTS = 10
#: 文本/流式内容上限（企微 markdown/stream 单条约 4000 字符）。
_MAX_TEXT = 4000


class WecomChannel(BaseChannel):
    name = "wecom"

    def __init__(self, inbox: Any, credentials: dict[str, Any] | None = None) -> None:
        creds = credentials or {}
        super().__init__(name="wecom", inbox=inbox, policy=_policy(creds))
        self.tenant_id = str(creds.get("tenant_id") or "default")
        self.bot_id = str(creds.get("bot_id") or "")
        self.bot_name = str(creds.get("bot_name") or "").strip()
        self.secret = str(creds.get("secret") or "")
        self.employee_id = str(creds.get("employee_id") or "")
        #: 来源账号 id（channel_account.id，docs/85 P2.5）：落 session.account_id。
        self.account_id = str(creds.get("account_id") or "").strip()
        #: 可选：把渠道会话绑定到项目工作区，启用技能/办公文件产出工具。
        self.project_id = str(creds.get("project_id") or "").strip()
        self._client: Any = None
        self._frames: OrderedDict[str, Any] = OrderedDict()
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._connect_task: asyncio.Task | None = None

    async def start(self) -> None:
        if not self.bot_id or not self.secret:
            logger.warning("企微渠道缺少 bot_id/secret，跳过启动")
            return
        try:
            from wecom_aibot_sdk import WSClient, WSClientOptions
        except ImportError as e:  # pragma: no cover
            logger.error("企微运行时缺少 wecom-aibot-sdk: %s", e)
            return
        self._client = WSClient(
            WSClientOptions(
                bot_id=self.bot_id,
                secret=self.secret,
                reconnect_interval=1000,
                max_reconnect_attempts=-1,
                heartbeat_interval=30000,
            )
        )
        self._client.on("message", self._on_message)
        # 不让渠道连接阻塞整个 channel 服务启动；SDK 自己会重连。
        self._connect_task = asyncio.create_task(self._client.connect_async())
        self._connect_task.add_done_callback(_log_connect_task)
        try:
            await asyncio.wait_for(asyncio.shield(self._connect_task), timeout=8)
        except asyncio.TimeoutError:
            logger.warning("企微连接仍在建立，channel 服务先启动，SDK 继续重连")
        except Exception:  # noqa: BLE001 - 启动失败不能拖垮整个 channel 服务
            logger.exception("企微连接启动失败，channel 服务继续运行")
        logger.info("企微 WebSocket 运行时已启动")

    async def stop(self) -> None:
        client, self._client = self._client, None
        task, self._connect_task = self._connect_task, None
        if task is not None and not task.done():
            task.cancel()
        if client is not None:
            try:
                await asyncio.wait_for(client.disconnect(), timeout=8)
            except Exception:  # noqa: BLE001
                logger.exception("企微连接关闭失败")
        self._frames.clear()

    async def send(self, out: OutboxMessage) -> None:
        """出站：文本走 reply/主动发送，附件走 upload_media + reply_media。"""
        if self._client is None:
            raise RuntimeError("企微运行未启动，无法发送")
        text = (out.content or "").strip()
        frame = self._frames.get(out.chat_id)
        if text:
            body = {"msgtype": "markdown", "markdown": {"content": text[:_MAX_TEXT]}}
            if frame is not None:
                try:
                    await self._client.reply(frame, body)
                except Exception:  # noqa: BLE001 - 原帧在重连后可能失效，回退主动发送
                    logger.warning("企微原帧回复失败，回退主动发送: chat=%s", out.chat_id)
                    await self._client.send_message(out.chat_id, body)
            else:
                await self._client.send_message(out.chat_id, body)
        # 文本已占用原帧回复，附件改用主动发送；只有纯附件时才用 reply_media。
        use_frame = frame if not text else None
        for item in out.attachments:
            if await self._send_attachment(out.chat_id, item, use_frame):
                use_frame = None  # 原帧只能回复一次，后续附件走主动发送

    async def _send_attachment(
        self, chat_id: str, item: FileRef, frame: Any | None,
    ) -> bool:
        """上传并发送单个附件；失败只记日志，不阻断其他附件。"""
        path = str(item.ref or "")
        if not path or not Path(path).is_file():
            logger.warning("企微附件不存在，已跳过: %s", item.name)
            return False
        client = self._client
        try:
            if frame is not None and hasattr(client, "reply_media"):
                await client.reply_media(frame, path)
            elif hasattr(client, "send_media_message"):
                await client.send_media_message(chat_id, path)
            else:  # 兼容测试替身/旧 SDK：先上传再按媒体消息发送
                result = await client.upload_media(path)
                body = {
                    "msgtype": result.media_type,
                    result.media_type: {"media_id": result.media_id},
                }
                await client.send_message(chat_id, body)
            return True
        except Exception:  # noqa: BLE001 - 单个附件失败不阻断回复
            logger.exception("企微附件发送失败: chat=%s name=%s", chat_id, item.name)
            if frame is not None and hasattr(client, "send_media_message"):
                try:
                    await client.send_media_message(chat_id, path)
                    return True
                except Exception:  # noqa: BLE001
                    logger.exception("企微附件主动发送失败: chat=%s name=%s", chat_id, item.name)
            return False

    def open_stream(self, envelope: ChannelEnvelope) -> Any | None:
        """企微流式：模型 delta → reply_stream，结束 finish（不重发最终文本）。"""
        if not _streaming_enabled():
            return None
        frame = self._frames.get(envelope.chat_id)
        if frame is None or self._client is None:
            return None
        return _WecomStream(self, frame)

    async def _on_message(self, frame: Any) -> None:
        try:
            body = getattr(frame, "body", None)
            if not isinstance(body, dict):
                return
            msgtype = str(body.get("msgtype") or "")
            msg_id = str(body.get("msgid") or "")
            from_user = body.get("from") or {}
            sender = str(from_user.get("userid") or from_user.get("user_id") or "")
            chat_id = str(body.get("chatid") or sender)
            raw_chattype = str(body.get("chattype") or body.get("chat_type") or "")
            chattype = "group" if raw_chattype == "group" else ("single" if raw_chattype else "")
            sender_name = str(
                from_user.get("name") or from_user.get("display_name") or ""
            ).strip()
            chat_info = body.get("chat") if isinstance(body.get("chat"), dict) else {}
            chat_name = str(
                body.get("chatname") or body.get("chat_name")
                or body.get("group_name") or chat_info.get("name") or ""
            ).strip()
            if not sender or not chat_id:
                return
            # 群聊先按“不下载附件”的文本/原始 @ 字段判断，避免忽略消息也下载文件。
            if chattype == "group" and not self._group_allowed(body, _text_hint(body, msgtype)):
                logger.info(
                    "企微群消息未命中 @，已忽略: chat=%s msgtype=%s keys=%s",
                    chat_id, msgtype, sorted(body.keys()),
                )
                return
            if msg_id:
                if msg_id in self._seen:
                    return
                # 先占位防止并发重复处理；失败时移除，允许平台重试后重新入站。
                self._seen[msg_id] = None
                while len(self._seen) > 500:
                    self._seen.popitem(last=False)
            self._frames[chat_id] = frame
            self._frames.move_to_end(chat_id)
            while len(self._frames) > _MAX_FRAMES:
                self._frames.popitem(last=False)
            employee_id = self.employee_id or _first_active_employee()
            if not employee_id:
                logger.warning("企微收到消息但没有可上岗员工")
                return
            try:
                text = ""
                attachments: list[FileRef] = []
                if msgtype == "text":
                    text = str((body.get("text") or {}).get("content") or "").strip()
                elif msgtype == "voice":
                    # 企微已把语音转成文本；没有转写时给模型一个明确提示。
                    text = str((body.get("voice") or {}).get("content") or "").strip()
                    if not text:
                        text = "（用户发送了一条语音，企微未返回转写文本）"
                elif msgtype == "image":
                    attachments = await self._image_attachments(body, msg_id, chat_id)
                elif msgtype == "file":
                    attachments = await self._file_attachments(body, msg_id, chat_id)
                elif msgtype == "mixed":
                    text, attachments = await self._mixed_parts(body, msg_id, chat_id)
                else:
                    return
                if not text and not attachments:
                    return
                await self.deliver(
                    ChannelEnvelope(
                        channel="wecom",
                        chat_id=chat_id,
                        sender=sender,
                        msg_type=msgtype,
                        content=text,
                        attachments=attachments,
                        raw={
                            "msgid": msg_id,
                            "chattype": chattype,
                            "chat_type": chattype or "single",
                            **({"sender_name": sender_name} if sender_name else {}),
                            **({"chat_name": chat_name} if chat_name else {}),
                            **({"account_id": self.account_id} if self.account_id else {}),
                            "attachment_count": len(attachments),
                            **({"project_id": self.project_id} if self.project_id else {}),
                        },
                    ),
                    employee_id,
                )
            except Exception:
                # 处理失败不标记为已处理，让平台重连后的重投仍能进来。
                if msg_id:
                    self._seen.pop(msg_id, None)
                raise
        except Exception:  # noqa: BLE001 - 单条消息不拖垮连接
            logger.exception("企微消息处理失败")

    async def _image_attachments(
        self, body: dict[str, Any], msg_id: str, chat_id: str
    ) -> list[FileRef]:
        image = body.get("image") if isinstance(body.get("image"), dict) else {}
        return [
            await self._download_ref(
                url=str(image.get("url") or image.get("download_url") or ""),
                aes_key=str(image.get("aeskey") or image.get("aes_key") or ""),
                name=str(image.get("name") or f"image-{msg_id or uuid.uuid4().hex}"),
                msg_id=msg_id,
                chat_id=chat_id,
                default_mime="image/*",
            )
        ]

    async def _file_attachments(
        self, body: dict[str, Any], msg_id: str, chat_id: str
    ) -> list[FileRef]:
        info = body.get("file") if isinstance(body.get("file"), dict) else {}
        return [
            await self._download_ref(
                url=str(info.get("url") or info.get("download_url") or ""),
                aes_key=str(info.get("aeskey") or info.get("aes_key") or ""),
                name=str(info.get("name") or info.get("filename") or f"file-{msg_id or uuid.uuid4().hex}"),
                msg_id=msg_id,
                chat_id=chat_id,
            )
        ]

    async def _mixed_parts(
        self, body: dict[str, Any], msg_id: str, chat_id: str
    ) -> tuple[str, list[FileRef]]:
        mixed = body.get("mixed")
        if isinstance(mixed, dict):
            items = mixed.get("msg_item") or mixed.get("items") or []
        elif isinstance(mixed, list):
            items = mixed
        else:
            items = []
        texts: list[str] = []
        attachments: list[FileRef] = []
        for index, item in enumerate(list(items)[:_MAX_ATTACHMENTS]):
            if not isinstance(item, dict):
                continue
            item_type = str(item.get("type") or "")
            if item_type == "text":
                value = item.get("text")
                if isinstance(value, dict):
                    content = str(value.get("content") or "").strip()
                    if content:
                        texts.append(content)
            elif item_type == "image":
                image = item.get("image") if isinstance(item.get("image"), dict) else {}
                attachments.append(
                    await self._download_ref(
                        url=str(image.get("url") or image.get("download_url") or ""),
                        aes_key=str(image.get("aeskey") or image.get("aes_key") or ""),
                        name=str(image.get("name") or f"image-{msg_id or uuid.uuid4().hex}-{index}"),
                        msg_id=msg_id,
                        chat_id=chat_id,
                        default_mime="image/*",
                    )
                )
        return "\n".join(texts).strip(), attachments

    async def _download_ref(
        self,
        *,
        url: str,
        aes_key: str,
        name: str,
        msg_id: str,
        chat_id: str,
        default_mime: str | None = None,
    ) -> FileRef:
        """下载并解密企微附件到本地；失败时保留元数据、路径为空。"""
        safe_original = str(name or f"attachment-{uuid.uuid4().hex}")
        size = 0
        ref = ""
        mime = _guess_mime(safe_original) or default_mime
        if url and self._client is not None and hasattr(self._client, "download_file"):
            try:
                data, remote_name = await self._client.download_file(url, aes_key or None)
                if remote_name:
                    safe_original = str(remote_name)
                limit = _max_attachment_bytes()
                if len(data) > limit:
                    raise ValueError(f"附件超过 {limit // (1024 * 1024)}MB 限制")
                path = self._attachment_dir(chat_id) / (
                    f"{_safe_name(msg_id or uuid.uuid4().hex, 'msg')}-"
                    f"{_safe_name(safe_original, 'file')}"
                )
                path.write_bytes(data)
                ref = str(path)
                size = len(data)
                mime = _guess_mime(safe_original) or default_mime
            except Exception:  # noqa: BLE001 - 单个附件失败不阻断整条消息
                logger.exception("企微附件下载失败: msg=%s name=%s", msg_id, safe_original)
        return FileRef(name=safe_original, size=size, mime_type=mime, ref=ref)

    def _attachment_dir(self, chat_id: str) -> Path:
        root = (
            Path(os.environ.get("CQ_DATA_DIR") or "runtime")
            / "channel-files"
            / _safe_name(self.tenant_id, "default")
            / self.name
            / _safe_name(chat_id, "chat")
        )
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _group_allowed(self, body: dict[str, Any], text: str) -> bool:
        """群聊策略：ignore 不响应；all 全部响应；mention 仅 @ 机器人时响应。

        企微 SDK 没有统一的 mention 字段，这里优先看原始帧里的 @ 信息，
        再按机器人名称/文本兜底；真实租户联调时按实际帧再收紧。
        """
        policy = self.policy.group_policy
        if policy == "all":
            return True
        if policy != "mention":
            return False
        for key in (
            "mention", "mentions", "at_list", "at_users",
            "mentioned_list", "mention_list",
        ):
            if key in body and _contains_bot(body[key], self.bot_id, self.bot_name):
                return True
        if self.bot_id and f"@{self.bot_id}" in text:
            return True
        if self.bot_name and f"@{self.bot_name}" in text:
            return True
        return text.lstrip().startswith("@")


def _log_connect_task(task: asyncio.Task) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("企微 WebSocket 连接任务失败: %s", type(exc).__name__)


class _WecomStream:
    """企微流式回复 sink：模型增量 → ``reply_stream``，结束 ``finish``。

    企微每次推送整段内容（覆盖显示），因此本地累积增量；换轮次时清空缓冲，
    最终以 ``finish`` 的完整文本为准，渠道层不再重发，避免重复消息。
    """

    def __init__(self, channel: WecomChannel, frame: Any) -> None:
        self.channel = channel
        self.frame = frame
        self.stream_id = f"stream-{uuid.uuid4().hex}"
        self.content = ""
        self.sent = False
        self.finished = False
        self.enabled = True
        self._last_sent = 0.0

    async def turn(self) -> None:
        """新一轮模型调用：重置增量缓冲，避免把过程文本拼进最终回答。"""
        self.content = ""

    async def push(self, delta: str) -> None:
        if not self.enabled or not delta:
            return
        self.content += delta
        now = time.monotonic()
        if self.sent and now - self._last_sent < _stream_interval_seconds():
            return
        await self._send(self.content[:_MAX_TEXT], finish=False)

    async def finish(self, final_text: str | None) -> bool:
        """收尾；True 表示最终文本已由流式发出（渠道层不再重发）。"""
        if self.finished:
            return self.sent
        self.finished = True
        if not self.enabled or not self.sent:
            # 没有产生过流式内容：交给渠道层一次性发送（含附件）。
            return False
        text = (final_text if final_text is not None else self.content)[:_MAX_TEXT]
        return await self._send(text, finish=True)

    async def _send(self, content: str, *, finish: bool) -> bool:
        client = self.channel._client
        if client is None:
            self.enabled = False
            return False
        try:
            await client.reply_stream(self.frame, self.stream_id, content, finish=finish)
        except Exception:  # noqa: BLE001 - 流式失败回退一次性发送
            logger.warning("企微流式回复失败，回退一次性发送", exc_info=True)
            self.enabled = False
            return False
        self.sent = True
        self._last_sent = time.monotonic()
        return True


def _streaming_enabled() -> bool:
    return str(os.environ.get("CQ_CHANNEL_STREAM", "1")).strip().lower() not in (
        "0", "false", "off", "no",
    )


def _stream_interval_seconds() -> float:
    try:
        ms = int(os.environ.get("CQ_CHANNEL_STREAM_INTERVAL_MS", "500"))
    except ValueError:
        ms = 500
    return max(0, min(ms, 5000)) / 1000.0


def _safe_name(value: str, fallback: str) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "")).strip("._")
    return text[:80] or fallback


def _guess_mime(name: str) -> str | None:
    return mimetypes.guess_type(name)[0]


def _max_attachment_bytes() -> int:
    try:
        mb = max(1, min(int(os.environ.get("CQ_CHANNEL_FILE_MAX_MB", "50")), 200))
    except ValueError:
        mb = 50
    return mb * 1024 * 1024


def _contains_bot(value: Any, bot_id: str, bot_name: str) -> bool:
    if isinstance(value, str):
        return bool(bot_id and bot_id in value) or bool(bot_name and bot_name in value)
    if isinstance(value, dict):
        return any(_contains_bot(item, bot_id, bot_name) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_bot(item, bot_id, bot_name) for item in value)
    return False


def _text_hint(body: dict[str, Any], msgtype: str) -> str:
    """不下载附件，只取文本用于群聊 @ 判断。"""
    if msgtype == "text":
        return str((body.get("text") or {}).get("content") or "")
    if msgtype == "voice":
        return str((body.get("voice") or {}).get("content") or "")
    if msgtype == "mixed":
        mixed = body.get("mixed")
        items = (
            mixed.get("msg_item") or mixed.get("items") or []
            if isinstance(mixed, dict) else mixed if isinstance(mixed, list) else []
        )
        texts = []
        for item in items:
            if isinstance(item, dict) and item.get("type") == "text":
                value = item.get("text")
                if isinstance(value, dict):
                    texts.append(str(value.get("content") or ""))
        return "\n".join(texts)
    return ""


def _policy(creds: dict[str, Any]) -> ChannelPolicy:
    raw = str(creds.get("allow_from") or "").strip()
    allow = [x.strip() for x in raw.split(",") if x.strip()] if raw else None
    group_policy = str(creds.get("group_policy") or "ignore").strip().lower()
    if group_policy not in ("ignore", "mention", "all"):
        group_policy = "ignore"
    return ChannelPolicy(allow_from=allow, group_policy=group_policy)


def _first_active_employee() -> str:
    try:
        from cangqing_product.runtime.storage.db import Database

        db = Database()
        rows = db.query(
            "SELECT id FROM employee WHERE status = ? AND tenant_id = ? "
            "ORDER BY created_at ASC LIMIT 1",
            ("active", db.tenant_id),
        )
        return str(rows[0][0]) if rows else ""
    except Exception:
        return ""
