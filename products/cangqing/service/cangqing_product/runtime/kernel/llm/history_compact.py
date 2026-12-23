"""模型调用前的历史投影压缩。

只压缩本次发送给模型的消息副本，**不修改**图状态 / checkpointer：
- 历史 assistant(tool_calls) 中的超长参数（如 project.write_file 的完整文件内容）
  截断为「头部摘录 + 省略标记」，保留合法 JSON 与 tool_call_id 配对；
- 较早的 tool 结果消息压缩为头部摘录，最近若干条工具结果保持原样供当前推理使用。

这样长任务（几十轮写脚本/出图/生成文档）不会在每轮重复发送完整脚本内容，
避免 prompt_tokens 随轮次线性膨胀。
"""

from __future__ import annotations

import json
import os
from typing import Any

ENABLED_ENV = "CQ_CONTEXT_TRIM_ENABLED"
TOOL_ARGS_MAX_ENV = "CQ_CONTEXT_TOOL_ARGS_MAX_CHARS"
TOOL_ARGS_HEAD_ENV = "CQ_CONTEXT_TOOL_ARGS_HEAD_CHARS"
TOOL_RESULT_KEEP_RECENT_ENV = "CQ_CONTEXT_TOOL_RESULT_KEEP_RECENT"
TOOL_RESULT_MAX_ENV = "CQ_CONTEXT_TOOL_RESULT_MAX_CHARS"
TOOL_RESULT_HEAD_ENV = "CQ_CONTEXT_TOOL_RESULT_HEAD_CHARS"

DEFAULT_TOOL_ARGS_MAX_CHARS = 800
DEFAULT_TOOL_ARGS_HEAD_CHARS = 200
DEFAULT_TOOL_RESULT_KEEP_RECENT = 8
DEFAULT_TOOL_RESULT_MAX_CHARS = 2000
DEFAULT_TOOL_RESULT_HEAD_CHARS = 1200


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() not in ("0", "false", "off", "no")


def _env_int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        return default
    return max(minimum, value)


def _truncate_text(text: str, field: str, max_chars: int, head_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    head_len = max(0, min(head_chars, max_chars))
    head = text[:head_len]
    omitted = len(text) - len(head)
    return (
        f"{head}…[历史内容已压缩：{field} 原 {len(text)} 字符，已省略 {omitted} 字符；"
        "如需完整内容请读取项目文件或重新调用对应工具]"
    )


def _compact_value(value: Any, field: str, max_chars: int, head_chars: int) -> Any:
    if isinstance(value, str):
        return _truncate_text(value, field, max_chars, head_chars)
    if isinstance(value, list):
        return [
            _compact_value(item, f"{field}[]", max_chars, head_chars)
            for item in value
        ]
    if isinstance(value, dict):
        return {
            str(key): _compact_value(item, str(key), max_chars, head_chars)
            for key, item in value.items()
        }
    return value


def _compact_call_args(
    args: Any, max_chars: int, head_chars: int,
) -> tuple[Any, bool]:
    if isinstance(args, dict):
        compacted = _compact_value(args, "args", max_chars, head_chars)
        return compacted, compacted != args
    if isinstance(args, str):
        try:
            parsed = json.loads(args)
        except Exception:  # noqa: BLE001 - 非 JSON 参数按纯文本截断
            if len(args) > max_chars:
                return _truncate_text(args, "arguments", max_chars, head_chars), True
            return args, False
        compacted = _compact_value(parsed, "args", max_chars, head_chars)
        if compacted == parsed:
            return args, False
        try:
            return (
                json.dumps(compacted, ensure_ascii=False, separators=(",", ":")),
                True,
            )
        except Exception:  # noqa: BLE001 - 序列化失败保持原参数
            return args, False
    return args, False


def _compact_tool_call(tc: Any, max_chars: int, head_chars: int) -> tuple[Any, bool]:
    if not isinstance(tc, dict):
        return tc, False
    new_tc = dict(tc)
    changed = False
    if "args" in tc:
        new_args, args_changed = _compact_call_args(
            tc.get("args"), max_chars, head_chars,
        )
        if args_changed:
            new_tc["args"] = new_args
            changed = True
    fn = tc.get("function")
    if isinstance(fn, dict) and "arguments" in fn:
        new_arg, arg_changed = _compact_call_args(
            fn.get("arguments"), max_chars, head_chars,
        )
        if arg_changed:
            new_fn = dict(fn)
            new_fn["arguments"] = new_arg
            new_tc["function"] = new_fn
            changed = True
    return new_tc, changed


def compact_messages_for_model(
    messages: list[dict[str, Any]],
    *,
    enabled: bool | None = None,
    max_tool_args_chars: int | None = None,
    args_head_chars: int | None = None,
    keep_recent_tool_results: int | None = None,
    tool_result_max_chars: int | None = None,
    tool_result_head_chars: int | None = None,
) -> list[dict[str, Any]]:
    """返回压缩后的消息副本；默认读取 ``CQ_CONTEXT_TRIM_*`` 环境变量配置。"""
    if not isinstance(messages, list):
        return messages
    if enabled is None:
        enabled = _env_bool(ENABLED_ENV, True)
    if not enabled:
        return messages
    args_limit = (
        max_tool_args_chars
        if max_tool_args_chars is not None
        else _env_int(TOOL_ARGS_MAX_ENV, DEFAULT_TOOL_ARGS_MAX_CHARS, minimum=1)
    )
    args_head = (
        args_head_chars
        if args_head_chars is not None
        else _env_int(TOOL_ARGS_HEAD_ENV, DEFAULT_TOOL_ARGS_HEAD_CHARS, minimum=0)
    )
    keep_recent = (
        keep_recent_tool_results
        if keep_recent_tool_results is not None
        else _env_int(TOOL_RESULT_KEEP_RECENT_ENV, DEFAULT_TOOL_RESULT_KEEP_RECENT, minimum=0)
    )
    result_limit = (
        tool_result_max_chars
        if tool_result_max_chars is not None
        else _env_int(TOOL_RESULT_MAX_ENV, DEFAULT_TOOL_RESULT_MAX_CHARS, minimum=1)
    )
    result_head = (
        tool_result_head_chars
        if tool_result_head_chars is not None
        else _env_int(TOOL_RESULT_HEAD_ENV, DEFAULT_TOOL_RESULT_HEAD_CHARS, minimum=0)
    )
    recent_start = max(0, len(messages) - max(0, keep_recent))
    out: list[dict[str, Any]] = []
    for index, message in enumerate(messages):
        if not isinstance(message, dict):
            out.append(message)
            continue
        role = message.get("role")
        if role == "assistant" and message.get("tool_calls"):
            calls: list[Any] = []
            changed = False
            for tc in message.get("tool_calls") or []:
                new_tc, call_changed = _compact_tool_call(
                    tc, args_limit, args_head,
                )
                calls.append(new_tc)
                changed = changed or call_changed
            if changed:
                copy = dict(message)
                copy["tool_calls"] = calls
                out.append(copy)
                continue
        if role == "tool" and index < recent_start:
            content = message.get("content")
            if isinstance(content, str) and len(content) > result_limit:
                copy = dict(message)
                copy["content"] = _truncate_text(
                    content, "tool_result", result_limit, result_head,
                )
                out.append(copy)
                continue
        out.append(message)
    return out
