"""P0-C1：Tool Registry / Catalog / Schema Cache / ConnectorRuntimeManager 验收。"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from cangqing_product.runtime.connectors.base import (
    ConnectorBusyError,
    ConnectorCapacityError,
    ConnectorConfig,
    ConnectorTool,
    ConnectorUnavailableError,
)
from cangqing_product.runtime.connectors.catalog import estimate_tokens, tools_fingerprint
from cangqing_product.runtime.connectors.manager import (
    ConnectorRuntimeManager,
    ConnectorTarget,
    connector_config_fingerprint,
    reset_connector_runtime_manager,
)
from cangqing_product.runtime.connectors.registry import (
    ToolRegistry,
    get_tool_registry,
    reset_tool_registry,
)
from cangqing_product.runtime.pack.models import ConnectorDecl

SERVICE_ROOT = Path(__file__).resolve().parents[1]
MCP_FIXTURE = SERVICE_ROOT / "tests_legacy" / "fixtures" / "mcp_crm_server.py"


@pytest.fixture(autouse=True)
def _clean_process_singletons():
    reset_connector_runtime_manager()
    reset_tool_registry()
    yield
    reset_connector_runtime_manager()
    reset_tool_registry()


def _tools() -> list[ConnectorTool]:
    return [
        ConnectorTool(
            name="search_customers",
            description="按名称搜索客户（只读）",
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        ),
        ConnectorTool(
            name="delete_customer",
            description="删除客户（写操作）",
            input_schema={
                "type": "object",
                "properties": {"customer_id": {"type": "string"}},
                "required": ["customer_id"],
            },
        ),
    ]


class FakeConnector:
    def __init__(
        self,
        tools: list[ConnectorTool] | None = None,
        *,
        fail_times: int = 0,
        delay: float = 0.0,
        gate: asyncio.Event | None = None,
    ) -> None:
        self.tools = list(tools if tools is not None else _tools())
        self.fail_times = fail_times
        self.delay = delay
        self.gate = gate
        self.alive = True
        self.closed = False
        self.list_calls = 0
        self.call_calls: list[tuple[str, dict[str, Any]]] = []
        self.on_list_started = asyncio.Event()

    async def list_tools(self) -> list[ConnectorTool]:
        self.list_calls += 1
        self.on_list_started.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("fake start failure")
        return list(self.tools)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        self.call_calls.append((name, arguments))
        return {"tool": name, "args": arguments}

    def is_alive(self) -> bool:
        return self.alive and not self.closed

    async def close(self) -> None:
        self.closed = True

    def force_close_sync(self) -> None:
        self.closed = True


def _target(
    *,
    tenant: str = "default",
    provider: str = "mcp",
    connector_id: str = "crm",
    fingerprint: str = "fp-1",
    created: list[Any] | None = None,
    connector_factory: Any | None = None,
    **kwargs: Any,
) -> ConnectorTarget:
    def _factory() -> FakeConnector:
        connector = connector_factory() if connector_factory else FakeConnector(**kwargs)
        if created is not None:
            created.append(connector)
        return connector

    return ConnectorTarget(
        tenant_id=tenant,
        provider=provider,
        connector_id=connector_id,
        fingerprint=fingerprint,
        factory=_factory,
    )


# ---------------------------------------------------------------- Registry/缓存
def test_registry_registers_internal_and_external_metadata():
    from cangqing_product.runtime.kernel.llm.base import ToolSpec

    registry = ToolRegistry()
    registry.sync_internal_specs(
        [
            ToolSpec(name="kb.search", description="检索知识库", parameters={"type": "object"}),
            ToolSpec(name="contract.confirm", description="确认合同", parameters={"type": "object"}),
        ]
    )
    internal = registry.get("internal:kb.search")
    assert internal is not None
    assert internal.provider == "internal"
    assert internal.injection_mode == "always"
    assert internal.read_only is True
    assert internal.requires_confirmation is False
    confirm = registry.get("internal:contract.confirm")
    assert confirm is not None and confirm.requires_confirmation is True
    assert confirm.read_only is False


async def test_catalog_schema_cache_and_registry_sync(monkeypatch):
    created: list[FakeConnector] = []
    manager = ConnectorRuntimeManager()
    target = _target(created=created)
    monkeypatch.setenv("CQ_CONNECTOR_CATALOG_TTL_SECONDS", "300")

    tools1 = await manager.catalog_tools(target)
    tools2 = await manager.catalog_tools(target)
    assert [t.name for t in tools1] == ["search_customers", "delete_customer"]
    assert [t.name for t in tools2] == [t.name for t in tools1]
    connector = created[0]
    assert connector.list_calls == 1  # 目录/Schema 命中缓存，不重复 tools/list
    stats = manager.stats()
    assert stats["resident_count"] == 1
    assert stats["counters"]["starts"] == 1

    # Registry 登记外部工具元数据（可信只读判定：写工具标 read_only=False）
    registry = get_tool_registry()
    meta = registry.get("mcp:crm:search_customers", tenant_id="default")
    assert meta is not None
    assert meta.tool_name == "crm.search_customers"
    assert meta.provider == "mcp"
    assert meta.injection_mode == "on_demand"
    assert meta.read_only is True
    write_meta = registry.get("mcp:crm:delete_customer", tenant_id="default")
    assert write_meta is not None and write_meta.read_only is False

    entry = manager._entries[target.key]  # 白盒校验 Catalog / Schema Cache 边界
    assert entry.catalog is not None
    assert entry.schemas is not None
    schema_entry = entry.schemas.get_by_name("crm.search_customers")
    assert schema_entry is not None
    assert schema_entry.chars > 0
    assert schema_entry.tokens_est == estimate_tokens(schema_entry.chars)
    assert entry.catalog.by_tool_id("mcp:crm:delete_customer") is not None
    assert entry.tools_hash == tools_fingerprint(_tools())

    # 工具列表变化 → 刷新后目录/哈希/元数据同步更新
    connector.tools = [
        ConnectorTool(
            name="search_customers",
            description="按名称搜索客户 v2（只读）",
            input_schema={"type": "object", "properties": {"q": {"type": "string"}}},
        )
    ]
    refreshed = await manager.catalog_tools(target, refresh=True)
    assert [t.name for t in refreshed] == ["search_customers"]
    assert refreshed[0].description.endswith("v2（只读）")
    assert counter_value(manager, "schema_refreshes") == 1
    assert counter_value(manager, "schema_changes") == 1
    assert registry.get("mcp:crm:delete_customer", tenant_id="default") is None
    updated = registry.get("mcp:crm:search_customers", tenant_id="default")
    assert updated is not None and "v2" in updated.description

    # TTL 到期自动刷新（不再起新进程，只重发 tools/list）
    monkeypatch.setenv("CQ_CONNECTOR_CATALOG_TTL_SECONDS", "0")
    await manager.catalog_tools(target)
    assert connector.list_calls == 3
    assert len(created) == 1

    # 主动失效：清理连接、目录缓存与 Registry 元数据
    count = await manager.invalidate(tenant_id="default", provider="mcp", connector_id="crm")
    assert count == 1
    assert connector.closed is True
    assert registry.get("mcp:crm:search_customers", tenant_id="default") is None
    assert manager.resident_count() == 0


def counter_value(manager: ConnectorRuntimeManager, name: str) -> int:
    return int(manager.stats()["counters"].get(name, 0))


# ---------------------------------------------------------------- 生命周期/治理
async def test_single_flight_and_concurrent_calls_share_resident_connector():
    created: list[FakeConnector] = []
    manager = ConnectorRuntimeManager()
    target = _target(created=created)
    tools = await asyncio.gather(
        *[manager.catalog_tools(target) for _ in range(4)]
    )
    assert all([t.name for t in result] == ["search_customers", "delete_customer"] for result in tools)
    assert len(created) == 1
    assert created[0].list_calls == 1

    # 并发调用复用同一常驻连接（引用计数归零后仍常驻，不关闭）
    async def _call(index: int) -> Any:
        lease = await manager.acquire(target)
        try:
            return await lease.connector.call_tool("search_customers", {"i": index})
        finally:
            await manager.release(lease)

    results = await asyncio.gather(*[_call(i) for i in range(5)])
    assert [r["args"]["i"] for r in results] == [0, 1, 2, 3, 4]
    assert len(created[0].call_calls) == 5
    assert created[0].closed is False
    assert manager.stats()["active_refs"] == 0


async def test_start_concurrency_limit_rejects_busy_start(monkeypatch):
    monkeypatch.setenv("CQ_CONNECTOR_START_CONCURRENCY", "1")
    monkeypatch.setenv("CQ_CONNECTOR_START_WAIT_SECONDS", "0.05")
    manager = ConnectorRuntimeManager()
    gate = asyncio.Event()
    created_a: list[FakeConnector] = []
    target_a = _target(connector_id="slow", fingerprint="fp-a", created=created_a, gate=gate)
    target_b = _target(connector_id="other", fingerprint="fp-b", created=[])

    task_a = asyncio.create_task(manager.acquire(target_a))
    await created_a[0].on_list_started.wait() if created_a else await asyncio.sleep(0)
    # 等待工厂创建并进入 list_tools（阻塞在 gate）
    for _ in range(50):
        if created_a and created_a[0].on_list_started.is_set():
            break
        await asyncio.sleep(0.01)
    with pytest.raises(ConnectorBusyError):
        await manager.acquire(target_b)
    gate.set()
    lease_a = await task_a
    await manager.release(lease_a)
    await manager.shutdown()


async def test_per_tenant_resident_budget_evicts_lru_and_rejects_when_active(monkeypatch):
    monkeypatch.setenv("CQ_CONNECTOR_MAX_RESIDENT_PER_TENANT", "1")
    manager = ConnectorRuntimeManager()
    created_a: list[FakeConnector] = []
    created_b: list[FakeConnector] = []
    created_c: list[FakeConnector] = []
    target_a = _target(connector_id="crm", fingerprint="fp-a", created=created_a)
    target_b = _target(connector_id="erp", fingerprint="fp-b", created=created_b)
    target_c = _target(connector_id="crm2", fingerprint="fp-c", created=created_c)

    await manager.catalog_tools(target_a)
    await manager.catalog_tools(target_b)
    assert created_a[0].closed is True  # 无可活跃引用：按最久未用(预算)回收
    assert created_b[0].closed is False
    assert counter_value(manager, "budget_evictions") == 1
    assert manager.resident_count() == 1

    # 持有 B 活跃引用时启动 C：无可回收对象 → 资源不足拒绝且不影响 B
    lease_b = await manager.acquire(target_b)
    with pytest.raises(ConnectorCapacityError):
        await manager.acquire(target_c)
    assert created_b[0].closed is False
    assert created_c == []
    assert manager.resident_count() == 1
    await manager.release(lease_b)
    await manager.shutdown()


async def test_idle_ttl_reclaim_respects_active_refs(monkeypatch):
    monkeypatch.setenv("CQ_CONNECTOR_IDLE_TTL_SECONDS", "0")
    monkeypatch.setenv("CQ_CONNECTOR_MAX_RESIDENT_PER_TENANT", "8")
    manager = ConnectorRuntimeManager()
    created: list[FakeConnector] = []
    target = _target(created=created, fingerprint="fp-idle")
    lease = await manager.acquire(target)
    assert manager.resident_count() == 1

    # 有活跃引用时禁止回收
    assert await manager.reclaim_idle() == []
    assert created[0].closed is False
    assert manager.resident_count() == 1

    await manager.release(lease)
    reclaimed = await manager.reclaim_idle()
    assert reclaimed == [("default", "mcp", "crm")]
    assert created[0].closed is True
    assert manager.resident_count() == 0
    assert counter_value(manager, "idle_reclaims") == 1
    assert get_tool_registry().get("mcp:crm:search_customers", tenant_id="default") is None
    await manager.shutdown()


async def test_fingerprint_change_rebuilds_and_defers_close_of_active_lease():
    manager = ConnectorRuntimeManager()
    created1: list[FakeConnector] = []
    created2: list[FakeConnector] = []
    target1 = _target(created=created1, fingerprint="fp-1")
    target2 = _target(created=created2, fingerprint="fp-2")

    lease1 = await manager.acquire(target1)
    old = created1[0]
    lease2 = await manager.acquire(target2)
    # 指纹变化：先建新连接并用新配置，旧连接仍被在途租约持有 → 不提前关闭
    assert len(created2) == 1 and created2[0] is not old
    assert created1[0].closed is False
    assert manager.connected_connector("default", "mcp", "crm") is created2[0]
    await manager.release(lease1)
    assert created1[0].closed is True
    await manager.release(lease2)
    assert created2[0].closed is False
    await manager.shutdown()
    assert created2[0].closed is True


async def test_failure_backoff_cooldown_and_recovery(monkeypatch):
    monkeypatch.setenv("CQ_CONNECTOR_RETRY_BACKOFF_SECONDS", "0.05")
    monkeypatch.setenv("CQ_CONNECTOR_RETRY_BACKOFF_MAX_SECONDS", "1")
    manager = ConnectorRuntimeManager()
    created: list[FakeConnector] = []

    calls = {"n": 0}

    def _factory() -> FakeConnector:
        calls["n"] += 1
        connector = FakeConnector(fail_times=1 if calls["n"] == 1 else 0)
        created.append(connector)
        return connector

    target = _target(connector_factory=_factory, fingerprint="fp-fail")
    with pytest.raises(ConnectorUnavailableError):
        await manager.acquire(target)
    assert calls["n"] == 1
    assert created[0].closed is True
    # 冷却期内快速失败，不重复拉起
    with pytest.raises(ConnectorUnavailableError) as excinfo:
        await manager.acquire(target)
    assert "冷却中" in str(excinfo.value)
    assert calls["n"] == 1
    assert counter_value(manager, "start_failures") == 1

    await asyncio.sleep(0.08)
    lease = await manager.acquire(target)
    assert calls["n"] == 2
    assert lease.entry.failure_count == 0
    await manager.release(lease)
    await manager.shutdown()

    # 退避指数增长与上限
    monkeypatch.setenv("CQ_CONNECTOR_RETRY_BACKOFF_SECONDS", "2")
    monkeypatch.setenv("CQ_CONNECTOR_RETRY_BACKOFF_MAX_SECONDS", "5")
    assert ConnectorRuntimeManager._retry_backoff_seconds(1) == 2.0
    assert ConnectorRuntimeManager._retry_backoff_seconds(2) == 4.0
    assert ConnectorRuntimeManager._retry_backoff_seconds(3) == 5.0


async def test_abnormal_exit_detected_and_recovered(monkeypatch):
    monkeypatch.setenv("CQ_CONNECTOR_RETRY_BACKOFF_SECONDS", "0")
    manager = ConnectorRuntimeManager()
    created: list[FakeConnector] = []
    target = _target(created=created, fingerprint="fp-dead")
    lease = await manager.acquire(target)
    await manager.release(lease)
    connector = created[0]
    connector.alive = False

    unhealthy = await manager.health_check_all()
    assert unhealthy == [("default", "mcp", "crm")]
    assert connector.closed is True
    assert manager.resident_count() == 0
    entry = manager.stats()["entries"][0]
    assert entry["status"] == "disconnected"
    assert entry["failure_count"] == 1
    assert get_tool_registry().get("mcp:crm:search_customers", tenant_id="default") is None

    lease2 = await manager.acquire(target)
    assert len(created) == 2 and created[1].closed is False
    await manager.release(lease2)
    await manager.shutdown()
    assert created[1].closed is True


async def test_prewarm_and_shutdown_cleanup(monkeypatch):
    manager = ConnectorRuntimeManager()
    created: list[FakeConnector] = []
    targets = [
        _target(connector_id="crm", fingerprint="fp-1", created=created),
        _target(connector_id="erp", fingerprint="fp-2", created=created),
    ]
    results = await manager.prewarm_targets(targets)
    assert [item["ok"] for item in results] == [True, True]
    assert manager.resident_count() == 2
    assert all(not item.closed for item in created)
    await manager.shutdown()
    assert all(item.closed for item in created)
    assert manager.resident_count() == 0
    assert manager.stats()["entries"] == []


# ---------------------------------------------------------------- 并发/IPC
class _SerialEchoTransport:
    """模拟 stdio JSON-RPC：若两个请求未串行则写操作重叠。"""

    def __init__(self) -> None:
        self._lines: asyncio.Queue[bytes] = asyncio.Queue()
        self.active_writes = 0
        self.overlap = False

    async def write(self, data: bytes) -> None:
        payload = json.loads(data.decode("utf-8"))
        if self.active_writes > 0:
            self.overlap = True
        self.active_writes += 1

        async def _reply() -> None:
            await asyncio.sleep(0.02)
            self.active_writes -= 1
            response = {
                "jsonrpc": "2.0",
                "id": payload.get("id"),
                "result": {"x": (payload.get("params") or {}).get("x")},
            }
            await self._lines.put(
                (json.dumps(response) + "\n").encode("utf-8")
            )

        asyncio.create_task(_reply())

    async def readline(self) -> bytes:
        return await self._lines.get()

    async def close(self) -> None:
        pass

    def alive(self) -> bool:
        return True

    def stderr_tail(self) -> bytes:
        return b""


async def test_mcp_connector_serializes_concurrent_requests(monkeypatch):
    from cangqing_product.runtime.connectors.mcp import McpConnector

    connector = McpConnector(ConnectorConfig(name="echo", timeout=2))
    transport = _SerialEchoTransport()
    connector._transport = transport  # type: ignore[assignment]
    results = await asyncio.gather(
        connector._request("tools/call", {"x": 1}),
        connector._request("tools/call", {"x": 2}),
    )
    assert results == [{"x": 1}, {"x": 2}]
    assert transport.overlap is False


# ---------------------------------------------------------------- 通用 MCP 集成
async def test_build_connector_tools_reuses_resident_process_and_skips_unused_decl(monkeypatch):
    from cangqing_product.runtime.connectors import ConnectorRegistry, McpConnector
    from cangqing_product.runtime.connectors.mcp import (
        _AsyncSubprocessTransport,
        _ThreadSubprocessTransport,
    )
    from cangqing_product.runtime.connectors.tools import build_connector_tools
    from cangqing_product.runtime.kernel.llm.base import ToolCall

    starts = {"count": 0}
    list_calls = {"count": 0}
    call_calls = {"count": 0}
    orig_async_start = _AsyncSubprocessTransport.start
    orig_thread_start = _ThreadSubprocessTransport.start
    orig_list = McpConnector.list_tools
    orig_call = McpConnector.call_tool

    async def _async_start(cls, *args, **kwargs):
        starts["count"] += 1
        return await orig_async_start(*args, **kwargs)

    async def _thread_start(cls, *args, **kwargs):
        starts["count"] += 1
        return await orig_thread_start(*args, **kwargs)

    async def _list(self, *args, **kwargs):
        list_calls["count"] += 1
        return await orig_list(self, *args, **kwargs)

    async def _call(self, *args, **kwargs):
        call_calls["count"] += 1
        return await orig_call(self, *args, **kwargs)

    monkeypatch.setattr(_AsyncSubprocessTransport, "start", classmethod(_async_start))
    monkeypatch.setattr(_ThreadSubprocessTransport, "start", classmethod(_thread_start))
    monkeypatch.setattr(McpConnector, "list_tools", _list)
    monkeypatch.setattr(McpConnector, "call_tool", _call)

    config = ConnectorConfig(
        name="crm",
        command=sys.executable,
        args=[str(MCP_FIXTURE)],
        cwd=str(MCP_FIXTURE.parent),
    )
    unused = ConnectorConfig(
        name="unused",
        command=sys.executable,
        args=[str(MCP_FIXTURE)],
        cwd=str(MCP_FIXTURE.parent),
    )
    registry = ConnectorRegistry({"crm": config, "unused": unused})
    manager = ConnectorRuntimeManager()
    decls = [
        ConnectorDecl(type="mcp", server="crm", mode="read-only"),
        ConnectorDecl(type="mcp", server="unused", mode="read-only"),
    ]
    try:
        specs1, fns1 = await build_connector_tools(
            decls, ["crm.search_customers"], registry, manager=manager,
        )
        specs2, fns2 = await build_connector_tools(
            decls, ["crm.search_customers"], registry, manager=manager,
        )
        assert [s.name for s in specs1] == ["crm.search_customers"]
        assert [s.name for s in specs2] == ["crm.search_customers"]
        assert "crm.delete_customer" not in fns1
        assert starts["count"] == 1
        assert list_calls["count"] == 1
        assert [item["connector_id"] for item in manager.stats()["entries"]] == ["crm"]

        result1 = await fns1["crm.search_customers"](
            ToolCall(id="c1", name="crm.search_customers", args={"query": "西安"})
        )
        result2 = await fns2["crm.search_customers"](
            ToolCall(id="c2", name="crm.search_customers", args={"query": "成都"})
        )
        assert result1["rows"][0]["id"] == 1024
        assert result2["query"] == "成都"
        assert starts["count"] == 1  # 调用复用常驻连接，不再起新进程
        assert call_calls["count"] == 2
    finally:
        await manager.shutdown()


async def test_connector_tools_fallback_switch_runs_legacy_path(monkeypatch):
    from cangqing_product.runtime.connectors import ConnectorRegistry
    from cangqing_product.runtime.connectors.tools import build_connector_tools
    from cangqing_product.runtime.kernel.llm.base import ToolCall

    monkeypatch.setenv("CQ_CONNECTOR_RESIDENT_ENABLED", "0")
    config = ConnectorConfig(
        name="crm",
        command=sys.executable,
        args=[str(MCP_FIXTURE)],
        cwd=str(MCP_FIXTURE.parent),
    )
    registry = ConnectorRegistry({"crm": config})
    decls = [ConnectorDecl(type="mcp", server="crm", mode="read-only")]
    specs, fns = await build_connector_tools(decls, ["crm.search_customers"], registry)
    assert [s.name for s in specs] == ["crm.search_customers"]
    result = await fns["crm.search_customers"](
        ToolCall(id="legacy", name="crm.search_customers", args={"query": "西安"})
    )
    assert result["rows"][0]["id"] == 1024


# ---------------------------------------------------------------- 配置缓存
def test_connector_store_config_cache_invalidated_on_change(tmp_path, monkeypatch):
    from cangqing_product.runtime.connectors.store import (
        ConnectorStore,
        invalidate_connector_config_cache,
    )
    from cangqing_product.runtime.storage.db import Database

    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/store-cache.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv(
        "CQ_MCP_CONNECTORS",
        json.dumps(
            {
                "env_crm": {
                    "command": sys.executable,
                    "args": [str(MCP_FIXTURE)],
                    "cwd": str(MCP_FIXTURE.parent),
                }
            }
        ),
    )
    invalidate_connector_config_cache()
    db = Database()
    db.init()
    store = ConnectorStore(db)
    assert set(store.runtime_configs()) == {"env_crm"}
    store.upsert(
        name="db_crm",
        command=sys.executable,
        args=[str(MCP_FIXTURE)],
        enabled=True,
    )
    assert set(store.runtime_configs()) == {"env_crm", "db_crm"}
    store.delete("db_crm")
    assert set(store.runtime_configs()) == {"env_crm"}
    invalidate_connector_config_cache()


async def test_console_connector_invalidation_clears_manager_and_registry(tmp_path, monkeypatch):
    from cangqing_product.runtime.connectors.manager import get_connector_runtime_manager
    from cangqing_product.runtime.services.console_api import _invalidate_connector_runtime
    from cangqing_product.runtime.storage.db import Database

    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/console-cache.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    db = Database()
    db.init()

    manager = get_connector_runtime_manager()
    created: list[FakeConnector] = []
    target = _target(created=created, fingerprint="fp-console")
    await manager.catalog_tools(target)
    assert get_tool_registry().get("mcp:crm:search_customers", tenant_id="default") is not None

    await _invalidate_connector_runtime(db, "crm")
    assert created[0].closed is True
    assert manager.resident_count() == 0
    assert get_tool_registry().get("mcp:crm:search_customers", tenant_id="default") is None
    await manager.shutdown()


# ---------------------------------------------------------------- 企微适配
def test_wecom_trusted_read_only_classification():
    from cangqing_product.runtime.wecom.mcp_tools import (
        _wecom_confirmation_resolver,
        _wecom_read_only_resolver,
    )

    mixed = ConnectorTool(
        name="app-oa",
        description=(
            "企业微信自建应用「审批」接口。\n"
            "- approval_template_get [approval.read]：template_id\n"
            "- approval_submit [approval.write]：creator_userid"
        ),
    )
    read_only_tool = ConnectorTool(
        name="app-doc",
        description="- get_doc_content [doc.read]：docid",
    )
    assert _wecom_read_only_resolver(mixed) is False
    assert _wecom_confirmation_resolver(mixed) is True
    assert _wecom_read_only_resolver(read_only_tool) is True
    assert _wecom_confirmation_resolver(read_only_tool) is False


async def test_wecom_identity_cache_invalidated_on_bind(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/identity-cache.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_AUTH_USERS", "{}")
    from cangqing_product.runtime.channels.identity import UserIdentityStore
    from cangqing_product.runtime.storage.db import Database
    from cangqing_product.runtime.wecom.mcp_tools import (
        wecom_identity_context,
        invalidate_wecom_identity_cache,
    )

    db = Database(tenant_id="default")
    db.init()
    now = "2026-12-16T00:00:00+00:00"
    for username, uid in (("admin", "uid-admin"), ("viewer", "uid-viewer")):
        db.execute(
            "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
            "created_at, updated_at, user_id, display_name, source) "
            "VALUES ('default', ?, 'x', ?, 'active', ?, ?, ?, ?, 'local')",
            (username, "admin" if username == "admin" else "member", now, now, uid, username),
        )
    invalidate_wecom_identity_cache()
    UserIdentityStore(db).bind("wecom", "LiuJiaHui", "admin", display_name="刘佳辉")
    first = wecom_identity_context(db, "admin")
    assert "LiuJiaHui" in first and "刘佳辉" in first

    # 缓存命中：直接改库后、失效前仍返回缓存值
    db.execute(
        "UPDATE channel_identity SET display_name = '新名字' "
        "WHERE tenant_id = 'default' AND channel = 'wecom' AND external_user_id = 'LiuJiaHui'"
    )
    assert "刘佳辉" in wecom_identity_context(db, "admin")

    # bind 触发缓存失效，重新解析到最新绑定/显示名
    UserIdentityStore(db).bind("wecom", "ViewerWecom", "viewer", display_name="查看员")
    assert "新名字" in wecom_identity_context(db, "admin")
    assert "ViewerWecom" in wecom_identity_context(db, "viewer")


async def test_wecom_credentials_cache_and_fingerprint_rotation(tmp_path, monkeypatch):
    entry = tmp_path / "tools-stdio.js"
    entry.write_text("// fake entry\n", encoding="utf-8")
    monkeypatch.setenv("CQ_WECOM_MCP_ENTRY", str(entry))
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path))
    from cangqing_product.runtime.wecom import mcp_tools
    from cangqing_product.runtime.wecom.mcp_tools import (
        build_wecom_target,
        invalidate_wecom_config_cache,
    )

    creds = {"corp_id": "ww_corp", "app_secret": "secret-1", "agent_id": "100"}
    calls = {"n": 0}

    def _fake_account_credentials(db):
        calls["n"] += 1
        return dict(creds)

    monkeypatch.setattr(mcp_tools, "_account_credentials", _fake_account_credentials)
    invalidate_wecom_config_cache()
    t1 = await build_wecom_target(None)
    t2 = await build_wecom_target(None)
    assert t1 is not None and t2 is not None
    assert calls["n"] == 1  # 凭据解析走缓存，不每轮查库/解密
    assert t1.fingerprint == t2.fingerprint

    # 凭据轮换：显式失效缓存后指纹变化（触发 Manager 重建）
    creds["app_secret"] = "secret-2"
    invalidate_wecom_config_cache("default")
    t3 = await build_wecom_target(None)
    assert t3 is not None and calls["n"] == 2
    assert t3.fingerprint != t1.fingerprint
    invalidate_wecom_config_cache()


async def test_wecom_managed_proxy_routes_through_manager():
    from cangqing_product.runtime.wecom.mcp_tools import _ManagedWecomRuntime

    manager = ConnectorRuntimeManager()
    created: list[FakeConnector] = []
    target = _target(provider="wecom", connector_id="wecom", fingerprint="fp-wecom", created=created)
    runtime = _ManagedWecomRuntime(target, manager)
    tools = await runtime.list_tools()
    assert [t.name for t in tools] == ["search_customers", "delete_customer"]
    result = await runtime.call_tool("search_customers", {"query": "x"})
    assert result["args"] == {"query": "x"}
    assert manager.resident_count(provider="wecom") == 1
    assert created[0].list_calls == 1
    await manager.invalidate(tenant_id="default", provider="wecom")
    assert created[0].closed is True
    await manager.shutdown()


def test_prompt_assembler_injects_runtime_context_once(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from cangqing_product.runtime.kernel.runner.prompt_assembler import PromptAssembler
    from cangqing_product.runtime.storage.db import Database

    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/prompt-context.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    db = Database(tenant_id="default")
    db.init()
    instance = SimpleNamespace(employee_id="emp-context")
    hint = "【当前用户企业微信身份】当前苍擎用户绑定的企业微信 userid 为 U123；"
    assembly = PromptAssembler(db).assemble(instance, runtime_context=hint)
    assert assembly.text.count("【当前用户企业微信身份】") == 1
    assert "U123" in assembly.text
    runtime_section = next(s for s in assembly.sections if s["name"] == "runtime")
    assert runtime_section["present"] is True


def test_wecom_identity_hint_scope_for_web_and_wecom():
    from types import SimpleNamespace

    from cangqing_product.runtime.kernel.runner.executor import (
        _should_inject_wecom_identity,
    )

    metas = {"wecom.app-doc": SimpleNamespace(provider="wecom")}

    class _Provider:
        wecom_available = True

        def get_any_meta(self, name):
            return metas.get(name)

    provider = _Provider()
    internal_specs = [SimpleNamespace(name="kb.search"), SimpleNamespace(name="tool.discover")]
    assert _should_inject_wecom_identity("web", internal_specs, provider) is False
    assert _should_inject_wecom_identity(None, internal_specs, provider) is False
    assert _should_inject_wecom_identity(
        "web", internal_specs + [SimpleNamespace(name="wecom.app-doc")], provider,
    ) is True
    assert _should_inject_wecom_identity("wecom", internal_specs, provider) is True

    class _DisabledProvider(_Provider):
        wecom_available = False

    assert _should_inject_wecom_identity(
        "web", [SimpleNamespace(name="wecom.app-doc")], _DisabledProvider(),
    ) is False


async def test_prewarm_configured_connectors_only_valid_configured(tmp_path, monkeypatch):
    from cangqing_product.runtime.connectors.manager import (
        prewarm_configured_connectors,
    )
    from cangqing_product.runtime.storage.db import Database

    db_url = f"sqlite:///{tmp_path}/prewarm.db"
    monkeypatch.setenv("CQ_DB_URL", db_url)
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_WECOM_MCP_ENABLED", "0")
    monkeypatch.setenv(
        "CQ_MCP_CONNECTORS",
        json.dumps(
            {
                "crm": {
                    "command": sys.executable,
                    "args": [str(MCP_FIXTURE)],
                    "cwd": str(MCP_FIXTURE.parent),
                }
            }
        ),
    )
    db = Database(tenant_id="default")
    db.init()
    manager = ConnectorRuntimeManager()
    try:
        result = await prewarm_configured_connectors(db_url, manager=manager)
        assert result["skipped"] is False
        assert [item["ok"] for item in result["results"]] == [True]
        assert manager.resident_count() == 1
        assert manager.connected_connector("default", "mcp", "crm") is not None

        monkeypatch.setenv("CQ_CONNECTOR_WARMUP_ENABLED", "0")
        disabled = await prewarm_configured_connectors(db_url, manager=manager)
        assert disabled == {"skipped": True, "reason": "warmup_disabled", "results": []}
    finally:
        await manager.shutdown()


async def test_manager_and_registry_isolate_tenants():
    manager = ConnectorRuntimeManager()
    created_a: list[FakeConnector] = []
    created_b: list[FakeConnector] = []
    tools_b = [
        ConnectorTool(
            name="search_orders",
            description="租户B专用查询",
            input_schema={"type": "object", "properties": {}},
        )
    ]
    target_a = _target(tenant="tenant-a", created=created_a, fingerprint="fp-a")
    target_b = _target(
        tenant="tenant-b",
        created=created_b,
        fingerprint="fp-b",
        connector_factory=lambda: FakeConnector(tools_b),
    )
    tools_a = await manager.catalog_tools(target_a)
    tools_b_result = await manager.catalog_tools(target_b)
    assert [t.name for t in tools_a] == ["search_customers", "delete_customer"]
    assert [t.name for t in tools_b_result] == ["search_orders"]
    assert len(created_a) == 1 and len(created_b) == 1
    assert manager.resident_count() == 2
    assert manager.resident_count(tenant_id="tenant-a") == 1
    assert manager.resident_count(tenant_id="tenant-b") == 1
    stats = manager.stats()
    assert stats["per_tenant_resident"] == {"tenant-a": 1, "tenant-b": 1}

    registry = ToolRegistry()
    registry.replace_connector_tools("tenant-a", manager._entries[target_a.key].catalog)
    registry.replace_connector_tools("tenant-b", manager._entries[target_b.key].catalog)
    assert registry.get("mcp:crm:search_customers", tenant_id="tenant-a") is not None
    assert registry.get("mcp:crm:search_customers", tenant_id="tenant-b") is None
    assert registry.get("mcp:crm:search_orders", tenant_id="tenant-b") is not None
    await manager.shutdown()


async def test_single_connector_failure_isolated_from_other_connector(monkeypatch):
    from cangqing_product.runtime.connectors import ConnectorRegistry
    from cangqing_product.runtime.connectors.tools import build_connector_tools
    from cangqing_product.runtime.kernel.llm.base import ToolCall

    monkeypatch.setenv("CQ_CONNECTOR_RETRY_BACKOFF_SECONDS", "5")
    good = ConnectorConfig(
        name="crm",
        command=sys.executable,
        args=[str(MCP_FIXTURE)],
        cwd=str(MCP_FIXTURE.parent),
    )
    broken = ConnectorConfig(
        name="broken",
        command="cq-missing-connector-command-xyz",
        args=[],
        timeout=2,
    )
    registry = ConnectorRegistry({"crm": good, "broken": broken})
    decls = [
        ConnectorDecl(type="mcp", server="broken", mode="read-only"),
        ConnectorDecl(type="mcp", server="crm", mode="read-only"),
    ]
    manager = ConnectorRuntimeManager()
    try:
        specs, fns = await build_connector_tools(
            decls,
            ["broken.search_customers", "crm.search_customers"],
            registry,
            manager=manager,
        )
        assert [s.name for s in specs] == ["crm.search_customers"]
        result = await fns["crm.search_customers"](
            ToolCall(id="ok", name="crm.search_customers", args={"query": "西安"})
        )
        assert result["rows"][0]["id"] == 1024
        statuses = {
            item["connector_id"]: item["status"]
            for item in manager.stats()["entries"]
        }
        assert statuses["broken"] == "disconnected"
        assert statuses["crm"] == "connected"
    finally:
        await manager.shutdown()


def test_connector_config_fingerprint_changes_with_credentials():
    base = ConnectorConfig(name="c1", command="node", env={"TOKEN": "a"})
    changed = ConnectorConfig(name="c1", command="node", env={"TOKEN": "b"})
    assert connector_config_fingerprint(base) != connector_config_fingerprint(changed)
    assert connector_config_fingerprint(base) == connector_config_fingerprint(
        ConnectorConfig(name="c1", command="node", env={"TOKEN": "a"})
    )
