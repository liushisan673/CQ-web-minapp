"""留痕事件实时订阅（SSE）的共享生成器。

kernel 组件（``/audit/stream``）与产品 BFF（``/api/audit/stream``）共用同一
增量游标逻辑：先补最近事件，再按 ``(ts, event_id)`` 持续拉新；断线时可按
``Last-Event-ID`` 从该事件之后继续。
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Awaitable, Callable

from cangqing_product.runtime.audit.query import AuditQuery


def _sse(item: dict[str, Any]) -> str:
    return f"id: {item['event_id']}\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"


async def iter_audit_events(
    query: AuditQuery,
    *,
    filters: dict[str, Any],
    replay: int = 50,
    interval: float = 1.0,
    last_event_id: str = "",
    once: bool = False,
    is_disconnected: Callable[[], Awaitable[bool]] | None = None,
) -> AsyncIterator[str]:
    """产出 SSE 文本块；``once=1`` 只跑一轮，供自测/调试。"""
    replay = max(0, min(int(replay), 500))
    interval = max(0.2, min(float(interval), 5.0))
    cursor_ts = ""
    cursor_id = ""
    seen: set[str] = set()
    seen_order: deque[str] = deque()

    def remember(event_id: str) -> None:
        if event_id in seen:
            return
        seen.add(event_id)
        seen_order.append(event_id)
        # 连接内只保留最近 5000 个 id，避免长连接内存无界增长。
        while len(seen_order) > 5000:
            seen.discard(seen_order.popleft())

    try:
        if last_event_id:
            resume_ts = query.event_ts(last_event_id)
            if resume_ts:
                cursor_ts, cursor_id = resume_ts, last_event_id
                remember(last_event_id)
        if not cursor_ts and replay:
            page = query.search(**filters, order="desc", limit=replay, offset=0)
            for item in reversed(page.items):
                cursor_ts, cursor_id = item["ts"], item["event_id"]
                remember(cursor_id)
                yield _sse(item)
        if not cursor_ts:
            cursor_ts = datetime.now(timezone.utc).isoformat()
        if once:
            for item in query.after(
                ts=cursor_ts, event_id=cursor_id or None, **filters, limit=200
            ):
                if item["event_id"] in seen:
                    continue
                cursor_ts, cursor_id = item["ts"], item["event_id"]
                remember(cursor_id)
                yield _sse(item)
            return

        last_ping = time.monotonic()
        while True:
            if is_disconnected is not None and await is_disconnected():
                return
            items = query.after(
                ts=cursor_ts, event_id=cursor_id or None, **filters, limit=200
            )
            fresh = [item for item in items if item["event_id"] not in seen]
            for item in fresh:
                cursor_ts, cursor_id = item["ts"], item["event_id"]
                remember(cursor_id)
                yield _sse(item)
            if fresh:
                continue  # 还有积压时立刻继续拉，避免慢一拍
            now = time.monotonic()
            if now - last_ping >= 15:
                yield ": ping\n\n"
                last_ping = now
            await asyncio.sleep(interval)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - 流内错误要让前端感知
        yield (
            "event: error\ndata: "
            + json.dumps({"detail": f"审计流中断: {type(exc).__name__}"}, ensure_ascii=False)
            + "\n\n"
        )
