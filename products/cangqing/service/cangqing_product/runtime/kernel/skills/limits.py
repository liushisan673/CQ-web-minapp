"""技能执行资源限制配置（docs/43 §4.4、docs/66 B3）。

- 所有阈值只从环境变量读取，不写死在代码里；
- 本地可信执行与 Docker 沙箱各自生成限制快照，写入运行记录与审计；
- 网络策略：Docker 固定 ``none``；本地默认 ``allow``，可配置 ``deny``
  （POSIX 用 ``unshare -n``；平台不支持时拒绝执行，而不是静默放开）。
"""

from __future__ import annotations

import os
from typing import Any

DEFAULT_MEMORY_MB = 1024
DEFAULT_CPU_SECONDS = 300
DEFAULT_PROCESSES = 64
DEFAULT_LOCAL_NETWORK = "allow"

_MEMORY_RANGE = (64, 8192)
_CPU_RANGE = (10, 3600)
_PROCESS_RANGE = (1, 512)


def _int_env(name: str, default: int, low: int, high: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(low, min(high, value))


def memory_mb() -> int:
    return _int_env("CQ_SKILL_MAX_MEMORY_MB", DEFAULT_MEMORY_MB, *_MEMORY_RANGE)


def cpu_seconds() -> int:
    return _int_env("CQ_SKILL_MAX_CPU_SECONDS", DEFAULT_CPU_SECONDS, *_CPU_RANGE)


def processes() -> int:
    return _int_env("CQ_SKILL_MAX_PROCESSES", DEFAULT_PROCESSES, *_PROCESS_RANGE)


def local_network() -> str:
    """本地执行网络策略：allow（默认）或 deny。"""
    raw = os.environ.get("CQ_SKILL_LOCAL_NETWORK", "").strip().lower()
    return "deny" if raw == "deny" else DEFAULT_LOCAL_NETWORK


def snapshot(executor: str) -> dict[str, Any]:
    """返回一次执行的限制快照，用于运行记录与审计。"""
    network = "none" if executor == "docker" else local_network()
    return {
        "memory_mb": memory_mb(),
        "cpu_seconds": cpu_seconds(),
        "processes": processes(),
        "network": network,
    }
