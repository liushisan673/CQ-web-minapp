"""ChatModel 协议 —— 内核对"一次模型调用"的唯一依赖形态。

消息为 OpenAI 风格普通 dict（与 langchain 消息体系刻意解耦，§1.2 内核可换）：
- ``{"role": "system", "content": str}``
- ``{"role": "user", "content": str}``
- ``{"role": "assistant", "content": str | None, "tool_calls": [ToolCall]}``
- ``{"role": "tool", "tool_call_id": str, "content": str}``

留痕边界（§3.1）：本协议不产生 AuditEvent —— 留痕封装在 runner 层
（AuditedModel 装饰器），员工图代码不碰留痕。
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field


class ToolCall(BaseModel):
    """模型发起的一次工具调用（OpenAI tool_calls 元素的最小同构）。"""

    id: str
    name: str
    args: dict[str, Any] = Field(default_factory=dict)


class ModelReply(BaseModel):
    """一次模型调用的完整回复（文本与工具调用至少其一）。"""

    text: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    model: str = "unknown"  # 供应商标识（留痕 payload 用）
    usage: dict[str, int] = Field(default_factory=dict)  # token 统计（可缺省）
    #: 推理/思维链文本（DeepSeek reasoning_content 等）。仅用于过程展示，
    #: 不回传模型、不进入 checkpointer 消息（docs/42 §2）。
    reasoning: str | None = None

    def has_tool_calls(self) -> bool:
        return bool(self.tool_calls)


class ToolSpec(BaseModel):
    """暴露给模型的工具声明（连接器/内置工具的统一形态，§4）。"""

    name: str
    description: str = ""
    parameters: dict[str, Any] = Field(default_factory=dict)  # JSON Schema


@runtime_checkable
class ChatModel(Protocol):
    """模型接入协议：内核 generate 节点唯一依赖的模型接口位。"""

    provider: str

    async def ainvoke(
        self, messages: list[dict[str, Any]], tools: list[ToolSpec] | None = None
    ) -> ModelReply:
        """执行一次模型调用。失败应抛异常（由 runner 层留痕后上抛）。"""
        ...
