"""企微应用回调 → 苍擎员工链路（P1）。

只负责：验签解密 → 解析字段 → 构造 ``ChannelEnvelope`` → 调 ``deliver`` →
可选把 ``final_text`` 主动回复到企微。路由层负责立即应答 ``success``，把
``process`` 放到后台任务，避免企微 5 秒超时重投。
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Mapping

from cangqing_product.runtime.channels.base import ChannelEnvelope
from cangqing_product.runtime.channels.callback import (
    CallbackError,
    CallbackResponse,
    ChannelCallbackHandler,
)
from cangqing_product.runtime.wecom.callback import parse_callback, verify_url
from cangqing_product.runtime.wecom.crypto import WecomCrypto
from cangqing_product.runtime.wecom.errors import WecomError

logger = logging.getLogger("cangqing_product.runtime.wecom.inbound")

Deliver = Callable[[str, ChannelEnvelope], Awaitable[Any]]
Reply = Callable[[dict[str, Any], str], Awaitable[Any]]

_MAX_SEEN = 500


@dataclass
class WecomCallbackService(ChannelCallbackHandler):
    channel = "wecom"

    crypto: WecomCrypto
    employee_id: str
    project_id: str = ""
    account_id: str = ""
    deliver: Deliver | None = None
    reply: Reply | None = None
    _seen: OrderedDict[str, None] = field(default_factory=OrderedDict, compare=False)

    # ------------------------------------------------------------------ 验证
    def verify(self, params: Mapping[str, Any], echostr: str) -> str:
        return verify_url(echostr, params, self.crypto)

    def parse(self, raw_body: str, params: Mapping[str, Any]) -> dict[str, Any]:
        return parse_callback(raw_body, params, self.crypto)

    # -------------------------------------------------------- 通用回调接入规范
    async def handle_request(
        self,
        method: str,
        params: Mapping[str, Any],
        raw_body: str = "",
        headers: Mapping[str, str] | None = None,
    ) -> CallbackResponse:
        """企微协议适配：GET=URL 验证；POST=验签解密后立即应答并后台处理。"""
        verb = str(method or "").upper()
        try:
            if verb == "GET":
                echo = self.verify(params, str(params.get("echostr") or ""))
                return CallbackResponse(body=echo)
            if verb == "POST":
                if not self.employee_id:
                    raise CallbackError(
                        "wecom app callback missing employee_id", 503
                    )
                parsed = self.parse(raw_body, params)
                return CallbackResponse(body="success", background=self.process(parsed))
        except WecomError as exc:
            raise CallbackError(exc.message, exc.status) from exc
        raise CallbackError("method not allowed", 405)

    # ------------------------------------------------------------------ 处理
    async def process(self, parsed: dict[str, Any]) -> dict[str, Any]:
        msg_id = str(parsed.get("msg_id") or "")
        if msg_id and msg_id in self._seen:
            return {"accepted": True, "duplicate": True, "msg_id": msg_id}
        if msg_id:
            self._seen[msg_id] = None
            while len(self._seen) > _MAX_SEEN:
                self._seen.popitem(last=False)

        try:
            if str(parsed.get("msg_type") or "") != "text":
                return {"accepted": True, "ignored": True, "reason": "非文本消息"}
            text = str(parsed.get("content") or "").strip()
            if not text:
                return {"accepted": True, "ignored": True, "reason": "文本为空"}
            if not self.employee_id:
                raise WecomError("INVALID_REQUEST", "回调未配置执行员工")
            envelope = build_envelope(
                parsed, self.employee_id, self.project_id,
                account_id=self.account_id,
            )
            result = await self.deliver(self.employee_id, envelope) if self.deliver else None
            final_text = getattr(result, "final_text", None)
            if final_text and self.reply is not None:
                try:
                    await self.reply(parsed, str(final_text))
                except Exception:  # noqa: BLE001 - 回复失败不改变已处理的入站
                    logger.exception("企微回调自动回复失败: msg=%s", msg_id)
            return {
                "accepted": True,
                "session_id": getattr(result, "session_id", None),
                "employee_id": self.employee_id,
            }
        except Exception:
            if msg_id:
                self._seen.pop(msg_id, None)  # 允许企微重投
            raise


def build_envelope(
    parsed: Mapping[str, Any], employee_id: str, project_id: str = "",
    account_id: str = "",
) -> ChannelEnvelope:
    """把回调字段转成渠道统一信封。"""
    sender = str(parsed.get("from_user") or "").strip()
    chat_id = str(parsed.get("chat_id") or "").strip() or sender
    if not sender or not chat_id:
        raise WecomError("INVALID_REQUEST", "回调缺少 FromUserName")
    chat_type = "group" if str(parsed.get("chat_id") or "").strip() else "single"
    raw: dict[str, Any] = {
        "mode": "app",
        "chat_type": chat_type,
        "msg_id": str(parsed.get("msg_id") or ""),
        "agent_id": str(parsed.get("agent_id") or ""),
        "to_user": str(parsed.get("to_user") or ""),
    }
    if account_id:
        raw["account_id"] = account_id
    if project_id:
        raw["project_id"] = project_id
    return ChannelEnvelope(
        channel="wecom",
        chat_id=chat_id,
        sender=sender,
        msg_type="text",
        content=str(parsed.get("content") or ""),
        raw=raw,
    )
