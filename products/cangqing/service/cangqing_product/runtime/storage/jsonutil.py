"""数据库 JSON 字段解码兼容层（SQLite TEXT / PostgreSQL JSONB 双后端）。

SQLite 把 JSON 存成 TEXT，需要 ``json.loads``；PostgreSQL JSONB 由驱动直接
返回 dict/list/标量。此处统一：已解码值原样返回，字符串尝试解析，失败按
普通字符串返回（不把一条坏 JSON 变成会话崩溃）。
"""

from __future__ import annotations

import json
from typing import Any


def json_load(value: Any, default: Any = None) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8")
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return value
    return value
