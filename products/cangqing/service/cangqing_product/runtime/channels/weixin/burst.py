"""入站 burst 合并（移植自 weixin 的 burst.ts）。

微信会把「一次发送」拆成多条 WeixinMessage（例如图片 + 文字、多张图片），
且图片常比文字晚到。这里按 peer 收集同一 burst，按 client_id 客户端序号排序，
idle 窗口结束后一次性 flush，避免一轮发送触发多次模型调用。
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import Any, Callable

ITEM_TEXT = 1
_ITEM_MEDIA = {2, 3, 4, 5}
_CLIENT_ID_RE = re.compile(r"^(.*?)@weclaw_(\d+)_(\d+)_xwechat_")


@dataclass
class BurstConfig:
    enabled: bool = True
    # 微信「图片 + 语音 + 文字」一次发送的实际跨度可达数秒～十余秒（语音录制本身耗时），
    # 纯媒体首条需等待后续语音/文字，因此给足 reorder/span 窗口；文字到达后 idle 快速结算。
    idle_ms: int = 1200
    span_ms: int = 12000
    reorder_ms: int = 8000
    max_messages: int = 20
    max_media: int = 20


def _to_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None or str(value).strip() == "":
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _to_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def resolve_burst_config(options: dict[str, Any] | None = None) -> BurstConfig:
    opts = options or {}

    def pick(default: Any, *keys: str) -> Any:
        for key in keys:
            if key in opts and opts[key] is not None:
                return opts[key]
        return default

    return BurstConfig(
        enabled=_to_bool(pick(True, "burst_enabled", "enabled"), True),
        idle_ms=_to_int(pick(1200, "burst_idle_ms", "idle_ms"), 1200),
        span_ms=_to_int(pick(12000, "burst_span_ms", "span_ms"), 12000),
        reorder_ms=_to_int(pick(8000, "burst_reorder_ms", "reorder_ms"), 8000),
        max_messages=_to_int(
            pick(20, "burst_max_messages", "max_messages"), 20,
        ),
        max_media=_to_int(pick(20, "burst_max_media", "max_media"), 20),
    )


def parse_client_id(client_id: Any) -> tuple[str, str, int] | None:
    """解析 ``...@weclaw_<秒>_<序号>_xwechat_<序号>``；不匹配返回 None。"""
    if not client_id:
        return None
    match = _CLIENT_ID_RE.match(str(client_id))
    if not match:
        return None
    try:
        seq = int(match.group(3))
    except ValueError:
        return None
    return match.group(1), match.group(2), seq


def _message_time(message: dict[str, Any]) -> int:
    value = message.get("create_time_ms")
    try:
        return int(value) if value is not None else 0
    except (TypeError, ValueError):
        return 0


def _message_text(message: dict[str, Any]) -> str:
    for item in message.get("item_list") or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == ITEM_TEXT and isinstance(item.get("text_item"), dict):
            raw = item["text_item"].get("text")
            if raw is not None:
                return str(raw)
    return ""


def _has_media(message: dict[str, Any]) -> bool:
    return any(
        isinstance(item, dict) and int(item.get("type") or 0) in _ITEM_MEDIA
        for item in message.get("item_list") or []
    )


def _has_caption(message: dict[str, Any]) -> bool:
    if _message_text(message).strip():
        return True
    for item in message.get("item_list") or []:
        if not isinstance(item, dict) or item.get("type") != 3:
            continue
        voice = item.get("voice_item")
        if isinstance(voice, dict) and str(voice.get("text") or "").strip():
            return True
    return False


def sort_messages_by_client_seq(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def sort_key(pair: tuple[int, dict[str, Any]]):
        index, message = pair
        parsed = parse_client_id(message.get("client_id"))
        seq = parsed[2] if parsed else None
        if seq is None:
            return (1, _message_time(message), index)
        return (0, seq, index)

    indexed = list(enumerate(messages))
    indexed.sort(key=sort_key)
    return [message for _, message in indexed]


@dataclass
class _PendingBurst:
    peer_id: str
    prefix: str | None
    messages: list[dict[str, Any]]
    seqs: set[int] = field(default_factory=set)
    min_seq: int | None = None
    max_seq: int | None = None
    baseline_seq: int | None = None
    timer: asyncio.Task | None = None


class BurstCollector:
    """按 peer 合并同一次发送的多条消息。"""

    def __init__(
        self,
        flush: Callable[[list[dict[str, Any]]], None],
        config: BurstConfig | None = None,
    ) -> None:
        self.flush = flush
        self.config = config or BurstConfig()
        self.pending: dict[str, _PendingBurst] = {}
        self.last_seq: dict[tuple[str, str], int] = {}

    def append(self, full: dict[str, Any]) -> None:
        if not isinstance(full, dict):
            return
        peer_id = str(full.get("from_user_id") or "")
        parts = parse_client_id(full.get("client_id"))
        prefix = parts[0] if parts else None
        seq = parts[2] if parts else None

        if _message_text(full).startswith("/"):
            group = self.pending.get(peer_id)
            if group is not None:
                self._flush_group(group)
            self._emit([full])
            return

        group = self.pending.get(peer_id)
        if group is None:
            self._start(peer_id, full, prefix, seq)
            return
        if not self._same_burst(group, full, prefix):
            self._flush_group(group)
            self._start(peer_id, full, prefix, seq)
            return

        group.messages.append(full)
        self._add_seq(group, seq)
        if len(group.messages) >= max(1, self.config.max_messages):
            self._flush_group(group)
            return
        self._arm(group)

    def stop(self) -> None:
        """停止收集：取消计时器并把已收集未 flush 的消息全部送出。"""
        for group in list(self.pending.values()):
            self._flush_group(group)
        self.pending.clear()

    def _same_burst(
        self, group: _PendingBurst, next_msg: dict[str, Any], prefix: str | None,
    ) -> bool:
        if group.prefix and prefix and group.prefix != prefix:
            return False
        times = [_message_time(m) for m in group.messages] + [_message_time(next_msg)]
        return max(times) - min(times) <= max(0, self.config.span_ms)

    def _start(
        self, peer_id: str, full: dict[str, Any], prefix: str | None, seq: int | None,
    ) -> None:
        key = (peer_id, prefix or "")
        group = _PendingBurst(
            peer_id=peer_id,
            prefix=prefix,
            messages=[full],
            baseline_seq=self.last_seq.get(key) if prefix else None,
        )
        self._add_seq(group, seq)
        self.pending[peer_id] = group
        self._arm(group)

    def _add_seq(self, group: _PendingBurst, seq: int | None) -> None:
        if seq is None:
            return
        group.seqs.add(seq)
        group.min_seq = seq if group.min_seq is None else min(group.min_seq, seq)
        group.max_seq = seq if group.max_seq is None else max(group.max_seq, seq)

    def _needs_extended_wait(self, group: _PendingBurst) -> bool:
        if group.min_seq is not None and group.max_seq is not None:
            if group.baseline_seq is None:
                return True
            if group.min_seq > group.baseline_seq + 1:
                return True
            if group.max_seq - group.min_seq + 1 > len(group.seqs):
                return True
        has_media = any(_has_media(m) for m in group.messages)
        has_caption = any(_has_caption(m) for m in group.messages)
        return has_media and not has_caption

    def _arm(self, group: _PendingBurst) -> None:
        self._cancel_timer(group)
        delay_ms = (
            self.config.reorder_ms if self._needs_extended_wait(group)
            else self.config.idle_ms
        )
        try:
            group.timer = asyncio.create_task(self._timer_flush(group, delay_ms))
        except RuntimeError:  # 无运行事件循环（测试/同步上下文）时退化为立刻不调度
            group.timer = None

    async def _timer_flush(self, group: _PendingBurst, delay_ms: int) -> None:
        try:
            await asyncio.sleep(max(0, delay_ms) / 1000.0)
        except asyncio.CancelledError:
            return
        if group.timer is asyncio.current_task():
            group.timer = None
        self._flush_group(group)

    @staticmethod
    def _cancel_timer(group: _PendingBurst) -> None:
        task = group.timer
        group.timer = None
        if task is not None and not task.done():
            try:
                if task is not asyncio.current_task():
                    task.cancel()
            except RuntimeError:
                pass

    def _flush_group(self, group: _PendingBurst) -> None:
        self._cancel_timer(group)
        if self.pending.get(group.peer_id) is not group:
            return
        self.pending.pop(group.peer_id, None)
        if group.prefix and group.max_seq is not None:
            key = (group.peer_id, group.prefix)
            previous = self.last_seq.get(key)
            self.last_seq[key] = (
                group.max_seq if previous is None else max(previous, group.max_seq)
            )
        self._emit(sort_messages_by_client_seq(group.messages))

    def _emit(self, fulls: list[dict[str, Any]]) -> None:
        try:
            self.flush(fulls)
        except Exception:  # noqa: BLE001 - flush 回调异常不破坏收集器
            pass
