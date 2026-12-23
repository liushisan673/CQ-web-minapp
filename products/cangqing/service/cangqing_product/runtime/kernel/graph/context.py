"""KernelContext —— runner 装配的运行时依赖束（图节点的唯一依赖入口）。

留痕边界（§3.1）：ctx.model / ctx.run_tool 在 runner 层已被
AuditedModel / AuditedTool 装饰，员工图代码（nodes.py）不碰留痕。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Protocol, runtime_checkable

from cangqing_product.runtime.kernel.graph.instance import EmployeeInstance
from cangqing_product.runtime.kernel.llm.base import ChatModel, ToolCall, ToolSpec


async def _no_tools(tool_call: ToolCall) -> Any:  # pragma: no cover - 占位
    raise RuntimeError(f"员工未装配任何工具却收到工具调用: {tool_call.name}")


@runtime_checkable
class SteerDrain(Protocol):
    """steering drain 协议（docs/38 阶段 B）：模型步边界取走待注入消息。"""

    def drain(self) -> list[str]:
        ...

    def rollback(self) -> None:
        """节点异常、未能返回图状态时，放回最近一批已取出的消息。"""
        ...


@dataclass
class KernelContext:
    """图节点的运行时依赖束（runner 层装配）。"""

    instance: EmployeeInstance
    model: ChatModel                                # 已被 AuditedModel 包裹
    tool_specs: list[ToolSpec] = field(default_factory=list)
    run_tool: Callable[[ToolCall], Awaitable[Any]] = _no_tools  # 已被 AuditedTool 包裹
    steer: SteerDrain | None = None                 # 步边界 steering drain（None = 未启用）
    subagent_roster: str = ""                       # 可调用专员名单（注入 system prompt；仅 web 主会话）
    runtime_context: str = ""                       # 每轮运行时上下文（如企微身份提示，仅注入一次）
    tool_specs_provider: Callable[[], list[ToolSpec]] | None = None  # 每模型步取当前 Active Tools
    tool_provider: Any = None                       # Run 级 Active Tools（结束清理）
    max_turns: int | None = None                    # 本轮模型调用硬上限（runner 解析后传入）
    turn_baseline: int = 0                          # 本轮开始前历史中已有 assistant 条数（按轮次计数用）
