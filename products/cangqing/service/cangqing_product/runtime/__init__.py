"""苍擎运行时（W8：由 legacy ``cangqing/`` 迁入产品服务）。

包含审计、认证、渠道、连接器、内核、本体、员工包、服务组件与存储层。
对外入口仍按组件启动：``python -m cangqing_product.runtime.services <component>``；
产品 BFF 逐步替换门面转发为直接调用本包（W9）。
"""

__version__ = "0.1.0"
