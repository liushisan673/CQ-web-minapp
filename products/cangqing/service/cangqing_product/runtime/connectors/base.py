"""只读连接器框架（M2 / G5c）。

- 连接器是独立外部进程（MCP stdio）或远程 MCP server（SSE / streamable HTTP）；
- 所有工具调用先过只读白名单：只放行 read/list/search/get/query/fetch/describe/lookup；
- 写操作（create/update/delete/execute/run/insert/drop）直接拒绝；
- 真正的外部系统连接由部署配置 ``CQ_MCP_CONNECTORS`` 注入，场景包只引用 server 名；
- 每次工具调用受超时与每分钟调用配额约束（``CQ_MCP_CALLS_PER_MINUTE`` 兜底）。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Protocol

#: 工具名中出现这些词才允许
READ_VERBS = frozenset(
    {"read", "list", "search", "get", "query", "fetch", "describe", "lookup", "find", "count", "report"}
)

#: 出现这些词直接拒绝（优先于 READ_VERBS）。注意不把 run 放这里：
#: ERPNext 的 run_report 是只读报表；run_sql 仍因为没有 read 动词被拒绝。
WRITE_VERBS = frozenset(
    {"create", "update", "delete", "remove", "write", "insert", "drop", "execute", "approve", "submit", "send"}
)

#: 支持的传输方式；``streamable_http`` 等别名统一归一为 ``http``。
TRANSPORTS = frozenset({"stdio", "sse", "http"})
_TRANSPORT_ALIASES = {
    "": "stdio",
    "stdio": "stdio",
    "sse": "sse",
    "http": "http",
    "streamable_http": "http",
    "streamable-http": "http",
    "streamablehttp": "http",
}


class ConnectorError(Exception):
    """连接器调用失败（连接、协议、业务错误）。"""


class ReadOnlyViolation(ConnectorError):
    """连接器工具不在只读白名单内。"""


class QuotaExceeded(ConnectorError):
    """连接器每分钟调用配额已用尽。"""


class ConnectorUnavailableError(ConnectorError):
    """连接器不可用（未配置/启动失败/冷却中/异常退出）。"""


class ConnectorBusyError(ConnectorError):
    """连接器启动并发已满，等待超时（启动繁忙）。"""


class ConnectorCapacityError(ConnectorError):
    """租户常驻连接器数量达到上限且无可回收资源。"""


def is_read_only_tool(name: str) -> bool:
    tokens = [t for t in name.lower().replace("-", "_").replace(".", "_").split("_") if t]
    if any(t in WRITE_VERBS for t in tokens):
        return False
    return any(t in READ_VERBS for t in tokens)


def normalize_transport(value: Any) -> str:
    """把配置里的传输名归一为 ``stdio`` / ``sse`` / ``http``。"""
    key = str(value or "").strip().lower()
    return _TRANSPORT_ALIASES.get(key, key)



@dataclass
class ConnectorTool:
    name: str
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)


class ReadOnlyConnector(Protocol):
    name: str

    async def list_tools(self) -> list[ConnectorTool]:
        ...

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        ...

    async def close(self) -> None:
        ...


@dataclass
class ConnectorConfig:
    """``CQ_MCP_CONNECTORS`` / 控制台的单条配置。

    - ``transport=stdio``：``command + args + env + cwd``，本地子进程；
    - ``transport=sse``：``url`` 为 SSE 入口（GET 流），消息 POST 到服务端下发地址；
    - ``transport=http``：``url`` 为 streamable HTTP 端点（POST JSON-RPC）。
    ``headers`` 用于远程传输的认证头（控制台存储时整体加密）。
    """

    name: str
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None
    timeout: float = 30.0
    transport: str = "stdio"
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    calls_per_minute: int = 60


def load_connector_configs(raw: str | None = None) -> dict[str, ConnectorConfig]:
    """从环境变量/JSON 读取连接器配置。

    格式::

        {"crm": {"transport": "http", "url": "https://crm.example.com/mcp",
                 "headers": {"Authorization": "Bearer ..."}},
         "erpnext": {"command": "python", "args": ["-m", "erpnext_mcp"]}}

    ``transport`` 缺省为 ``stdio``；远程传输（sse/http）必须提供 ``url``。
    """
    text = raw if raw is not None else os.environ.get("CQ_MCP_CONNECTORS", "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ConnectorError(f"CQ_MCP_CONNECTORS 不是合法 JSON: {e}") from e
    if not isinstance(data, dict):
        raise ConnectorError("CQ_MCP_CONNECTORS 必须是对象")
    configs: dict[str, ConnectorConfig] = {}
    for name, item in data.items():
        if not isinstance(item, dict):
            raise ConnectorError(f"连接器 {name} 配置必须是对象")
        transport = normalize_transport(item.get("transport"))
        if transport not in TRANSPORTS:
            raise ConnectorError(f"连接器 {name} 传输方式不支持: {item.get('transport')}")
        command = str(item.get("command") or "").strip()
        url = str(item.get("url") or "").strip() or None
        if transport == "stdio":
            if not command:
                raise ConnectorError(f"连接器 {name} 缺少 command")
        elif not url:
            raise ConnectorError(f"连接器 {name} 使用 {transport} 传输，缺少 url")
        try:
            timeout = float(item.get("timeout") or item.get("timeout_seconds") or 30.0)
            calls_per_minute = int(item.get("calls_per_minute") or 60)
            env = {str(k): str(v) for k, v in (item.get("env") or {}).items()}
            headers = {str(k): str(v) for k, v in (item.get("headers") or {}).items()}
        except (AttributeError, TypeError, ValueError) as e:
            raise ConnectorError(f"连接器 {name} 配置字段格式错误: {e}") from e
        configs[str(name)] = ConnectorConfig(
            name=str(name),
            command=command,
            args=[str(x) for x in item.get("args") or []],
            env=env,
            cwd=str(item["cwd"]) if item.get("cwd") else None,
            timeout=timeout,
            transport=transport,
            url=url,
            headers=headers,
            calls_per_minute=calls_per_minute,
        )
    return configs


class ConnectorRegistry:
    """按场景包声明的 server 名取连接器；未配置的连接器返回 None。"""

    def __init__(self, configs: dict[str, ConnectorConfig] | None = None) -> None:
        self._configs = configs if configs is not None else load_connector_configs()
        self._instances: dict[str, Any] = {}

    def configured(self, name: str) -> bool:
        return name in self._configs

    def config(self, name: str) -> ConnectorConfig | None:
        return self._configs.get(name)

    def names(self) -> list[str]:
        return sorted(self._configs)

    async def get(self, name: str) -> ReadOnlyConnector | None:
        if name not in self._configs:
            return None
        if name in self._instances:
            return self._instances[name]
        from cangqing_product.runtime.connectors.mcp import McpConnector

        connector = McpConnector(self._configs[name])
        await connector.connect()
        self._instances[name] = connector
        return connector

    async def close(self) -> None:
        for connector in self._instances.values():
            await connector.close()
        self._instances.clear()
