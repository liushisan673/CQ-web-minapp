"""单轮运行硬边界（模型调用轮次上限）。"""

from __future__ import annotations

import os
from typing import Any

MAX_TURNS_ENV = "CQ_MAX_TURNS"
DEFAULT_MAX_TURNS = 30


def _env_max_turns() -> int:
    raw = str(os.environ.get(MAX_TURNS_ENV, "") or "").strip()
    if not raw:
        return DEFAULT_MAX_TURNS
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_MAX_TURNS
    return value if value > 0 else DEFAULT_MAX_TURNS


def resolve_max_turns(graph_turns: Any = None, requested: Any = None) -> int:
    """解析本轮模型调用硬上限：环境变量为绝对上限，其余只能收紧不能放宽。

    优先级（取最小值，至少 1）：
    - 环境变量 ``CQ_MAX_TURNS``（默认 30）：全局硬上限，防止历史配置里的
      宽松值（如 200）导致失控循环；
    - 员工 ``graph_def.max_turns``（如有）；
    - 本次请求 ``model_policy.max_turns``（如有）。
    """
    limits = [_env_max_turns()]
    for value in (graph_turns, requested):
        if value is None or isinstance(value, bool):
            continue
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            continue
        if parsed > 0:
            limits.append(parsed)
    return max(1, min(limits))
