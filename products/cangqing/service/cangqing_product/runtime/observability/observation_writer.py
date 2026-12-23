"""非关键观测数据异步/批量写入（docs/88 §9 P0-E）。

仅用于非关键观测（如 run_trace.meta 性能汇总）：按短窗口合并为一个后台任务
批量执行；关键审计事件（tool_call / permission_denied / human_confirm /
终态消息等）不经过本模块，仍保持同步可靠落库。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Callable

logger = logging.getLogger("cangqing_product.runtime.observability.writer")

ENV_ENABLED = "CQ_OBSERVATION_ASYNC_ENABLED"
ENV_WINDOW_MS = "CQ_OBSERVATION_BATCH_WINDOW_MS"
DEFAULT_WINDOW_MS = 20.0
DEFAULT_MAX_PENDING = 200


def async_observations_enabled() -> bool:
    raw = os.environ.get(ENV_ENABLED, "1")
    if raw is None or not str(raw).strip():
        return True
    return str(raw).strip().lower() not in ("0", "false", "off", "no")


def batch_window_seconds() -> float:
    raw = str(os.environ.get(ENV_WINDOW_MS, "") or "").strip()
    if not raw:
        return DEFAULT_WINDOW_MS / 1000.0
    try:
        return max(0.0, float(raw)) / 1000.0
    except ValueError:
        return DEFAULT_WINDOW_MS / 1000.0


class ObservationWriter:
    """当前事件循环内的短窗口批处理写入器。"""

    def __init__(self) -> None:
        self._items: list[Callable[[], Any]] = []
        self._task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._last_flush = time.monotonic()
        self.flushed_batches = 0
        self.flushed_items = 0
        self.failed_items = 0

    def submit(self, fn: Callable[[], Any]) -> None:
        if not async_observations_enabled():
            self._run_one(fn)
            return
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            # 事件循环切换（测试/重启）：旧引用不再可用，直接丢弃旧任务引用
            self._loop = loop
            self._task = None
            self._items = []
        self._items.append(fn)
        if self._task is None or self._task.done():
            self._task = loop.create_task(self._worker())

    async def _worker(self) -> None:
        try:
            delay = batch_window_seconds()
            if delay > 0:
                await asyncio.sleep(delay)
            await self.flush()
        except asyncio.CancelledError:
            # 窗口内尚有任务：关闭/取消前尽力 flush
            self.flush_sync()
            raise
        except Exception:  # noqa: BLE001 - 观测失败不阻断业务
            logger.debug("观测批量写入失败", exc_info=True)

    async def flush(self) -> None:
        items, self._items = self._items, []
        for fn in items:
            self._run_one(fn)
        if items:
            self._last_flush = time.monotonic()

    def flush_sync(self) -> None:
        self.flush_now()

    def flush_now(self) -> None:
        items, self._items = self._items, []
        for fn in items:
            self._run_one(fn)

    def _run_one(self, fn: Callable[[], Any]) -> None:
        try:
            fn()
            self.flushed_items += 1
        except Exception:  # noqa: BLE001 - 非关键观测写入失败只告警
            self.failed_items += 1
            logger.warning("非关键观测写入失败（已忽略，不影响业务）", exc_info=True)

    async def drain(self) -> None:
        task = self._task
        self._task = None
        if task is not None and not task.done() and self._loop is asyncio.get_running_loop():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        await self.flush()


_WRITERS: dict[int, tuple[Any, ObservationWriter]] = {}


def _writer_for_current_loop() -> ObservationWriter:
    loop = asyncio.get_running_loop()
    key = id(loop)
    entry = _WRITERS.get(key)
    if entry is not None and entry[0] is loop:
        return entry[1]
    writer = ObservationWriter()
    _WRITERS[key] = (loop, writer)
    for old_key, (old_loop, _old) in list(_WRITERS.items()):
        if old_key != key and getattr(old_loop, "is_closed", lambda: False)():
            _WRITERS.pop(old_key, None)
    return writer


def submit_observation(fn: Callable[[], Any]) -> None:
    """提交一条非关键观测写入（可异步批处理；关闭时回退同步）。"""
    if not async_observations_enabled():
        try:
            fn()
        except Exception:  # noqa: BLE001
            logger.warning("非关键观测写入失败（已忽略）", exc_info=True)
        return
    _writer_for_current_loop().submit(fn)


async def drain_observations() -> None:
    """服务关闭/测试收尾：flush 本事件循环内所有待写观测。"""
    loop = asyncio.get_running_loop()
    entry = _WRITERS.get(id(loop))
    if entry is None or entry[0] is not loop:
        return
    await entry[1].drain()


def reset_observations() -> None:
    _WRITERS.clear()
