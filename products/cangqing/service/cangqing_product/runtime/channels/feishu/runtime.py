"""飞书渠道运行时（M2 基础版：lark-oapi WebSocket + 文本收发）。

- 事件：``im.message.receive_v1``；
- 入站：文本 → BaseChannel.deliver_text；
- 出站：``im.v1.message.create``（chat_id）；
- 群聊策略沿用基类：默认 ignore，可在配置里改 all/mention（mention 暂未解析）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from typing import Any

from cangqing_product.runtime.channels.base import BaseChannel, ChannelPolicy, OutboxMessage

logger = logging.getLogger("cangqing_product.runtime.channels.feishu")

_DOMAIN = {
    "feishu": "https://open.feishu.cn",
    "lark": "https://open.larksuite.com",
}


class FeishuChannel(BaseChannel):
    name = "feishu"

    def __init__(self, inbox: Any, credentials: dict[str, Any] | None = None) -> None:
        creds = credentials or {}
        super().__init__(name="feishu", inbox=inbox, policy=_policy(creds))
        self.credentials = creds
        self.app_id = str(creds.get("app_id") or "")
        self.app_secret = str(creds.get("app_secret") or "")
        self.domain = _domain(str(creds.get("domain") or "feishu"))
        self.employee_id = str(creds.get("employee_id") or "")
        self.account_id = str(creds.get("account_id") or "").strip()
        self.project_id = str(creds.get("project_id") or "").strip()
        self._api: Any = None
        self._ws: Any = None
        self._thread: threading.Thread | None = None
        self._ws_loop: asyncio.AbstractEventLoop | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._running = False

    async def start(self) -> None:
        if not self.app_id or not self.app_secret:
            logger.warning("飞书渠道缺少 app_id/app_secret，跳过启动")
            return
        try:
            import lark_oapi as lark
        except ImportError as e:  # pragma: no cover - 依赖缺失的部署错误
            logger.error("飞书运行时缺少 lark-oapi: %s", e)
            return
        self._loop = asyncio.get_running_loop()
        self._api = (
            lark.Client.builder()
            .app_id(self.app_id)
            .app_secret(self.app_secret)
            .domain(self.domain)
            .log_level(lark.LogLevel.WARNING)
            .build()
        )
        handler = (
            lark.EventDispatcherHandler.builder("", "")
            .register_p2_im_message_receive_v1(self._on_event_sync)
            .build()
        )
        self._ws = lark.ws.Client(
            self.app_id,
            self.app_secret,
            event_handler=handler,
            domain=self.domain,
            log_level=lark.LogLevel.WARNING,
            auto_reconnect=True,
        )
        self._running = True
        self._thread = threading.Thread(target=self._run_ws, name="cangqing-feishu", daemon=True)
        self._thread.start()
        logger.info("飞书 WebSocket 运行时已启动")

    def _run_ws(self) -> None:
        try:
            import lark_oapi.ws.client as lark_ws_client

            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._ws_loop = loop
            lark_ws_client.loop = loop
            self._ws.start()
        except Exception:  # noqa: BLE001 - 线程内断线由 SDK 重连
            logger.exception("飞书 WebSocket 线程退出")

    async def stop(self) -> None:
        self._running = False
        ws, loop = self._ws, self._ws_loop
        if ws is not None and loop is not None and loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(ws._disconnect(), loop)
            except Exception:  # noqa: BLE001
                pass
        if self._thread is not None:
            self._thread.join(timeout=3)
        self._ws = None
        self._api = None

    async def send(self, out: OutboxMessage) -> None:
        if self._api is None:
            raise RuntimeError("飞书运行未启动，无法发送")
        from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody

        body = (
            CreateMessageRequestBody.builder()
            .receive_id(out.chat_id)
            .msg_type("text")
            .content(json.dumps({"text": out.content[:4000]}, ensure_ascii=False))
            .build()
        )
        request = (
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(body)
            .build()
        )
        response = await asyncio.to_thread(self._api.im.v1.message.create, request)
        if not getattr(response, "success", lambda: False)():
            raise RuntimeError(
                f"飞书发送失败: code={getattr(response, 'code', None)} msg={getattr(response, 'msg', None)}"
            )

    def _on_event_sync(self, data: Any) -> None:
        if not self._running or self._loop is None or self._loop.is_closed():
            return
        asyncio.run_coroutine_threadsafe(self._on_event(data), self._loop)

    async def _on_event(self, data: Any) -> None:
        try:
            event = getattr(data, "event", None)
            message = getattr(event, "message", None)
            sender = getattr(event, "sender", None)
            if message is None or sender is None:
                return
            if getattr(sender, "sender_type", "") == "bot":
                return
            msg_type = getattr(message, "message_type", "")
            if msg_type != "text":
                return
            text = _text_content(getattr(message, "content", ""))
            if not text:
                return
            if getattr(message, "chat_type", "") == "group" and self.policy.group_policy == "ignore":
                return
            chat_id = str(getattr(message, "chat_id", "") or "")
            sender_id = str(getattr(getattr(sender, "sender_id", None), "open_id", "") or "")
            if not chat_id or not sender_id:
                return
            employee_id = self.employee_id or _first_active_employee()
            if not employee_id:
                logger.warning("飞书收到消息但没有可上岗员工")
                return
            raw_chat_type = str(getattr(message, "chat_type", "") or "")
            raw = {
                "message_id": getattr(message, "message_id", None),
                "chat_type": "group" if raw_chat_type == "group" else "single",
            }
            if self.account_id:
                raw["account_id"] = self.account_id
            if self.project_id:
                raw["project_id"] = self.project_id
            await self.deliver_text(
                employee_id, chat_id, sender_id, text, raw=raw,
            )
        except Exception:  # noqa: BLE001 - 单条消息不拖垮 WebSocket
            logger.exception("飞书消息处理失败")


def _text_content(raw: Any) -> str:
    try:
        data = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except json.JSONDecodeError:
        return ""
    if not isinstance(data, dict):
        return ""
    return str(data.get("text") or "").strip()


def _policy(creds: dict[str, Any]) -> ChannelPolicy:
    raw = str(creds.get("allow_from") or "").strip()
    allow = [x.strip() for x in raw.split(",") if x.strip()] if raw else None
    return ChannelPolicy(
        allow_from=allow,
        group_policy=str(creds.get("group_policy") or "ignore"),
    )


def _domain(value: str) -> str:
    value = value.strip().rstrip("/")
    if value.startswith("http://") or value.startswith("https://"):
        return value
    return _DOMAIN.get(value, _DOMAIN["feishu"])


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
