"""会话级 steering 队列与运行登记（docs/38 阶段 B/C）。

职责（渠道无关，kernel 层原语）：

- **SteerHub**：每会话一个 FIFO inbox + 运行中 Task 登记。
  渠道层（services/app.py）在 ``/channels/web/steer`` 入队、在
  ``/channels/web/stop`` 取消；图节点经 :class:`SteerView` 在
  模型步边界 drain（不打断在跑的工具，Cursor/Claude 同款语义）。
- **SteerView**：单会话 drain 视图。runner 装配进 KernelContext，
  图节点只看到 ``ctx.steer.drain() -> list[str]``，不接触渠道层。

语义约定（docs/38 §2 共性机制）：

- 每会话串行执行：同一会话同时只有一个运行中回合（``register`` 覆盖式）；
- drain 原子取出一批消息；若模型步异常、未能返回图状态，节点通过
  rollback 将该批消息按原顺序放回队首；正在重放待定工具的模型步不 drain；
- 取消只作用于登记的 Task，工具副作用不可回滚（调用方负责语义）。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass
class SteerItem:
    """一条插队/引导消息。"""

    text: str
    client_msg_id: str | None = None
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class SteerView:
    """单会话 drain 视图（注入 KernelContext；图节点唯一可见形态）。"""

    def __init__(self, hub: SteerHub, session_id: str) -> None:
        self._hub = hub
        self._session_id = session_id
        self._last_batch: list[SteerItem] = []

    def drain(self) -> list[str]:
        """取走当前会话全部待注入消息，并保留本批以便异常时放回。"""
        self._last_batch = self._hub.drain(self._session_id)
        return [item.text for item in self._last_batch]

    def rollback(self) -> None:
        """模型步未返回状态时恢复最近一批，避免静默丢失插队消息。"""
        if self._last_batch:
            self._hub.restore(self._session_id, self._last_batch)
            self._last_batch = []


class SteerHub:
    """每会话 inbox + 运行登记（进程内；服务重启丢失可接受，docs/38 §6）。"""

    def __init__(self) -> None:
        self._inbox: dict[str, list[SteerItem]] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    # ------------------------------------------------------------- steering
    def enqueue(self, session_id: str, text: str,
                client_msg_id: str | None = None) -> int:
        """入队一条消息，返回当前队列长度（0 表示立即会被消费）。"""
        self._inbox.setdefault(session_id, []).append(
            SteerItem(text=text, client_msg_id=client_msg_id)
        )
        return len(self._inbox[session_id])

    def drain(self, session_id: str) -> list[SteerItem]:
        """原子取走会话全部待注入消息（无消息返回空列表）。"""
        items = self._inbox.get(session_id)
        if not items:
            return []
        self._inbox[session_id] = []
        return items

    def restore(self, session_id: str, items: list[SteerItem]) -> None:
        """把失败批次放回队首；执行期间新到的消息保持在后。"""
        if not items:
            return
        current = self._inbox.get(session_id) or []
        self._inbox[session_id] = list(items) + list(current)

    def queued(self, session_id: str) -> int:
        return len(self._inbox.get(session_id) or [])

    def view(self, session_id: str) -> SteerView:
        """单会话 drain 视图（runner 装配进 KernelContext.steer）。"""
        return SteerView(self, session_id)

    # --------------------------------------------------------- 运行登记
    def is_running(self, session_id: str) -> bool:
        task = self._tasks.get(session_id)
        return task is not None and not task.done()

    def register(self, session_id: str, task: asyncio.Task) -> None:
        """登记运行中回合（同一会话并发跑第二回合必须被上层禁止）。"""
        self._tasks[session_id] = task

    def unregister(self, session_id: str, task: Any = None) -> None:
        """撤销登记（仅当仍是登记的同一个 Task 时清除，防误清新回合）。"""
        if task is None or self._tasks.get(session_id) is task:
            self._tasks.pop(session_id, None)

    def cancel(self, session_id: str) -> bool:
        """取消运行中回合；返回是否真的取消了。"""
        task = self._tasks.get(session_id)
        if task is None or task.done():
            return False
        task.cancel()
        return True

    def snapshot(self, session_id: str) -> dict[str, Any]:
        """会话运行态快照（前端查询用）。"""
        return {
            "running": self.is_running(session_id),
            "queued": self.queued(session_id),
        }
