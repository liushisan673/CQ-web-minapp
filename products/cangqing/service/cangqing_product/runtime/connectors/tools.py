"""把场景包连接器声明装配成内核工具（M2 / P0-C1）。

约定：``tools.allowed`` 里的 ``<server>.<tool>`` 对应 MCP server 的工具 ``tool``。
例：``crm.search_customers`` + ``connectors: [{server: crm}]`` → MCP ``search_customers``。

P0-C1 变更：
- 连接器由进程内 ``ConnectorRuntimeManager`` 常驻管理（单飞启动、目录/Schema 缓存、
  调用复用同一常驻连接），不再每轮探活起新进程、每次调用起新进程；
- ``CQ_CONNECTOR_RESIDENT_ENABLED=0`` 可回退到经验证的旧路径（每轮 probe + 每次调用
  新建临时连接），回退路径仍执行只读白名单、ACL 校验与配额；
- 只读白名单不通过的写工具不暴露给模型；
- 调用前后仍经 ``ConnectorAclRuntime`` 可插拔 ACL（默认空实现，不改语义）；
- 连接器未配置（env 无声明的 server）或启动失败时跳过，不阻塞其他工具。
"""

from __future__ import annotations

import time
from typing import Any

from cangqing_product.runtime.connectors.acl import (
    CONNECTOR_DENIED_RESULT,
    ConnectorAclRuntime,
)
from cangqing_product.runtime.connectors.base import ConnectorRegistry, is_read_only_tool
from cangqing_product.runtime.connectors.catalog import build_catalog_and_schema
from cangqing_product.runtime.connectors.manager import (
    get_connector_runtime_manager,
    make_mcp_target,
    resident_enabled,
)
from cangqing_product.runtime.connectors.mcp import McpConnector
from cangqing_product.runtime.kernel.llm.base import ToolCall, ToolSpec
from cangqing_product.runtime.observability.metrics import (
    mono_now_ms,
    record_connector_start,
    record_tool_schema_fetch,
)
from cangqing_product.runtime.pack.models import ConnectorDecl
from cangqing_product.runtime.storage.tenant import normalize_tenant_id

ToolFn = Any

_GENERIC_SCHEMA = {
    "type": "object",
    "properties": {},
    "additionalProperties": True,
    "description": "参数结构由连接器 MCP server 定义",
}


def _as_connector_tools(tools: list[Any]) -> dict[str, Any]:
    return {
        str(getattr(tool, "name", "") or ""): tool
        for tool in tools or []
        if str(getattr(tool, "name", "") or "")
    }


def make_mcp_tool_callable(
    *,
    server: str,
    tool_name: str,
    acl: ConnectorAclRuntime | None,
    target: Any,
    manager: Any,
) -> ToolFn:
    async def _call(tc: ToolCall) -> Any:
        ctx = (
            acl.context(server, tool_name, dict(tc.args or {}))
            if acl is not None
            else None
        )
        args = dict(tc.args or {})
        if ctx is not None:
            decision = await acl.before_call(ctx)  # type: ignore[union-attr]
            if decision.denied:
                denied = dict(CONNECTOR_DENIED_RESULT)
                if decision.reason:
                    denied["detail"] = decision.reason
                return denied
            if decision.arguments is not None:
                args = decision.arguments
                ctx.arguments = args
        lease = await manager.acquire(target)
        failed = False
        try:
            result = await lease.connector.call_tool(tool_name, args)
        except Exception:
            failed = True
            raise
        finally:
            await manager.release(lease, failed=failed)
        if ctx is not None:
            result = await acl.after_call(ctx, result)  # type: ignore[union-attr]
        return result

    return _call


async def materialize_mcp_tool(
    *,
    server: str,
    tool_name: str,
    config: Any,
    acl: ConnectorAclRuntime | None,
    tenant_id: str,
    manager: Any,
) -> tuple[ToolSpec, ToolFn] | None:
    """按需从常驻 Manager 的 Schema Cache 取单个 MCP 工具定义并构造调用闭包。

    仅对只读白名单内工具生效；正常路径命中 Schema Cache 时不重复 tools/list。
    """
    if not is_read_only_tool(tool_name):
        return None
    target = make_mcp_target(tenant_id, config)
    tools = await manager.catalog_tools(target)
    tools_by_name = _as_connector_tools(tools)
    tool = tools_by_name.get(tool_name)
    if tool is None:
        return None
    spec = ToolSpec(
        name=f"{server}.{tool_name}",
        description=(
            getattr(tool, "description", "")
            or f"{server} 连接器只读工具 {tool_name}"
        ),
        parameters=getattr(tool, "input_schema", None) or dict(_GENERIC_SCHEMA),
    )
    fn = make_mcp_tool_callable(
        server=server,
        tool_name=tool_name,
        acl=acl,
        target=target,
        manager=manager,
    )
    return spec, fn


async def build_connector_tools(
    connectors: list[ConnectorDecl],
    allowed: list[str],
    registry: ConnectorRegistry | None = None,
    acl: ConnectorAclRuntime | None = None,
    *,
    tenant_id: str | None = None,
    manager: Any | None = None,
) -> tuple[list[ToolSpec], dict[str, ToolFn]]:
    registry = registry or ConnectorRegistry()
    tenant = normalize_tenant_id(tenant_id) if tenant_id else "default"
    use_resident = resident_enabled()
    runtime_manager = manager or (get_connector_runtime_manager() if use_resident else None)
    specs: list[ToolSpec] = []
    fns: dict[str, ToolFn] = {}
    for decl in connectors:
        server = decl.server
        prefix = f"{server}."
        matching_allowed = [name for name in allowed if name.startswith(prefix)]
        if not matching_allowed:
            # 场景包未允许该 server 的任何工具：不启动/不探活连接器
            continue
        if not registry.configured(server):
            continue
        config = registry.config(server)
        if config is None:
            continue

        if use_resident and runtime_manager is not None:
            target = make_mcp_target(tenant, config)
            try:
                tools = await runtime_manager.catalog_tools(target)
            except Exception:  # noqa: BLE001 - 单个连接器不可用不影响内置工具
                continue
            tools_by_name = _as_connector_tools(tools)
            for full_name in matching_allowed:
                tool_name = full_name[len(prefix) :]
                tool = tools_by_name.get(tool_name)
                if tool is None or not is_read_only_tool(tool_name):
                    continue
                specs.append(
                    ToolSpec(
                        name=full_name,
                        description=(
                            getattr(tool, "description", "")
                            or f"{server} 连接器只读工具 {tool_name}"
                        ),
                        parameters=getattr(tool, "input_schema", None)
                        or dict(_GENERIC_SCHEMA),
                    )
                )

                async def _call(
                    tc: ToolCall,
                    _tool: str = tool_name,
                    _server: str = server,
                    _acl: ConnectorAclRuntime | None = acl,
                    _target: Any = target,
                    _mgr: Any = runtime_manager,
                ) -> Any:
                    ctx = (
                        _acl.context(_server, _tool, dict(tc.args or {}))
                        if _acl is not None
                        else None
                    )
                    args = dict(tc.args or {})
                    if ctx is not None:
                        decision = await _acl.before_call(ctx)
                        if decision.denied:
                            denied = dict(CONNECTOR_DENIED_RESULT)
                            if decision.reason:
                                denied["detail"] = decision.reason
                            return denied
                        if decision.arguments is not None:
                            args = decision.arguments
                            ctx.arguments = args
                    lease = await _mgr.acquire(_target)
                    failed = False
                    try:
                        result = await lease.connector.call_tool(_tool, args)
                    except Exception:
                        failed = True
                        raise
                    finally:
                        await _mgr.release(lease, failed=failed)
                    if ctx is not None:
                        result = await _acl.after_call(ctx, result)
                    return result

                fns[full_name] = _call
            continue

        # 回退路径（CQ_CONNECTOR_RESIDENT_ENABLED=0）：保持经验证的旧行为
        probe = McpConnector(config)
        started = mono_now_ms()
        try:
            schema_started = mono_now_ms()
            tools = await probe.list_tools()
            record_tool_schema_fetch(mono_now_ms() - schema_started)
        except Exception:  # noqa: BLE001 - 单个连接器不可用不影响内置工具
            record_connector_start(mono_now_ms() - started, success=False)
            await probe.close()
            continue
        finally:
            await probe.close()
        record_connector_start(mono_now_ms() - started, success=True)
        try:
            from cangqing_product.runtime.connectors.registry import get_tool_registry

            catalog, _ = build_catalog_and_schema(
                provider="mcp",
                connector_id=server,
                tenant_id=tenant,
                fingerprint=str(getattr(decl, "type", "mcp") or "mcp"),
                tools=list(tools),
                fetched_at=time.monotonic(),
                connection_status="connected",
            )
            get_tool_registry().replace_connector_tools(tenant, catalog)
        except Exception:  # noqa: BLE001 - 元数据同步失败不影响工具装配
            pass
        tools_by_name = _as_connector_tools(tools)
        for full_name in matching_allowed:
            tool_name = full_name[len(prefix) :]
            tool = tools_by_name.get(tool_name)
            if tool is None or not is_read_only_tool(tool_name):
                continue
            specs.append(
                ToolSpec(
                    name=full_name,
                    description=(
                        getattr(tool, "description", "")
                        or f"{server} 连接器只读工具 {tool_name}"
                    ),
                    parameters=getattr(tool, "input_schema", None)
                    or dict(_GENERIC_SCHEMA),
                )
            )

            async def _call_legacy(
                tc: ToolCall,
                _cfg=config,
                _tool=tool_name,
                _server=server,
                _acl=acl,
            ) -> Any:
                connector = McpConnector(_cfg)
                ctx = (
                    _acl.context(_server, _tool, dict(tc.args or {}))
                    if _acl is not None
                    else None
                )
                args = dict(tc.args or {})
                try:
                    if ctx is not None:
                        decision = await _acl.before_call(ctx)
                        if decision.denied:
                            denied = dict(CONNECTOR_DENIED_RESULT)
                            if decision.reason:
                                denied["detail"] = decision.reason
                            return denied
                        if decision.arguments is not None:
                            args = decision.arguments
                            ctx.arguments = args
                    result = await connector.call_tool(_tool, args)
                    if ctx is not None:
                        result = await _acl.after_call(ctx, result)
                    return result
                finally:
                    await connector.close()

            fns[full_name] = _call_legacy
    return specs, fns
