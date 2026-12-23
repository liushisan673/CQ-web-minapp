"""Tool Catalog 与 Schema Cache（docs/88 §5.1/§5.2，P0-C1 基础层）。

- **Tool Catalog**：轻量目录条目（元数据、无完整参数 Schema），用于发现/权限前置过滤；
- **Schema Cache**：完整工具定义（description/input_schema）与字符/Token 估算；
- 两者都由连接器 ``tools/list`` 刷新构建，进程内按租户/连接器/指纹/版本/TTL 隔离；
- 缓存不是权限权威来源，授权判定每次在 Run/调用阶段实时执行。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from cangqing_product.runtime.connectors.base import ConnectorTool, is_read_only_tool


def estimate_chars(tool_name: str, description: str, parameters: dict[str, Any]) -> int:
    """与 executor/ metrics 的 Schema 估算口径保持一致。"""
    return (
        len(tool_name)
        + len(description or "")
        + len(json.dumps(parameters or {}, ensure_ascii=False, separators=(",", ":")))
    )


def estimate_tokens(chars: int) -> int:
    return max(1, (chars + 3) // 4) if chars else 0


def tools_fingerprint(tools: list[ConnectorTool]) -> str:
    """工具列表哈希：name/description/inputSchema 变化即视为目录变化。"""
    payload = [
        {
            "name": tool.name,
            "description": tool.description or "",
            "inputSchema": tool.input_schema or {},
        }
        for tool in tools
    ]
    ordered = sorted(payload, key=lambda item: item["name"])
    raw = json.dumps(ordered, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def schema_version(fingerprint: str, tools_hash: str, tool_name: str) -> str:
    raw = f"{fingerprint}:{tools_hash}:{tool_name}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


_CATEGORY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("approval", ("approval", "审批", "app-oa")),
    ("meeting", ("meeting", "会议", "日程", "calendar", "schedule")),
    ("contacts", ("contact", "通讯录", "user", "department", "org")),
    ("file", ("file", "doc", "文件", "文档", "media", "upload", "download")),
    ("knowledge", ("kb.", "knowledge", "知识库", "search", "检索")),
    ("crm", ("customer", "crm", "客户")),
    ("erp", ("erp", "order", "invoice", "receipt", "report", "报表")),
)


def infer_tool_category(name: str, description: str = "") -> str:
    text = f"{name} {description}".lower()
    for category, keywords in _CATEGORY_KEYWORDS:
        if any(keyword in text for keyword in keywords):
            return category
    return "general"


def infer_capability(provider: str, name: str, description: str = "") -> str:
    category = infer_tool_category(name, description)
    short = (description or "").strip().splitlines()[0][:80] if (description or "").strip() else ""
    return f"{provider}:{category}:{short or name}"


@dataclass
class ToolCatalogEntry:
    """轻量目录条目（Tool Catalog），不含完整 inputSchema。"""

    tool_id: str
    tool_name: str
    raw_name: str
    description: str
    provider: str
    connector_id: str
    tool_category: str
    capability: str
    input_schema_version: str
    permission_requirements: dict[str, Any]
    execution_target: dict[str, Any]
    connection_status: str
    enabled_status: bool
    injection_mode: str = "on_demand"
    read_only: bool = False
    requires_confirmation: bool = False
    aliases: list[str] = field(default_factory=list)
    schema_chars: int = 0
    schema_tokens_est: int = 0


@dataclass
class CachedToolSchema:
    """Schema Cache 条目：完整工具定义 + 估算值。"""

    tool_id: str
    tool_name: str
    version: str
    tool: ConnectorTool
    chars: int
    tokens_est: int


class SchemaCache:
    """按 tool_id 保存完整工具定义（由 tools/list 刷新构建）。"""

    def __init__(self) -> None:
        self._items: dict[str, CachedToolSchema] = {}

    def put(self, item: CachedToolSchema) -> None:
        self._items[item.tool_id] = item

    def get(self, tool_id: str) -> CachedToolSchema | None:
        return self._items.get(tool_id)

    def get_by_name(self, tool_name: str) -> CachedToolSchema | None:
        for item in self._items.values():
            if item.tool_name == tool_name:
                return item
        return None

    def values(self) -> list[CachedToolSchema]:
        return list(self._items.values())

    def clear(self) -> None:
        self._items.clear()

    def __len__(self) -> int:
        return len(self._items)


@dataclass
class ToolCatalog:
    """单个连接器工具目录快照。"""

    provider: str
    connector_id: str
    tools_hash: str
    entries: list[ToolCatalogEntry]
    fetched_at: float
    connection_status: str = "connected"

    def by_tool_id(self, tool_id: str) -> ToolCatalogEntry | None:
        for entry in self.entries:
            if entry.tool_id == tool_id:
                return entry
        return None

    def by_tool_name(self, tool_name: str) -> ToolCatalogEntry | None:
        for entry in self.entries:
            if entry.tool_name == tool_name:
                return entry
        return None


def build_tool_identity(
    *, provider: str, connector_id: str, raw_name: str
) -> tuple[str, str]:
    """返回 (tool_id, tool_name)；命名沿用点分模型可见名称。"""
    if provider == "wecom":
        return f"wecom:{raw_name}", f"wecom.{raw_name}"
    if provider == "mcp":
        return f"mcp:{connector_id}:{raw_name}", f"{connector_id}.{raw_name}"
    return f"{provider}:{connector_id}:{raw_name}", f"{connector_id}.{raw_name}"


def build_catalog_and_schema(
    *,
    provider: str,
    connector_id: str,
    tenant_id: str,
    fingerprint: str,
    tools: list[ConnectorTool],
    fetched_at: float,
    connection_status: str = "connected",
    read_only_resolver: Any | None = None,
    requires_confirmation_resolver: Any | None = None,
) -> tuple[ToolCatalog, SchemaCache]:
    """从连接器 tools/list 结果构建 Tool Catalog + Schema Cache。"""
    del tenant_id  # 租户隔离由调用方缓存键负责，目录条目不保存租户标识
    tools_hash = tools_fingerprint(tools)
    entries: list[ToolCatalogEntry] = []
    schemas = SchemaCache()
    for tool in tools:
        tool_id, tool_name = build_tool_identity(
            provider=provider, connector_id=connector_id, raw_name=tool.name,
        )
        description = tool.description or ""
        parameters = tool.input_schema or {}
        chars = estimate_chars(tool_name, description, parameters)
        tokens = estimate_tokens(chars)
        if read_only_resolver is not None:
            read_only = bool(read_only_resolver(tool))
        else:
            read_only = bool(is_read_only_tool(tool.name))
        if requires_confirmation_resolver is not None:
            requires_confirmation = bool(requires_confirmation_resolver(tool))
        else:
            requires_confirmation = not read_only
        if provider == "wecom":
            permission_requirements: dict[str, Any] = {
                "channel": "wecom",
                "connector_enabled": True,
                "write_confirmation": not read_only,
            }
            execution_target = {"type": "wecom_mcp", "connector": "wecom"}
        else:
            permission_requirements = {
                "connector_enabled": True,
                "allowlist_required_in_allowlist_mode": True,
                "read_only_whitelist": True,
            }
            execution_target = {
                "type": "mcp",
                "server": connector_id,
                "transport": "mcp",
            }
        entries.append(
            ToolCatalogEntry(
                tool_id=tool_id,
                tool_name=tool_name,
                raw_name=tool.name,
                description=description,
                provider=provider,
                connector_id=connector_id,
                tool_category=infer_tool_category(tool_name, description),
                capability=infer_capability(provider, tool_name, description),
                input_schema_version=schema_version(
                    fingerprint, tools_hash, tool_name,
                ),
                permission_requirements=permission_requirements,
                execution_target=execution_target,
                connection_status=connection_status,
                enabled_status=True,
                injection_mode="on_demand",
                read_only=read_only,
                requires_confirmation=requires_confirmation,
                aliases=[],
                schema_chars=chars,
                schema_tokens_est=tokens,
            )
        )
        schemas.put(
            CachedToolSchema(
                tool_id=tool_id,
                tool_name=tool_name,
                version=schema_version(fingerprint, tools_hash, tool_name),
                tool=ConnectorTool(
                    name=tool.name,
                    description=description,
                    input_schema=dict(parameters),
                ),
                chars=chars,
                tokens_est=tokens,
            )
        )
    catalog = ToolCatalog(
        provider=provider,
        connector_id=connector_id,
        tools_hash=tools_hash,
        entries=entries,
        fetched_at=fetched_at,
        connection_status=connection_status,
    )
    return catalog, schemas
