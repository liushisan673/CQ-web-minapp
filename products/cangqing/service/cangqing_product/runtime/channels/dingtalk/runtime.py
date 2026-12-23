"""钉钉渠道运行时（M2 基础版：dingtalk-stream + sessionWebhook 文本回复）。"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from cangqing_product.runtime.channels.base import BaseChannel, ChannelPolicy, OutboxMessage

logger = logging.getLogger("cangqing_product.runtime.channels.dingtalk")

try:  # SDK 可选：缺依赖时运行时报错，不阻塞其他渠道
    from dingtalk_stream import AckMessage, Credential, DingTalkStreamClient
    from dingtalk_stream.chatbot import ChatbotHandler, ChatbotMessage

    _SDK_AVAILABLE = True
except ImportError:  # pragma: no cover
    _SDK_AVAILABLE = False
    AckMessage = None  # type: ignore[assignment]
    Credential = None  # type: ignore[assignment]
    DingTalkStreamClient = None  # type: ignore[assignment]
    ChatbotHandler = object  # type: ignore[assignment,misc]
    ChatbotMessage = None  # type: ignore[assignment]


class DingTalkChannel(BaseChannel):
    name = "dingtalk"

    def __init__(self, inbox: Any, credentials: dict[str, Any] | None = None) -> None:
        creds = credentials or {}
        super().__init__(name="dingtalk", inbox=inbox, policy=_policy(creds))
        self.client_id = str(creds.get("client_id") or "")
        self.client_secret = str(creds.get("client_secret") or "")
        self.employee_id = str(creds.get("employee_id") or "")
        self.account_id = str(creds.get("account_id") or "").strip()
        self.project_id = str(creds.get("project_id") or "").strip()
        self._client: Any = None
        self._task: asyncio.Task | None = None
        self._webhooks: dict[str, str] = {}
        self._http: httpx.AsyncClient | None = None

    async def start(self) -> None:
        if not _SDK_AVAILABLE:
            logger.error("钉钉运行时缺少 dingtalk-stream")
            return
        if not self.client_id or not self.client_secret:
            logger.warning("钉钉渠道缺少 client_id/client_secret，跳过启动")
            return
        self._client = DingTalkStreamClient(Credential(self.client_id, self.client_secret))
        handler = _ChatbotHandler(self)
        self._client.register_callback_handler(ChatbotMessage.TOPIC, handler)
        self._http = httpx.AsyncClient(timeout=20)
        self._task = asyncio.create_task(self._client.start())
        logger.info("钉钉 Stream 运行时已启动")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                logger.exception("钉钉 Stream 停止失败")
        if self._http is not None:
            await self._http.aclose()
            self._http = None
        self._client = None

    async def send(self, out: OutboxMessage) -> None:
        webhook = self._webhooks.get(out.chat_id)
        if not webhook or self._http is None:
            raise RuntimeError("钉钉会话 webhook 不存在或已过期，无法发送")
        resp = await self._http.post(
            webhook,
            json={"msgtype": "text", "text": {"content": out.content[:4000]}},
        )
        resp.raise_for_status()

    async def _on_chatbot(self, callback: Any) -> tuple[Any, str]:
        data = getattr(callback, "data", None)
        if not isinstance(data, dict):
            return AckMessage.STATUS_OK, "ignored"
        msg = ChatbotMessage.from_dict(data)
        text = str(getattr(getattr(msg, "text", None), "content", "") or "").strip()
        if not text:
            return AckMessage.STATUS_OK, "ignored"
        chat_id = str(msg.conversation_id or msg.sender_staff_id or msg.sender_id or "")
        sender = str(msg.sender_staff_id or msg.sender_id or "")
        if not chat_id or not sender:
            return AckMessage.STATUS_OK, "ignored"
        if msg.session_webhook:
            self._webhooks[chat_id] = str(msg.session_webhook)
        employee_id = self.employee_id or _first_active_employee()
        if not employee_id:
            logger.warning("钉钉收到消息但没有可上岗员工")
            return AckMessage.STATUS_OK, "ignored"
        raw = {
            "message_id": msg.message_id,
            "conversation_type": msg.conversation_type,
            # 钉钉 conversationType：1 单聊、2 群聊。
            "chat_type": "group" if str(msg.conversation_type or "").strip() == "2" else "single",
        }
        if self.account_id:
            raw["account_id"] = self.account_id
        if self.project_id:
            raw["project_id"] = self.project_id
        await self.deliver_text(
            employee_id, chat_id, sender, text, raw=raw,
        )
        return AckMessage.STATUS_OK, "OK"


class _ChatbotHandler(ChatbotHandler):  # type: ignore[misc,valid-type]
    def __init__(self, channel: DingTalkChannel) -> None:
        super().__init__()
        self.channel = channel

    async def process(self, callback: Any) -> tuple[Any, str]:
        return await self.channel._on_chatbot(callback)


def _policy(creds: dict[str, Any]) -> ChannelPolicy:
    raw = str(creds.get("allow_from") or "").strip()
    allow = [x.strip() for x in raw.split(",") if x.strip()] if raw else None
    return ChannelPolicy(allow_from=allow)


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
