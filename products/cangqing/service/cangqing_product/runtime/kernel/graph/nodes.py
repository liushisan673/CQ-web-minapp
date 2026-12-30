"""generate 循环节点（§3.1：一档 = 单节点图，模型调用 + 工具执行）。

结构（单节点 + 条件边回环，每次模型调用是一个 super-step，
checkpointer 逐回合落快照，中断恢复粒度=回合）::

    START ──▶ generate ──(有工具调用结果待消化)──▶ generate（回环）
                    │
                    └─(无)──▶ END

留痕边界（§3.1 红线）：本文件**不 import audit**——模型与工具的
AuditEvent 由 runner 层的 AuditedModel / AuditedTool 装饰器产生，
员工图代码不碰留痕。

工具执行中的 ``interrupt()``（langgraph.types）用于人工确认类工具的
中断恢复（Human-in-the-loop）；由工具自身声明，节点原样透传。
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, TypedDict

from langchain_core.runnables import RunnableConfig

from cangqing_product.runtime.kernel.graph.context import KernelContext
from cangqing_product.runtime.kernel.graph.limits import resolve_max_turns
from cangqing_product.runtime.kernel.llm.history_compact import (
    compact_messages_for_model,
)
from cangqing_product.runtime.kernel.llm.errors import ModelEmptyResponseError

#: 只读工具：同一模型步内可并发执行（docs/40 P3）。
#: 只要有一个工具不在集合内（写操作/未知工具/需中断的确认类工具），
#: 整步退化为串行，保证副作用顺序。
READ_ONLY_TOOLS = frozenset({
    "kb.search",
    "asset.search",
    "asset.read",
    "crm.customer_search",
    "project.list_files",
    "project.read_file",
    "web.search",
    "web.fetch",
})


class ReplaceMessages(list[dict[str, Any]]):
    """要求 reducer 替换整个消息通道（记忆压缩/系统提示词刷新用）。"""


class EmployeeState(TypedDict, total=False):
    """员工图状态：messages 为 OpenAI 风格 dict 列表，追加式合并。

    注：``merge_messages`` 以函数对象入 Annotated（langgraph 从
    get_type_hints 提取可调用 reducer；字符串注解会被其忽略）。
    """

    messages: Annotated[list[dict[str, Any]], "merge_messages"]


def merge_messages(left: list[dict[str, Any]], right: list[dict[str, Any]] | None):
    """messages reducer：默认追加；显式 ReplaceMessages 时替换整个通道。"""
    if isinstance(right, ReplaceMessages):
        return list(right)
    if not right:
        return left
    return left + list(right)


EmployeeState.__annotations__["messages"] = Annotated[
    list[dict[str, Any]], merge_messages
]


def _effective_max_turns(ctx: Any) -> int:
    explicit = getattr(ctx, "max_turns", None)
    if isinstance(explicit, int) and not isinstance(explicit, bool) and explicit > 0:
        return explicit
    graph = getattr(getattr(ctx, "instance", None), "graph_def", None)
    return resolve_max_turns(getattr(graph, "max_turns", None))


def _with_finalize_instruction(messages: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """最后一次模型调用时注入收尾指令（不改状态，仅本次请求投影）。"""
    instruction = (
        f"\n\n【最后一次模型调用】本轮模型调用机会即将用完（上限 {limit} 次）。"
        "请不要再调用工具，直接基于已完成的工作给用户最终答复："
        "说明已交付/已生成的文件与路径、结果摘要、未完成事项与下一步建议。"
    )
    out = list(messages)
    if out and isinstance(out[0], dict) and out[0].get("role") == "system":
        first = dict(out[0])
        first["content"] = f"{first.get('content') or ''}{instruction}"
        out[0] = first
    else:
        out.insert(0, {"role": "system", "content": instruction.strip()})
    return out


_RAW_TOOL_MARKERS = (
    "<｜DSML｜", "<|DSML|", "<｜tool▁calls｜", "<|tool_calls|",
    "<tool_call", "</invoke>", "<invoke name=",
)


def _strip_raw_tool_markup(text: str) -> tuple[str, bool]:
    """清理模型在禁用工具后把工具调用标记写进正文的情况。"""
    raw = str(text or "")
    cut = len(raw)
    for marker in _RAW_TOOL_MARKERS:
        index = raw.find(marker)
        if index != -1 and index < cut:
            cut = index
    if cut < len(raw):
        return raw[:cut].strip(), True
    return raw.strip(), False


def _turn_limit_notice(limit: int) -> str:
    return (
        f"（本轮已达到单轮模型调用上限 {limit} 次，已停止继续执行。"
        "已生成文件保留在项目工作区与待审查变更中；请回复“继续”完成剩余步骤。）"
    )


async def generate_node(state: EmployeeState, config: RunnableConfig) -> dict:
    """一档唯一节点：一次模型调用 +（若模型发起）工具执行。

    - **中断恢复重放**：最后一条消息是 assistant(tool_calls) 且其工具
      尚无结果 → 上个 super-step 工具执行被 interrupt 打断，仅重放
      待定工具，不重复调用模型（checkpointer 保存了部分写入）；
    - 模型回复含 tool_calls → 执行全部工具，追加 assistant(tool_calls)
      与 tool 结果消息，由条件边回环进入下一回合；
    - 纯文本回复 → 追加 assistant 消息，条件边走向 END；
    - 本轮模型调用次数达硬上限 → 最后一次调用禁用工具并要求收尾总结；
      仍超限则追加兜底消息终止（防失控）。

    发给模型的 `messages` 经 `compact_messages_for_model` 投影压缩（历史长
    工具参数/旧工具结果截断），图状态与 checkpointer 仍保留完整消息。
    """
    from cangqing_product.runtime.kernel.llm.base import ToolCall

    ctx: KernelContext = config["configurable"]["kernel_ctx"]
    messages = list(state.get("messages", []))

    max_turns = _effective_max_turns(ctx)
    assistant_total = sum(1 for m in messages if m.get("role") == "assistant")
    try:
        baseline = max(0, int(getattr(ctx, "turn_baseline", 0) or 0))
    except (TypeError, ValueError):
        baseline = 0
    turns_used = max(0, assistant_total - baseline)
    if turns_used >= max_turns:
        return {"messages": [{
            "role": "assistant",
            "content": (
                f"（本轮已达到单轮模型调用上限 {max_turns} 次，自动停止继续调用模型。"
                "已生成或修改的文件保留在项目工作区与待审查变更中，可查看后继续发起下一轮。）"
            ),
        }]}
    is_final_turn = turns_used >= max_turns - 1

    last = messages[-1] if messages else None
    if last is not None and last.get("role") == "assistant" and last.get("tool_calls"):
        pending = [
            tc for tc in last["tool_calls"]
            if not any(
                m.get("role") == "tool" and m.get("tool_call_id") == tc.get("id")
                for m in messages
            )
        ]
        if pending:
            out: list[dict[str, Any]] = []
            for tc in pending:
                call = ToolCall(
                    id=str(tc.get("id", "")),
                    name=str(tc.get("name", "")),
                    args=dict(tc.get("args") or {}),
                )
                result = await ctx.run_tool(call)  # 可 interrupt（恢复值经 Command 回填）
                out.append({
                    "role": "tool",
                    "tool_call_id": call.id,
                    "name": call.name,
                    "content": str(result),
                })
            # 重放待定工具的步不 drain steering：先消化工具，下一步再注入
            # （docs/38：不打断在跑的工具，在下一个安全边界生效）
            return {"messages": out}

    # steering 注入点（docs/38 阶段 B）：模型步边界 drain，追加为 user 消息。
    # 注入的消息必须随本步返回（merge reducer 落进 checkpointer 状态），
    # 否则下一轮图状态里看不到这条消息。
    steered: list[dict[str, Any]] = []
    if ctx.steer is not None:
        for text in ctx.steer.drain():
            steered.append({"role": "user", "content": text})
    if steered:
        messages = messages + steered

    try:
        # P0-C2：每步从 Active Tools 取当前工具 specs（tool.load 可动态补充）
        provider = getattr(ctx, "tool_specs_provider", None)
        model_messages = compact_messages_for_model(messages)
        if is_final_turn:
            # 最后一次机会：禁用工具并要求模型收尾总结，避免无限工具回环
            tool_specs = []
            model_messages = _with_finalize_instruction(model_messages, max_turns)
        else:
            tool_specs = provider() if provider is not None else ctx.tool_specs
        reply = await ctx.model.ainvoke(model_messages, tools=tool_specs)

        if reply.has_tool_calls():
            if is_final_turn:
                cleaned, _ = _strip_raw_tool_markup(reply.text or "")
                text = (
                    f"{cleaned}\n\n{_turn_limit_notice(max_turns)}"
                    if cleaned else _turn_limit_notice(max_turns)
                )
                return {"messages": steered + [{"role": "assistant", "content": text}]}
            out2: list[dict[str, Any]] = [{
                "role": "assistant",
                "content": reply.text,
                "tool_calls": [
                    {"id": tc.id, "name": tc.name, "args": tc.args}
                    for tc in reply.tool_calls
                ],
            }]
            calls = list(reply.tool_calls)
            # 只读工具并发；含写操作或未知工具则整体串行（docs/40 P3）。
            if len(calls) > 1 and all(tc.name in READ_ONLY_TOOLS for tc in calls):
                results = await asyncio.gather(*[ctx.run_tool(tc) for tc in calls])
            else:
                results = []
                for tc in calls:
                    results.append(await ctx.run_tool(tc))  # audited（runner 层），可 interrupt
            for tc, result in zip(calls, results):
                out2.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "name": tc.name,
                    "content": str(result),
                })
            return {"messages": steered + out2}

        cleaned, had_markup = _strip_raw_tool_markup(reply.text or "")
        if not cleaned:
            if is_final_turn or had_markup:
                # 最后一次调用/工具标记泄漏不把整轮判失败，给出上限收尾提示
                return {"messages": steered + [{
                    "role": "assistant",
                    "content": _turn_limit_notice(max_turns),
                }]}
            # 不把 reasoning 耗尽 token 或供应商空 choice 当成成功的空回复。
            # 异常由 runner/Core 收敛为 failed，避免前端收到 completed 却没有答案。
            raise ModelEmptyResponseError()

        content = (
            f"{cleaned}\n\n{_turn_limit_notice(max_turns)}"
            if had_markup else cleaned
        )
        return {"messages": steered + [{
            "role": "assistant",
            "content": content,
        }]}
    except BaseException:
        # LangGraph 只有节点正常返回才写入检查点；异常（包括 CancelledError
        # 和 interrupt 的特殊控制流）时，本批 steer 尚未落图状态，必须放回。
        # 若工具副作用已发生，重新注入的是用户消息，不自动重放工具调用。
        rollback = getattr(ctx.steer, "rollback", None)
        if callable(rollback):
            rollback()
        raise


def route_after_generate(state: EmployeeState) -> str:
    """条件边路由：最后一条是 tool 结果 → 回环 generate；否则 END。"""
    messages = state.get("messages", [])
    if messages and messages[-1].get("role") == "tool":
        return "generate"
    return "__end__"
