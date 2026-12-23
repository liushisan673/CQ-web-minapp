"""kernel/graph —— 员工图编译（§3.1）。

统一入口：``compile(instance) → graph``（一档单节点 / 矩阵 supervisor /
中台工厂同入口贯穿三档，"内核可换、资产不换"的锚）。

- 一档：单 ``generate`` 循环节点（模型调用 + 工具执行，条件边回环）；
- 矩阵扩展点：``compile_matrix`` 仅接口位（supervisor 图 = 员工图作子图 +
  supervisor 节点编排，M3 实现）；
- 中台扩展点：``EmployeeFactory`` 仅接口位（工厂动态生成员工图，M5 实现）。
"""

from cangqing_product.runtime.kernel.graph.compiler import (
    compile,
    compile_matrix,
    EmployeeFactory,
    MatrixNotEnabled,
    NotTierCapable,
)
from cangqing_product.runtime.kernel.graph.instance import (
    EmployeeInactive,
    EmployeeInstance,
    PackImportError,
    import_pack,
    load_employee,
    parse_pack_file,
    reload_pack,
)
from cangqing_product.runtime.kernel.graph.nodes import EmployeeState, generate_node

__all__ = [
    "compile",
    "compile_matrix",
    "EmployeeFactory",
    "MatrixNotEnabled",
    "NotTierCapable",
    "EmployeeInstance",
    "EmployeeInactive",
    "PackImportError",
    "import_pack",
    "load_employee",
    "parse_pack_file",
    "reload_pack",
    "EmployeeState",
    "generate_node",
]
