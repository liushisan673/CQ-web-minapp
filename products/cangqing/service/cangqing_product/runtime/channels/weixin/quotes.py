"""微信引用消息解析与引用缓存还原（移植自 weixin 的 quotes.ts / partial-quote.ts）。"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger("cangqing_product.runtime.channels.weixin.quotes")

ITEM_TEXT = 1
ITEM_IMAGE = 2
ITEM_VOICE = 3
ITEM_FILE = 4
ITEM_VIDEO = 5

_MEDIA_ITEM_TYPES = {ITEM_IMAGE, ITEM_VOICE, ITEM_FILE, ITEM_VIDEO}
_PLACEHOLDERS = {
    ITEM_IMAGE: "[图片]",
    ITEM_VOICE: "[语音]",
    ITEM_FILE: "[文件]",
    ITEM_VIDEO: "[视频]",
}
_MEDIA_PLACEHOLDERS = set(_PLACEHOLDERS.values())


def is_media_item(item: Any) -> bool:
    return isinstance(item, dict) and int(item.get("type") or 0) in _MEDIA_ITEM_TYPES


def body_from_item_list(items: list[dict[str, Any]] | None) -> str:
    if not items:
        return ""
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("type") == ITEM_TEXT and isinstance(item.get("text_item"), dict):
            raw_text = item["text_item"].get("text")
            if raw_text is not None:
                text = str(raw_text)
                ref = item.get("ref_msg")
                if not isinstance(ref, dict):
                    return text
                ref_item = ref.get("message_item")
                if is_media_item(ref_item):
                    return text
                parts: list[str] = []
                title = ref.get("title")
                if title:
                    parts.append(str(title))
                if isinstance(ref_item, dict):
                    ref_body = body_from_item_list([ref_item])
                    if ref_body:
                        parts.append(ref_body)
                if not parts:
                    return text
                return f"[引用: {' | '.join(parts)}]\n{text}"
        if (
            item.get("type") == ITEM_VOICE
            and isinstance(item.get("voice_item"), dict)
        ):
            transcript = item["voice_item"].get("text")
            if transcript:
                return str(transcript)
    return ""


def message_id(message: dict[str, Any]) -> str:
    mid = message.get("message_id")
    if mid:
        return str(mid)
    for item in message.get("item_list") or []:
        if isinstance(item, dict) and item.get("msg_id"):
            return str(item["msg_id"])
    return ""


def message_body(items: list[dict[str, Any]] | None) -> str:
    cleaned = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        copy = dict(item)
        copy.pop("ref_msg", None)
        cleaned.append(copy)
    text = body_from_item_list(cleaned)
    if text:
        return text
    for item in items or []:
        if not isinstance(item, dict):
            continue
        item_type = int(item.get("type") or 0)
        if item_type > 1:
            return _PLACEHOLDERS.get(item_type, "")
    return ""


def pick_quote_target(
    items: list[dict[str, Any]] | None, fallback_id: str = "",
) -> dict[str, Any] | None:
    """选出站引用回复应携带的原始消息项（优先带 msg_id 的文本项）。"""
    if not items:
        return None
    with_id = [item for item in items if isinstance(item, dict) and item.get("msg_id")]
    text_with_id = [
        item for item in with_id
        if item.get("type") == ITEM_TEXT
        and isinstance(item.get("text_item"), dict)
        and item["text_item"].get("text") is not None
    ]
    text_item = next(
        (
            item for item in items
            if isinstance(item, dict)
            and item.get("type") == ITEM_TEXT
            and isinstance(item.get("text_item"), dict)
            and item["text_item"].get("text") is not None
        ),
        None,
    )
    target = (text_with_id or with_id or ([text_item] if text_item else []) or [
        item for item in items if isinstance(item, dict)
    ])
    if not target:
        return None
    picked = dict(target[0])
    if not picked.get("msg_id") and fallback_id:
        picked["msg_id"] = fallback_id
    return picked


def _resolve_partial_quote(full_text: str, partial: dict[str, Any]) -> str | None:
    """按 start/end 位置或 quotemd5 还原部分引用文本；无法确认返回 None。"""
    start_token = str(partial.get("start") or "")
    end_token = str(partial.get("end") or "")
    if not full_text or not start_token or not end_token:
        return None

    def nth_index(value: str, needle: str, occurrence: int, from_index: int = 0) -> int:
        if not needle or occurrence < 0:
            return -1
        position = from_index
        for current in range(occurrence + 1):
            position = value.find(needle, position)
            if position < 0:
                return -1
            if current < occurrence:
                position += len(needle)
        return position

    def candidate(mode: str) -> str | None:
        try:
            start_index = int(partial.get("startindex") or 0)
            end_index = int(partial.get("endindex") or 0)
        except (TypeError, ValueError):
            return None
        start = nth_index(full_text, start_token, start_index)
        if start < 0:
            return None
        if mode == "global":
            end = nth_index(full_text, end_token, end_index)
        else:
            end = nth_index(
                full_text, end_token, end_index, start + len(start_token),
            )
        if end < start:
            return None
        return full_text[start:end + len(end_token)]

    candidates: list[str] = []
    for mode in ("global", "relative"):
        value = candidate(mode)
        if value and value not in candidates:
            candidates.append(value)

    quotemd5 = str(partial.get("quotemd5") or "").lower()
    if not quotemd5:
        return candidates[0] if candidates else None
    for value in candidates:
        digest = hashlib.md5(value.encode("utf-8")).hexdigest()
        if digest == quotemd5:
            return value
    return None


def resolve_quote(
    message: dict[str, Any], account_id: str, store: Any | None,
) -> dict[str, Any] | None:
    """解析入站消息里的 ``ref_msg`` → {messageId, text, partialText?, media?}。"""
    ref: dict[str, Any] | None = None
    for item in message.get("item_list") or []:
        if isinstance(item, dict) and isinstance(item.get("ref_msg"), dict):
            ref = item["ref_msg"]
            break
    if ref is None:
        return None

    ref_item = ref.get("message_item") if isinstance(ref.get("message_item"), dict) else None
    inline_parts = []
    if ref.get("title"):
        inline_parts.append(str(ref["title"]))
    if ref_item is not None:
        inline_body = message_body([ref_item])
        if inline_body:
            inline_parts.append(inline_body)
    if inline_parts:
        return {
            "messageId": str(ref.get("svr_id") or (ref_item or {}).get("msg_id") or ""),
            "text": " | ".join(inline_parts),
        }

    candidates = [
        str(value) for value in (
            ref.get("svr_id"),
            (ref_item or {}).get("msg_id"),
        )
        if isinstance(value, str) and value
    ]
    if not candidates:
        return None

    record: dict[str, Any] | None = None
    hit_id = candidates[0]
    peer = str(message.get("from_user_id") or "")
    for candidate_id in candidates:
        if store is None:
            break
        found = store.find_quote(account_id, peer, candidate_id)
        if found:
            record = found
            hit_id = candidate_id
            break

    if record is None:
        logger.info(
            "微信引用未命中缓存: ids=%s peer=%s", candidates, peer,
        )
        return {
            "messageId": candidates[0],
            "text": "[引用消息内容未缓存]",
            "missing": True,
        }

    media: dict[str, Any] | None = None
    media_path = str(record.get("media_path") or "")
    if media_path and Path(media_path).is_file():
        mime = str(record.get("media_mime") or "application/octet-stream")
        if mime.startswith("image/"):
            media_type = "image"
        elif mime.startswith("video/"):
            media_type = "video"
        elif mime.startswith("audio/"):
            media_type = "audio"
        else:
            media_type = "file"
        media = {
            "type": media_type,
            "filePath": media_path,
            "mimeType": mime,
            "fileName": str(record.get("media_name") or ""),
        }
    expired_media = media is None and bool(
        record.get("media_mime") or record.get("media_name")
    )
    text = str(record.get("body") or "")
    partial_text = None
    partial = ref.get("partial_text")
    if isinstance(partial, dict):
        partial_text = _resolve_partial_quote(text, partial)
    result: dict[str, Any] = {
        "messageId": hit_id,
        "text": (
            f"[引用附件已过期: {record.get('media_name')}]"
            if expired_media and record.get("media_name")
            else "[引用附件已过期]" if expired_media else text
        ),
    }
    if partial_text:
        result["partialText"] = partial_text
    if media:
        result["media"] = media
    return result


def merge_message_texts(texts: list[str]) -> str:
    """合并一次发送的文本：过滤纯媒体占位符；全是占位符时保留一个。"""
    kept = [t for t in texts if t and t not in _MEDIA_PLACEHOLDERS]
    if kept:
        return "\n".join(kept)
    for t in texts:
        if t in _MEDIA_PLACEHOLDERS:
            return t
    return next((t for t in texts if t), "")


def compose_message_text(
    message: dict[str, Any], quote: dict[str, Any] | None,
) -> str:
    body = message_body(message.get("item_list"))
    if quote:
        label = quote.get("partialText") or quote.get("text") or ""
        return f"[引用: {label}]\n{body}"
    return body


def has_real_text(text: str) -> bool:
    return bool(text) and text not in _MEDIA_PLACEHOLDERS
