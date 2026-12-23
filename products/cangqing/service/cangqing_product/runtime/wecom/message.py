"""企微自建应用消息发送（文本 / Markdown / 媒体 / 模板卡片）。

- 单聊：``POST /cgi-bin/message/send``（需要 ``agentid``）；
- 群聊：``POST /cgi-bin/appchat/send``（``chatid``）；
- 文本按 UTF-8 2048 字节分片，避免超长被平台拒绝；
- 发送后检查 ``invaliduser/invalidparty/invalidtag``，部分失败视为失败。
"""

from __future__ import annotations

from typing import Any

from cangqing_product.runtime.wecom.client import WecomClient
from cangqing_product.runtime.wecom.errors import WecomError

TEXT_MAX_BYTES = 2048
_MEDIA_TYPES = ("image", "voice", "video", "file")


def split_text_by_bytes(text: str, limit: int = TEXT_MAX_BYTES) -> list[str]:
    value = str(text or "")
    if not value:
        return []
    if len(value.encode("utf-8")) <= limit:
        return [value]
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for char in value:
        width = len(char.encode("utf-8"))
        if size + width > limit and current:
            chunks.append("".join(current))
            current = []
            size = 0
        current.append(char)
        size += width
    if current:
        chunks.append("".join(current))
    return chunks


def _assert_recipients(payload: dict[str, Any]) -> None:
    invalid_user = payload.get("invaliduser")
    invalid_party = payload.get("invalidparty")
    invalid_tag = payload.get("invalidtag")
    if invalid_user or invalid_party or invalid_tag:
        raise WecomError(
            "WECOM_API_ERROR",
            "企微发送部分失败："
            f"invaliduser={invalid_user or ''} "
            f"invalidparty={invalid_party or ''} invalidtag={invalid_tag or ''}".strip(),
        )


def _target_body(
    *, to_user: str | None, chat_id: str | None, agent_id: int, message: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    user = str(to_user or "").strip()
    chat = str(chat_id or "").strip()
    if bool(user) == bool(chat):
        raise WecomError("INVALID_REQUEST", "必须且只能提供 to_user 或 chat_id 之一")
    if chat:
        return "/cgi-bin/appchat/send", {"chatid": chat, **message}
    if not int(agent_id or 0):
        raise WecomError("INVALID_REQUEST", "单聊发送需要配置 agent_id")
    return "/cgi-bin/message/send", {
        "touser": user,
        "agentid": int(agent_id),
        **message,
    }


async def send_text(
    client: WecomClient,
    text: str,
    *,
    to_user: str | None = None,
    chat_id: str | None = None,
    agent_id: int | None = None,
    markdown: bool = False,
) -> dict[str, Any]:
    value = str(text or "").strip()
    if not value:
        raise WecomError("INVALID_REQUEST", "消息内容为空")
    effective_agent = int(agent_id if agent_id is not None else client.agent_id)
    chunks = split_text_by_bytes(value)
    for chunk in chunks:
        message = (
            {"msgtype": "markdown", "markdown": {"content": chunk}}
            if markdown
            else {"msgtype": "text", "text": {"content": chunk}}
        )
        path, body = _target_body(
            to_user=to_user, chat_id=chat_id, agent_id=effective_agent, message=message
        )
        payload = await client.post_json(path, body)
        _assert_recipients(payload)
    return {"chunks": len(chunks)}


async def send_media(
    client: WecomClient,
    media_id: str,
    media_type: str,
    *,
    to_user: str | None = None,
    chat_id: str | None = None,
    agent_id: int | None = None,
) -> dict[str, Any]:
    kind = str(media_type or "").strip().lower()
    if kind not in _MEDIA_TYPES:
        raise WecomError("INVALID_REQUEST", "media_type 必须是 image/voice/video/file")
    if not str(media_id or "").strip():
        raise WecomError("INVALID_REQUEST", "media_id 不能为空")
    message = {"msgtype": kind, kind: {"media_id": str(media_id)}}
    path, body = _target_body(
        to_user=to_user, chat_id=chat_id,
        agent_id=int(agent_id if agent_id is not None else client.agent_id),
        message=message,
    )
    payload = await client.post_json(path, body)
    _assert_recipients(payload)
    return {"chunks": 0}


async def send_template_card(
    client: WecomClient,
    template_card: dict[str, Any],
    *,
    to_user: str | None = None,
    chat_id: str | None = None,
    agent_id: int | None = None,
) -> dict[str, Any]:
    if not isinstance(template_card, dict) or not template_card.get("card_type"):
        raise WecomError("INVALID_REQUEST", "template_card 必须包含 card_type")
    message = {"msgtype": "template_card", "template_card": template_card}
    path, body = _target_body(
        to_user=to_user, chat_id=chat_id,
        agent_id=int(agent_id if agent_id is not None else client.agent_id),
        message=message,
    )
    payload = await client.post_json(path, body)
    _assert_recipients(payload)
    return {"chunks": 0}
