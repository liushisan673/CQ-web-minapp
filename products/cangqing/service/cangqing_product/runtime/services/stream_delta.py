"""模型流式 delta 合并器（docs/88 §9，P0-E）。

- 首个 delta 立即发送（不增加首字感知延迟）；
- 后续 delta 按时间窗 / 字数窗聚合后发送；
- 工具调用前、模型回合切换、回复结束、异常/取消、model_message 前强制 flush；
- 合并只减少苍擎侧发出的 model_delta 事件数，SSE 协议/字段不变。
"""

from __future__ import annotations

import asyncio
import inspect
import os
import time
from typing import Any, Awaitable, Callable

ENV_ENABLED = "CQ_STREAM_DELTA_MERGE_ENABLED"
ENV_INTERVAL_MS = "CQ_STREAM_DELTA_FLUSH_INTERVAL_MS"
ENV_CHAR_WINDOW = "CQ_STREAM_DELTA_FLUSH_CHARS"
DEFAULT_INTERVAL_MS = 40.0
DEFAULT_CHAR_WINDOW = 160


def _env_flag(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() not in ("0", "false", "off", "no")


def _env_float(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = str(os.environ.get(name, "") or "").strip()
    if not raw:
        return default
    try:
        return max(minimum, float(raw))
    except ValueError:
        return default


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    raw = str(os.environ.get(name, "") or "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(float(raw)))
    except ValueError:
        return default


def merge_enabled() -> bool:
    return _env_flag(ENV_ENABLED, True)


class DeltaMerger:
    """按时间/字数窗口合并连续文本 delta，首个 delta 直发。"""

    def __init__(
        self,
        emit: Callable[[str, int], Awaitable[None]],
        *,
        enabled: bool | None = None,
        interval_ms: float | None = None,
        char_window: int | None = None,
        on_emit: Callable[[], Any] | None = None,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self._emit = emit
        self._on_emit = on_emit
        self._now = now_fn or time.monotonic
        self._enabled = merge_enabled() if enabled is None else bool(enabled)
        self._interval_ms = (
            _env_float(ENV_INTERVAL_MS, DEFAULT_INTERVAL_MS, minimum=0.0)
            if interval_ms is None else max(0.0, float(interval_ms))
        )
        self._char_window = (
            _env_int(ENV_CHAR_WINDOW, DEFAULT_CHAR_WINDOW, minimum=1)
            if char_window is None else max(1, int(char_window))
        )
        self._pending = ""
        self._pending_turn: int | None = None
        self._last_emit_clock: float | None = None
        self._emitted_turns: set[int] = set()
        self._lock = asyncio.Lock()
        self.emitted_events = 0
        self.merged_chunks = 0

    @property
    def pending(self) -> str:
        return self._pending

    async def add(self, text: str, turn: int) -> None:
        if not text:
            return
        async with self._lock:
            if not self._enabled:
                self.merged_chunks += 1
                await self._emit_now(text, int(turn))
                return
            if self._pending_turn is not None and self._pending_turn != int(turn):
                await self._flush_locked()
            if int(turn) not in self._emitted_turns and not self._pending:
                # 回合首个 delta 立即发送
                self._emitted_turns.add(int(turn))
                self.merged_chunks += 1
                await self._emit_now(text, int(turn))
                return
            self._pending += text
            self._pending_turn = int(turn)
            now = self._now()
            interval_elapsed = (
                self._last_emit_clock is not None
                and (now - self._last_emit_clock) * 1000.0 >= self._interval_ms
            )
            if len(self._pending) >= self._char_window or interval_elapsed:
                await self._flush_locked()

    async def flush(self) -> None:
        async with self._lock:
            await self._flush_locked()

    async def _flush_locked(self) -> None:
        if not self._pending:
            return
        text = self._pending
        turn = self._pending_turn if self._pending_turn is not None else 1
        self._pending = ""
        self._pending_turn = None
        await self._emit_now(text, turn)

    async def _emit_now(self, text: str, turn: int) -> None:
        await self._emit(text, turn)
        self.emitted_events += 1
        self._last_emit_clock = self._now()
        if self._on_emit is not None:
            observed = self._on_emit()
            if inspect.isawaitable(observed):
                await observed
