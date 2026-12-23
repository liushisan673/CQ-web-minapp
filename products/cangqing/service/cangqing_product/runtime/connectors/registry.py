"""统一 Tool Registry（docs/88 §5.1，P0-C1 基础层）。

- 内部工具（内置/项目/技能/Web）与外部工具（企微/通用 MCP）统一登记稳定元数据；
- 内部工具为进程级只读元数据；外部工具按 ``tenant_id`` 隔离并由
  ``ConnectorRuntimeManager`` 在目录刷新/失效时同步；
- Registry 只保存稳定元数据，不保存授权结果、不保存完整 Schema（Schema 在
  Schema Cache），每次发现/加载/调用仍需实时权限校验（P0-C2 接入策略）。
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass, field
from typing import Any, Iterable

from cangqing_product.runtime.connectors.base import READ_VERBS
from cangqing_product.runtime.connectors.catalog import (
    ToolCatalog,
    infer_capability,
    infer_tool_category,
)

_CONFIRM_HINTS = ("confirm", "ask", "approve", "submit")


@dataclass
class ToolMetadata:
    tool_id: str
    tool_name: str
    description: str
    provider: str
    connector_id: str
    tool_category: str
    capability: str
    input_schema_version: str
    permission_requirements: dict[str, Any] = field(default_factory=dict)
    execution_target: dict[str, Any] = field(default_factory=dict)
    connection_status: str = "connected"
    enabled_status: bool = True
    injection_mode: str = "always"
    read_only: bool = True
    requires_confirmation: bool = False
    aliases: list[str] = field(default_factory=list)


def _internal_read_only(name: str) -> bool:
    tokens = [
        token for token in name.lower().replace("-", "_").replace(".", "_").split("_") if token
    ]
    if any(token in _CONFIRM_HINTS for token in tokens):
        return False
    return any(token in READ_VERBS for token in tokens)


def _internal_requires_confirmation(name: str) -> bool:
    tokens = [
        token for token in name.lower().replace("-", "_").replace(".", "_").split("_") if token
    ]
    return any(token in _CONFIRM_HINTS for token in tokens)


def metadata_from_catalog_entry(entry: Any) -> ToolMetadata:
    """ToolCatalogEntry → ToolMetadata（Registry 外部元数据统一形态）。"""
    return ToolMetadata(
        tool_id=entry.tool_id,
        tool_name=entry.tool_name,
        description=entry.description,
        provider=entry.provider,
        connector_id=entry.connector_id,
        tool_category=entry.tool_category,
        capability=entry.capability,
        input_schema_version=entry.input_schema_version,
        permission_requirements=dict(entry.permission_requirements or {}),
        execution_target=dict(entry.execution_target or {}),
        connection_status=entry.connection_status,
        enabled_status=entry.enabled_status,
        injection_mode=entry.injection_mode,
        read_only=entry.read_only,
        requires_confirmation=entry.requires_confirmation,
        aliases=list(entry.aliases or []),
    )


class ToolRegistry:
    """进程内统一工具元数据注册中心（线程安全，缓存非权限权威）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._internal: dict[str, ToolMetadata] = {}
        # key: (tenant_id, provider, connector_id) -> {tool_id: ToolMetadata}
        self._external: dict[tuple[str, str, str], dict[str, ToolMetadata]] = {}

    # ------------------------------------------------------------ 内部工具
    def sync_internal_specs(self, specs: Iterable[Any]) -> int:
        count = 0
        with self._lock:
            for spec in specs:
                name = str(getattr(spec, "name", "") or "").strip()
                if not name:
                    continue
                description = str(getattr(spec, "description", "") or "")
                parameters = getattr(spec, "parameters", None) or {}
                version_raw = json.dumps(
                    parameters, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                )
                version = hashlib.sha256(version_raw.encode("utf-8")).hexdigest()[:16]
                read_only = _internal_read_only(name)
                requires_confirmation = _internal_requires_confirmation(name)
                self._internal[f"internal:{name}"] = ToolMetadata(
                    tool_id=f"internal:{name}",
                    tool_name=name,
                    description=description,
                    provider="internal",
                    connector_id="internal",
                    tool_category=infer_tool_category(name, description),
                    capability=infer_capability("internal", name, description),
                    input_schema_version=version,
                    permission_requirements={"builtin": True},
                    execution_target={"type": "internal", "handler": name},
                    connection_status="connected",
                    enabled_status=True,
                    injection_mode="always",
                    read_only=read_only,
                    requires_confirmation=requires_confirmation,
                    aliases=[],
                )
                count += 1
        return count

    # ------------------------------------------------------------ 外部工具
    def replace_connector_tools(
        self, tenant_id: str, catalog: ToolCatalog,
    ) -> int:
        key = (str(tenant_id or "default"), catalog.provider, catalog.connector_id)
        items: dict[str, ToolMetadata] = {}
        for entry in catalog.entries:
            items[entry.tool_id] = ToolMetadata(
                tool_id=entry.tool_id,
                tool_name=entry.tool_name,
                description=entry.description,
                provider=entry.provider,
                connector_id=entry.connector_id,
                tool_category=entry.tool_category,
                capability=entry.capability,
                input_schema_version=entry.input_schema_version,
                permission_requirements=dict(entry.permission_requirements),
                execution_target=dict(entry.execution_target),
                connection_status=entry.connection_status,
                enabled_status=entry.enabled_status,
                injection_mode=entry.injection_mode,
                read_only=entry.read_only,
                requires_confirmation=entry.requires_confirmation,
                aliases=list(entry.aliases),
            )
        with self._lock:
            if items:
                self._external[key] = items
            else:
                self._external.pop(key, None)
        return len(items)

    def remove_connector_tools(
        self, tenant_id: str, provider: str, connector_id: str,
    ) -> None:
        key = (str(tenant_id or "default"), str(provider), str(connector_id))
        with self._lock:
            self._external.pop(key, None)

    def clear_external(self, tenant_id: str | None = None) -> None:
        with self._lock:
            if tenant_id is None:
                self._external.clear()
                return
            tenant = str(tenant_id)
            for key in [k for k in self._external if k[0] == tenant]:
                self._external.pop(key, None)

    # ------------------------------------------------------------ 查询
    def get(self, tool_id: str, *, tenant_id: str | None = None) -> ToolMetadata | None:
        with self._lock:
            found = self._internal.get(str(tool_id))
            if found is not None:
                return found
            tenant = str(tenant_id or "default")
            for key, items in self._external.items():
                if key[0] != tenant:
                    continue
                if tool_id in items:
                    return items[tool_id]
            return None

    def list(
        self, *, tenant_id: str | None = None, provider: str | None = None,
    ) -> list[ToolMetadata]:
        with self._lock:
            out: list[ToolMetadata] = []
            if provider in (None, "internal"):
                out.extend(self._internal.values())
            if provider == "internal":
                return out
            tenant = str(tenant_id or "default")
            for key, items in self._external.items():
                if key[0] != tenant:
                    continue
                if provider is not None and key[1] != provider:
                    continue
                out.extend(items.values())
            return out

    def clear(self) -> None:
        with self._lock:
            self._internal.clear()
            self._external.clear()


_REGISTRY = ToolRegistry()


def get_tool_registry() -> ToolRegistry:
    return _REGISTRY


def reset_tool_registry() -> None:
    global _REGISTRY
    _REGISTRY = ToolRegistry()
