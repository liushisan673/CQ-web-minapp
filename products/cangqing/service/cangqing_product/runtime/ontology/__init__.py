"""ontology —— EntityRouter 接口 + 注册表（§2.2，实现可缺省）。

M0 已冻结：EntityRouter 三方法签名 + EntityRef + NoopRouter 空实现。
存储形态/文件格式均【待定】，不得定稿。
"""
from cangqing_product.runtime.ontology.router import EntityRef, EntityRouter, NoopRouter

__all__ = ["EntityRef", "EntityRouter", "NoopRouter"]
