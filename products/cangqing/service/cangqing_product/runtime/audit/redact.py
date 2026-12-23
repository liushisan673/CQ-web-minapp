"""留痕 payload 脱敏（§2.3 redactions 字段语义，任务 4 实现）。

策略（v1）：
- **原文不落留痕**：对话原文由 checkpointer 承载，留痕只存预览
  （截断，kernel/runner/audit.py 已实现）；
- **工具 payload 按工具 schema 脱敏**：工具调用事件的 args 中，
  命中敏感字段名（内置名单 + schema 标记）的值以固定掩码 ``***``
  替换后进 payload，被脱敏的路径记入 ``redactions``；
- schema 标记约定：ToolSpec.parameters.properties.<field> 上的
  ``"secret": true`` 或 ``"x-cangqing-secret": true``（连接器/工具
  声明侧自主标记，M2 MCP 工具 schema 原样沿用）。
"""

from __future__ import annotations

from typing import Any

from cangqing_product.runtime.kernel.llm.base import ToolSpec

#: 敏感字段名内置名单（大小写不敏感；前后缀规则见 is_secret_field）
_SECRET_NAMES = {
    "password", "passwd", "pass",
    "token", "access_token", "refresh_token", "api_token",
    "secret", "client_secret", "secret_key",
    "api_key", "apikey", "app_key", "appkey",
    "credential", "credentials", "credential_key",
    "private_key", "access_key",
    "cookie", "session_key", "auth", "authorization",
}

#: 敏感字段名后缀（xxx_token / xxx_key / xxx_secret / xxx_password）
_SECRET_SUFFIXES = ("_token", "_key", "_secret", "_password", "_credential")

#: 固定长度掩码（不泄露明文长度）
MASK = "***"

#: schema 上的敏感标记键（任一为真即脱敏）
_SCHEMA_SECRET_KEYS = ("secret", "x-cangqing-secret")


def is_secret_field(name: str, spec: ToolSpec | None = None) -> bool:
    """字段是否敏感：内置名单/后缀命中，或工具 schema 显式标记。"""
    key = name.strip().lower()
    if key in _SECRET_NAMES or key.endswith(_SECRET_SUFFIXES):
        return True
    if spec is not None:
        props = (spec.parameters or {}).get("properties", {})
        field_schema = props.get(name)
        if isinstance(field_schema, dict):
            for mark in _SCHEMA_SECRET_KEYS:
                if field_schema.get(mark) is True:
                    return True
    return False


def redact_args(
    args: dict[str, Any], spec: ToolSpec | None = None
) -> tuple[dict[str, Any], list[str]]:
    """工具调用参数脱敏：返回 (脱敏后 args, 被脱敏字段路径列表)。

    路径形态 ``args.<field>``（顶层平铺，与 payload 键对应；
    嵌套结构 M2 连接器行级过滤时再细化）。
    """
    masked: dict[str, Any] = {}
    redactions: list[str] = []
    for k, v in args.items():
        if is_secret_field(k, spec):
            masked[k] = MASK
            redactions.append(f"args.{k}")
        else:
            masked[k] = v
    return masked, redactions
