"""请求级推理等级上下文（OpenAI-compatible reasoning_effort）。"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

_effort: ContextVar[str | None] = ContextVar("cq_reasoning_effort", default=None)

VALID = ("none", "low", "medium", "high", "max", "off")


def normalize(value: Any) -> str | None:
    text = str(value or "").strip().lower()
    if not text or text in ("off", "none", "disabled"):
        return None
    if text == "minimal":
        return "low"
    return text if text in VALID else None


def set_reasoning_effort(value: Any):
    return _effort.set(normalize(value))


def reset_reasoning_effort(token) -> None:
    _effort.reset(token)


def current_reasoning_effort() -> str | None:
    return _effort.get()
