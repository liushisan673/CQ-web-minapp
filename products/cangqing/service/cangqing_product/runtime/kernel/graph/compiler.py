"""compile(pack) → graph 统一入口（§3.1，贯穿三档的锚点）。

- 一档：``compile(instance)`` → 单 generate 循环节点图（langgraph
  StateGraph，checkpointer 由 runner 注入）；
- 矩阵扩展点：``compile_matrix`` —— supervisor 图 = 员工图作子图 +
  supervisor 节点编排。**M1 只留接口位不实现**（M3 交付）；license
  未开 matrix 模块时调用直接拒（软开关，§1.2）；
- 中台扩展点：``EmployeeFactory`` 协议 —— 工厂动态生成员工图（M5）。

KernelContext：runner 装配的运行时依赖束（模型/工具/审计注入的执行点），
图节点只通过它取依赖 —— 保证"员工图代码不碰留痕"（§3.1）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Protocol

from cangqing_product.runtime.kernel.graph.context import KernelContext
from cangqing_product.runtime.kernel.graph.instance import EmployeeInstance
from cangqing_product.runtime.kernel.graph.nodes import (
    EmployeeState,
    generate_node,
    merge_messages,
    route_after_generate,
)


class NotTierCapable(Exception):
    """包/实例不具备该档位编译条件（tiers 不含目标档）。"""


class MatrixNotEnabled(Exception):
    """license 未开 matrix 模块，拒编 supervisor 图（软开关，§1.2/§2.5）。"""


def compile(
    instance: EmployeeInstance,
    checkpointer: Any | None = None,
) -> Any:
    """一档员工图编译：单 generate 循环节点（§3.1）。

    :param instance: 员工实例（配置 + 图定义）。
    :param checkpointer: langgraph checkpointer（由 runner 注入；
        不传则纯内存，仅供单测拓扑检查）。
    :return: 编译后的 langgraph 图（Runnable，ainvoke 可执行）。
    """
    if "agent" not in instance.pack.pack.tiers:
        raise NotTierCapable(
            f"包 {instance.pack.pack.id} 的 tiers={instance.pack.pack.tiers} 不含 agent，"
            "不能按一档单节点图编译"
        )
    from langgraph.graph import END, START, StateGraph

    builder = StateGraph(EmployeeState)
    builder = builder.add_node(instance.graph_def.node, generate_node)
    builder = builder.add_edge(START, instance.graph_def.node)
    builder = builder.add_conditional_edges(
        instance.graph_def.node,
        route_after_generate,
        {instance.graph_def.node: instance.graph_def.node, END: END},
    )
    return builder.compile(checkpointer=checkpointer)


# ------------------------------------------------------------------ 矩阵位
def compile_matrix(  # noqa: RUF029 - 接口位，异步签名按 M3 冻结预留
    instances: list[EmployeeInstance],
    checkpointer: Any | None = None,
    license_facade: Any | None = None,
) -> Any:
    """矩阵扩展点（§3.1）：supervisor 图 = 员工图作子图 + supervisor 编排。

    **M1 只留接口位不实现**（M3 交付）；调用即抛：
    - license 未开 ``modules.matrix`` → :class:`MatrixNotEnabled`（软开关拒）；
    - 已开但未实现 → NotImplementedError（接口位语义）。
    """
    if license_facade is not None and not license_facade.module_enabled("matrix"):
        raise MatrixNotEnabled(
            "当前 license 未开启 matrix 模块（sku=agent 一档），拒编 supervisor 图"
        )
    raise NotImplementedError(
        "supervisor 图编译为 M3 交付内容（§3.1 矩阵扩展点，M1 仅接口位）"
    )


class EmployeeFactory(Protocol):
    """中台扩展点（§3.1）：工厂动态生成员工图（M5 交付，接口位）。"""

    def create_employee_graph(self, spec: dict) -> EmployeeInstance: ...
