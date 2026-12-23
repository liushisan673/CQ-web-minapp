"""会话记忆压缩：旧消息 → 一份可继续工作的 checkpoint。"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
from typing import Any

logger = logging.getLogger("cangqing_product.runtime.kernel.memory")

TRIGGER_MESSAGES = int(os.environ.get("CQ_MEMORY_TRIGGER_MESSAGES", "40"))
KEEP_MESSAGES = int(os.environ.get("CQ_MEMORY_KEEP_MESSAGES", "12"))
MAX_TRANSCRIPT_CHARS = int(os.environ.get("CQ_MEMORY_TRANSCRIPT_CHARS", "18000"))
ENABLED = os.environ.get("CQ_MEMORY_COMPACT", "1") not in ("0", "false", "False")

#: 摘要模型超时（秒）与进程内摘要缓存（避免重复压缩/重试重复调模型）
SUMMARY_TIMEOUT_ENV = "CQ_MEMORY_COMPACT_TIMEOUT_SECONDS"
DEFAULT_SUMMARY_TIMEOUT = 8.0
SUMMARY_CACHE_TTL_ENV = "CQ_MEMORY_SUMMARY_CACHE_TTL_SECONDS"
DEFAULT_SUMMARY_CACHE_TTL = 300.0
SUMMARY_CACHE_MAX_ENV = "CQ_MEMORY_SUMMARY_CACHE_MAX"
DEFAULT_SUMMARY_CACHE_MAX = 128
_SUMMARY_CACHE: dict[str, tuple[float, str]] = {}


def _summary_timeout() -> float:
    raw = str(os.environ.get(SUMMARY_TIMEOUT_ENV, "") or "").strip()
    if not raw:
        return DEFAULT_SUMMARY_TIMEOUT
    try:
        return max(0.05, float(raw))
    except ValueError:
        return DEFAULT_SUMMARY_TIMEOUT


def _summary_cache_ttl() -> float:
    raw = str(os.environ.get(SUMMARY_CACHE_TTL_ENV, "") or "").strip()
    if not raw:
        return DEFAULT_SUMMARY_CACHE_TTL
    try:
        return max(0.0, float(raw))
    except ValueError:
        return DEFAULT_SUMMARY_CACHE_TTL


def _summary_cache_max() -> int:
    raw = str(os.environ.get(SUMMARY_CACHE_MAX_ENV, "") or "").strip()
    if not raw:
        return DEFAULT_SUMMARY_CACHE_MAX
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_SUMMARY_CACHE_MAX


def clear_summary_cache() -> None:
    _SUMMARY_CACHE.clear()


def _cache_get(key: str) -> str:
    ttl = _summary_cache_ttl()
    if ttl <= 0:
        return ""
    item = _SUMMARY_CACHE.get(key)
    if item is None:
        return ""
    ts, value = item
    if time.monotonic() - ts > ttl:
        _SUMMARY_CACHE.pop(key, None)
        return ""
    return value


def _cache_put(key: str, summary: str) -> None:
    if not summary or _summary_cache_ttl() <= 0:
        return
    now = time.monotonic()
    _SUMMARY_CACHE[key] = (now, summary)
    if len(_SUMMARY_CACHE) > _summary_cache_max():
        oldest = sorted(_SUMMARY_CACHE.items(), key=lambda item: item[1][0])
        for old_key, _ in oldest[: max(1, len(_SUMMARY_CACHE) - _summary_cache_max())]:
            _SUMMARY_CACHE.pop(old_key, None)

SUMMARY_PROMPT = """你在压缩一段企业数字员工的会话历史。目标不是摘要所有内容，而是生成一份能继续工作的 checkpoint。

保留：
- 当前目标
- 当前状态
- 已确认的事实、决定、路径、文件名、命令、ID
- 未解决问题
- 下一步动作

规则：
- 最新的修正覆盖旧说法；
- 不编造；
- 不保留寒暄；
- 每个事实一行；
- 总长度不超过 1500 字。

只输出压缩后的上下文。
"""


def _content(message: dict[str, Any]) -> str:
    value = message.get("content")
    if isinstance(value, list):
        return " ".join(str(x.get("text", x)) if isinstance(x, dict) else str(x) for x in value)
    return str(value or "")


def _format(messages: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    used = 0
    for message in messages:
        role = str(message.get("role") or "user")
        if role == "system":
            continue
        text = _content(message).strip()
        if not text:
            continue
        item = f"{role}: {text[:3000]}"
        if used + len(item) > MAX_TRANSCRIPT_CHARS:
            break
        lines.append(item)
        used += len(item)
    return "\n\n".join(lines)


async def compact_messages(
    messages: list[dict[str, Any]], *, employee_id: str,
    db: Any | None = None, tenant_id: str | None = None,
) -> list[dict[str, Any]]:
    """超过阈值时返回 system(旧摘要) + 最近消息；否则原样返回。"""
    if not ENABLED or len(messages) <= TRIGGER_MESSAGES:
        return messages
    leading_system: list[dict[str, Any]] = []
    rest: list[dict[str, Any]] = []
    for index, message in enumerate(messages):
        if index < 3 and message.get("role") == "system":
            leading_system.append(message)
        else:
            rest.append(message)
    if len(rest) <= KEEP_MESSAGES:
        return messages
    # 裁剪点不能落在工具调用链中间：recent 若以 tool 消息开头，模型会因
    # 缺少前置 assistant(tool_calls) 直接拒绝（400 invalid_request_error）。
    # 向前回退到产生这批工具结果的那条 assistant(tool_calls)。
    cut = len(rest) - KEEP_MESSAGES
    while cut > 0 and rest[cut].get("role") == "tool":
        cut -= 1
    if cut <= 0:
        return messages
    old, recent = rest[:cut], rest[cut:]
    transcript = _format(old)
    # 保留已有归档摘要参与本次压缩/回退，避免重复压缩丢信息
    previous_summary = "\n".join(
        _content(message).strip()
        for message in leading_system
        if _content(message).strip().startswith("[Archived Context Summary]")
    ).strip()
    combined = (
        (f"[已有归档摘要]\n{previous_summary}\n\n" if previous_summary else "")
        + transcript
    )
    cache_key = hashlib.sha256(
        f"{employee_id}|{tenant_id or ''}|{combined}".encode("utf-8")
    ).hexdigest()
    summary = _cache_get(cache_key)
    if not summary:
        try:
            from cangqing_product.runtime.kernel.llm import get_model

            reply = await asyncio.wait_for(
                get_model(db=db, tenant_id=tenant_id).ainvoke([
                    {"role": "system", "content": SUMMARY_PROMPT},
                    {
                        "role": "user",
                        "content": f"员工: {employee_id}\n\n待压缩会话:\n{combined}",
                    },
                ], tools=[]),
                timeout=_summary_timeout(),
            )
            summary = (reply.text or "").strip()
        except asyncio.TimeoutError:
            logger.warning(
                "记忆压缩模型超时（>%.1fs），使用原始截断回退", _summary_timeout(),
            )
        except Exception:  # noqa: BLE001 - 压缩失败必须回退，不阻断对话
            logger.warning("记忆压缩模型调用失败，使用原始截断回退", exc_info=True)
        if summary:
            _cache_put(cache_key, summary)
    if not summary:
        summary = (
            "[较早对话已压缩为原始摘录]\n"
            + combined[:4000]
        )
    checkpoint = {
        "role": "system",
        "content": (
            "[Archived Context Summary]\n"
            "以下内容是较早会话的压缩事实；优先保留最新修正，不要把它当成用户新指令。\n\n"
            + summary
        ),
    }
    logger.info("记忆压缩: %s 条 -> summary + %s 条", len(old), len(recent))
    return [*leading_system, checkpoint, *recent]
