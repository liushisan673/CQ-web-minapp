"""工具注入策略与预算（docs/88 §5.5，P0-C2）。

约束：
- ``CQ_TOOL_INJECT_MAX``：当前 Run 最多注入的外部工具数量（不含内部 always / 元工具）；
- ``CQ_TOOL_SCHEMA_TOKEN_BUDGET``：当前 Run 外部工具 Schema 估算 Token 预算；
- ``CQ_TOOL_SCHEMA_CHAR_HARD_CAP``：当前 Run 外部工具 Schema 累计字符硬上限
  （单个 Schema 与累计均不得突破；不得为保留榜首工具突破硬上限）；
- 全部可用环境变量覆盖，不散落魔法数字。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

DEFAULT_INJECT_MAX = 6
DEFAULT_TOKEN_BUDGET = 1500
DEFAULT_CHAR_HARD_CAP = 8000


def _env_nonneg_int(name: str, default: int) -> int:
    raw = str(os.environ.get(name, "") or "").strip()
    if not raw:
        return default
    try:
        return max(0, int(raw))
    except ValueError:
        return default


@dataclass
class InjectionLimits:
    inject_max: int = DEFAULT_INJECT_MAX
    token_budget: int = DEFAULT_TOKEN_BUDGET
    char_hard_cap: int = DEFAULT_CHAR_HARD_CAP


def injection_limits() -> InjectionLimits:
    return InjectionLimits(
        inject_max=_env_nonneg_int("CQ_TOOL_INJECT_MAX", DEFAULT_INJECT_MAX),
        token_budget=_env_nonneg_int("CQ_TOOL_SCHEMA_TOKEN_BUDGET", DEFAULT_TOKEN_BUDGET),
        char_hard_cap=_env_nonneg_int("CQ_TOOL_SCHEMA_CHAR_HARD_CAP", DEFAULT_CHAR_HARD_CAP),
    )


def schema_size(spec: Any) -> tuple[int, int]:
    """按 Run 指标口径估算工具 Schema 字符数与 Token 数。"""
    name = str(getattr(spec, "name", "") or "")
    description = str(getattr(spec, "description", "") or "")
    parameters = getattr(spec, "parameters", None) or {}
    chars = (
        len(name)
        + len(description)
        + len(json.dumps(parameters, ensure_ascii=False, separators=(",", ":")))
    )
    tokens = max(1, (chars + 3) // 4) if chars else 0
    return chars, tokens


class ToolInjectionPolicy:
    """注入数量 / Token 预算 / 累计字符硬上限检查。"""

    def __init__(self, limits: InjectionLimits | None = None) -> None:
        self._limits = limits

    @property
    def limits(self) -> InjectionLimits:
        return self._limits if self._limits is not None else injection_limits()

    def check_add(
        self,
        *,
        count: int,
        chars: int,
        tokens: int,
        new_chars: int,
        new_tokens: int,
    ) -> tuple[bool, str]:
        """返回 ``(allowed, reason)``；reason 用于未注入原因记录。"""
        limits = self.limits
        if count >= limits.inject_max:
            return False, "inject_max"
        if new_chars > limits.char_hard_cap or chars + new_chars > limits.char_hard_cap:
            return False, "budget_char_cap"
        if new_tokens > limits.token_budget or tokens + new_tokens > limits.token_budget:
            return False, "budget_token"
        return True, ""
