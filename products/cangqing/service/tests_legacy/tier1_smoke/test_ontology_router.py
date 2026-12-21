"""tier1 冒烟：EntityRouter 接口冻结位（§2.2）。

存储形态【待定】不得定稿 —— 本文件只测接口签名、EntityRef 结构、
NoopRouter 空语义，不触及任何存储实现。
"""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import fields

from cangqing_product.runtime.ontology.router import EntityRef, EntityRouter, NoopRouter


def _ref() -> EntityRef:
    return EntityRef(
        entity_id="ent-0001",
        entity_type="customer",
        source_system="crm",
        system_key="cust_id=1024",
        display_name="西安某某公司",
        attrs={"region": "西北"},
    )


class TestEntityRef:
    def test_field_order_and_names_match_doc(self):
        """§2.2 dataclass 字段逐字对齐：entity_id/entity_type/source_system/system_key/display_name/attrs。"""
        names = [f.name for f in fields(EntityRef)]
        assert names == [
            "entity_id", "entity_type", "source_system",
            "system_key", "display_name", "attrs",
        ]

    def test_construction(self):
        ref = _ref()
        assert ref.entity_id == "ent-0001"
        assert ref.source_system == "crm"
        assert ref.system_key == "cust_id=1024"
        assert ref.attrs == {"region": "西北"}


class TestProtocolSignatures:
    def test_three_methods_frozen(self):
        """§2.2 三方法签名逐字对齐（含默认值：entity_type/context/relation/hops）。"""
        resolve_sig = inspect.signature(EntityRouter.resolve)
        assert list(resolve_sig.parameters) == ["self", "name", "entity_type", "context"]
        assert resolve_sig.parameters["entity_type"].default is None
        assert resolve_sig.parameters["context"].default is None
        assert resolve_sig.return_annotation == "list[EntityRef]"

        neighbors_sig = inspect.signature(EntityRouter.neighbors)
        assert list(neighbors_sig.parameters) == ["self", "entity_id", "relation", "hops"]
        assert neighbors_sig.parameters["relation"].default is None
        assert neighbors_sig.parameters["hops"].default == 1
        assert neighbors_sig.return_annotation == "list[EntityRef]"

        register_sig = inspect.signature(EntityRouter.register)
        assert list(register_sig.parameters) == ["self", "refs"]
        assert register_sig.return_annotation == "None"

    def test_all_methods_async(self):
        for method in (EntityRouter.resolve, EntityRouter.neighbors, EntityRouter.register):
            assert inspect.iscoroutinefunction(method)


class TestNoopRouter:
    def test_satisfies_protocol(self):
        router: EntityRouter = NoopRouter()
        assert isinstance(router, EntityRouter)  # runtime_checkable

    def test_resolve_returns_empty_without_optional_args(self):
        router = NoopRouter()
        assert asyncio.run(router.resolve("张三")) == []
        assert asyncio.run(router.resolve("张三", entity_type="customer")) == []
        assert asyncio.run(router.resolve("张三", context={"hint": 1})) == []

    def test_neighbors_returns_empty(self):
        router = NoopRouter()
        assert asyncio.run(router.neighbors("ent-0001")) == []
        assert asyncio.run(router.neighbors("ent-0001", relation="owns", hops=2)) == []

    def test_register_silently_discards(self):
        router = NoopRouter()
        result = asyncio.run(router.register([_ref()]))
        assert result is None
        # 注册后仍为空（降级模式：注册表恒空 → 不注入 entity_resolve）
        assert asyncio.run(router.resolve("张三")) == []
