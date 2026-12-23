"""pack —— 场景包解析/校验/导入（§2.1 对外资产契约，两线共用）。

M0 已冻结：v1 格式 Pydantic 模型 + 校验器（未知字段拒绝、
id+version 全局唯一、ontology 缺失≠false）。
"""
from cangqing_product.runtime.pack.models import ScenarioPack
from cangqing_product.runtime.pack.registry import PackAlreadyRegistered, PackRegistry

__all__ = ["ScenarioPack", "PackRegistry", "PackAlreadyRegistered"]
