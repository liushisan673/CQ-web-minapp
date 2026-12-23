"""EntityRouter —— 本体可插拔的唯一接口约束（§2.2，M0 冻结）。

冻结范围：仅三方法签名 + EntityRef 结构，与文档 §2.2 逐字对齐。
**存储形态、文件格式均【待定】**（关系表+内存图仅为 MVP 候选，
entity_* 表只建不冻，§7 / §11）——本模块不引入任何存储决策。

运行时注入逻辑（§2.2，M1 内核实现时兑现）：
注册表有数据 → 员工工具清单注入 ``entity_resolve`` + "先解析后查询"；
空（NoopRouter）→ 不注入，走各系统名称查询（降级模式）。
LLM 永远调不到空工具。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


@dataclass
class EntityRef:
    """实体引用（§2.2 逐字冻结）：跨系统实体的主键映射单元。"""

    entity_id: str
    entity_type: str
    source_system: str  # crm / erp / oa / ...
    system_key: str  # 该系统内的主键，如 cust_id=1024
    display_name: str
    attrs: dict[str, Any]


@runtime_checkable
class EntityRouter(Protocol):
    """本体路由接口（§2.2 唯一冻结约束，三方法签名逐字对齐文档）。

    一档只交付接口位 + 空实现 NoopRouter；真实现按客户选装（M6 或按需）。
    """

    async def resolve(
        self,
        name: str,
        entity_type: str | None = None,
        context: dict | None = None,
    ) -> list[EntityRef]:
        """按名称（及可选类型/上下文）解析实体。"""
        ...

    async def neighbors(
        self,
        entity_id: str,
        relation: str | None = None,
        hops: int = 1,
    ) -> list[EntityRef]:
        """查询实体的邻居（可选关系类型与跳数）。"""
        ...

    async def register(self, refs: list[EntityRef]) -> None:
        """登记实体引用。"""
        ...


class NoopRouter:
    """空实现（§2.2：一档交付的接口位）。

    语义：注册表恒空 → resolve/neighbors 恒返回空列表、register 静默丢弃。
    配合内核降级模式：不注入 ``entity_resolve``，LLM 调不到空工具。
    """

    async def resolve(
        self,
        name: str,
        entity_type: str | None = None,
        context: dict | None = None,
    ) -> list[EntityRef]:
        return []

    async def neighbors(
        self,
        entity_id: str,
        relation: str | None = None,
        hops: int = 1,
    ) -> list[EntityRef]:
        return []

    async def register(self, refs: list[EntityRef]) -> None:
        return None
