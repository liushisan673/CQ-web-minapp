"""场景包导入台账：``pack.id + version`` 全局唯一（§2.1 校验规则 1）。

M0 为进程内注册表（单一事实源接口形态）；M1 落 pack_instance 表
（id, version, checksum, imported_at, factory_test，§7），
本类的对外方法签名即未来表操作的接口位，替换存储不动调用方。
"""

from __future__ import annotations

from typing import Any, Mapping

from cangqing_product.runtime.pack.models import ScenarioPack


class PackRegistryError(Exception):
    """场景包注册/导入错误基类。"""


class PackAlreadyRegistered(PackRegistryError):
    """``pack.id + version`` 全局唯一冲突（§2.1）。"""

    def __init__(self, pack_id: str, version: str) -> None:
        self.pack_id = pack_id
        self.version = version
        super().__init__(f"pack.id+version 已存在，拒绝重复导入: {pack_id}@{version}")


class PackRegistry:
    """已导入场景包台账（唯一性校验的执行点）。

    用法::

        registry = PackRegistry()
        pack = registry.import_pack(yaml_dict)   # 解析+校验+唯一性检查
    """

    def __init__(self) -> None:
        self._packs: dict[tuple[str, str], ScenarioPack] = {}

    def register(self, pack: ScenarioPack) -> ScenarioPack:
        """登记一个已通过 schema 校验的包；重复 (id, version) 抛冲突。"""
        key = pack.unique_key
        if key in self._packs:
            raise PackAlreadyRegistered(key[0], key[1])
        self._packs[key] = pack
        return pack

    def import_pack(self, data: Mapping[str, Any]) -> ScenarioPack:
        """解析 → 校验（未知字段即拒）→ 唯一性检查 → 登记。"""
        pack = ScenarioPack.model_validate(dict(data))
        return self.register(pack)

    def has(self, pack_id: str, version: str) -> bool:
        return (pack_id, version) in self._packs

    def get(self, pack_id: str, version: str) -> ScenarioPack | None:
        return self._packs.get((pack_id, version))

    def __len__(self) -> int:
        return len(self._packs)
