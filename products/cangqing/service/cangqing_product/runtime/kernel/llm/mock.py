"""Mock 模型（开发自测用，GOAL.md 红线：仅打通结构，不用于 M1 验收）。

行为：按**对话状态**回放预设脚本（确定性、可断言、中断恢复重放不漂移）——
第 n 回合（以输入消息中 assistant 条数计）返回 ``script[n]``；
script 覆盖不到的回合回退纯文本。用于驱动 generate 循环节点的
"模型调用 → 工具执行 → 模型调用 → 最终文本" 全链路。

按状态而非调用计数选脚本的原因：langgraph 中断恢复会重放节点，
若按调用次数递增，同一回合在重放前后会取到不同脚本项。
"""

from __future__ import annotations

from typing import Any

from cangqing_product.runtime.kernel.llm.base import ModelReply, ToolSpec


def _turn_of(messages: list[dict[str, Any]]) -> int:
    """当前回合数 = 输入消息中 assistant 条数。"""
    return sum(1 for m in messages if m.get("role") == "assistant")


class MockChatModel:
    """脚本回放式 mock 模型。

    :param script: 预设回复序列（ModelReply 或 dict）；按回合索引取用。
    :param model_name: 留痕 payload 中的模型标识（默认 "mock-model"）。
    """

    provider = "mock"

    def __init__(
        self,
        script: list[ModelReply | dict[str, Any]] | None = None,
        model_name: str = "mock-model",
    ) -> None:
        self.model_name = model_name
        self.script: list[ModelReply] = [
            m if isinstance(m, ModelReply) else ModelReply.model_validate(m)
            for m in (script or [])
        ]
        self.call_count = 0

    async def ainvoke(
        self, messages: list[dict[str, Any]], tools: list[ToolSpec] | None = None
    ) -> ModelReply:
        self.call_count += 1
        turn = _turn_of(messages)
        if turn < len(self.script):
            reply = self.script[turn].model_copy()
        else:
            # script 未覆盖：兜底纯文本（不挂工具循环）
            reply = ModelReply(text="(mock) 已收到消息，当前无更多脚本回复。")
        reply.model = self.model_name
        return reply
