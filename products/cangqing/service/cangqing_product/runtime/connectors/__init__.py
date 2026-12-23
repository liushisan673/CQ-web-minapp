"""连接器运行时（M2 / G5c）：MCP stdio / SSE / streamable HTTP + 只读白名单。

外部系统通过 ``CQ_MCP_CONNECTORS`` 注入，场景包 ``tools.connectors`` 只引用 server 名；
所有工具调用先过只读白名单与每分钟配额，写操作直接拒绝。
"""

from cangqing_product.runtime.connectors.base import (
    ConnectorBusyError,
    ConnectorCapacityError,
    ConnectorConfig,
    ConnectorError,
    ConnectorRegistry,
    ConnectorTool,
    ConnectorUnavailableError,
    QuotaExceeded,
    ReadOnlyConnector,
    ReadOnlyViolation,
    is_read_only_tool,
    load_connector_configs,
    normalize_transport,
)
from cangqing_product.runtime.connectors.mcp import McpConnector

__all__ = [
    "ConnectorBusyError",
    "ConnectorCapacityError",
    "ConnectorConfig",
    "ConnectorError",
    "ConnectorRegistry",
    "ConnectorTool",
    "ConnectorUnavailableError",
    "QuotaExceeded",
    "ReadOnlyConnector",
    "ReadOnlyViolation",
    "McpConnector",
    "is_read_only_tool",
    "load_connector_configs",
    "normalize_transport",
]
