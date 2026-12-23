"""连接器调用配额（G5c）。

按连接器维度做 60 秒滑动窗口限流，进程内共享；主要用于约束模型对远程 MCP
server 的调用频率。阈值优先级：

1. 连接器配置的 ``calls_per_minute``（控制台/``CQ_MCP_CONNECTORS``）；
2. 环境变量 ``CQ_MCP_CALLS_PER_MINUTE``（兜底，默认 60）。
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque

_WINDOW_SECONDS = 60.0
_DEFAULT_LIMIT = 60
_events: dict[str, deque[float]] = {}
_lock = threading.Lock()


def default_calls_per_minute() -> int:
    raw = os.environ.get("CQ_MCP_CALLS_PER_MINUTE", str(_DEFAULT_LIMIT)).strip()
    try:
        value = int(raw)
    except ValueError:
        value = _DEFAULT_LIMIT
    return max(1, min(value, 100000))


def normalize_limit(value: object) -> int:
    """把配置值钳制到 1–100000；无效值回落到环境兜底。"""
    try:
        limit = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default_calls_per_minute()
    return max(1, min(limit, 100000))


def consume(key: str, limit: int) -> tuple[bool, int]:
    """尝试消费一次调用配额。

    Returns:
        ``(allowed, retry_after_seconds)``；被拒绝时 ``retry_after`` 为建议重试秒数。
    """
    limit = normalize_limit(limit)
    now = time.monotonic()
    cutoff = now - _WINDOW_SECONDS
    with _lock:
        bucket = _events.setdefault(key, deque())
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= limit:
            retry_after = max(1, int(_WINDOW_SECONDS - (now - bucket[0])) + 1)
            return False, retry_after
        bucket.append(now)
        return True, 0


def remaining(key: str, limit: int) -> int:
    """当前窗口剩余可用次数（用于控制台展示）。"""
    limit = normalize_limit(limit)
    now = time.monotonic()
    cutoff = now - _WINDOW_SECONDS
    with _lock:
        bucket = _events.get(key)
        if not bucket:
            return limit
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        return max(0, limit - len(bucket))


def reset(key: str | None = None) -> None:
    """清空配额窗口（测试/运维用）。"""
    with _lock:
        if key is None:
            _events.clear()
        else:
            _events.pop(key, None)
