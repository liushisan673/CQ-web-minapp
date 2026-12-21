"""G5c 远程 MCP transport 回归（streamable HTTP / legacy SSE / 配额）。"""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.connectors import (
    ConnectorConfig,
    ConnectorError,
    ConnectorRegistry,
    McpConnector,
    QuotaExceeded,
    ReadOnlyViolation,
    load_connector_configs,
)
from cangqing_product.runtime.connectors import quota
from cangqing_product.runtime.connectors.store import ConnectorStore
from cangqing_product.runtime.connectors.tools import build_connector_tools
from cangqing_product.runtime.kernel.llm.base import ToolCall
from cangqing_product.runtime.pack.models import ConnectorDecl
from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "mcp_http_server.py"


def _load_fixture():
    spec = importlib.util.spec_from_file_location("mcp_http_server_fixture", FIXTURE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SERVER_MODULE = _load_fixture()


@pytest.fixture()
def http_server():
    server, _thread = SERVER_MODULE.start_server()
    try:
        yield server
    finally:
        SERVER_MODULE.stop_server(server)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/connectors_remote.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    database = Database()
    database.init()
    return database


def _remote_config(server, transport: str, **kwargs) -> McpConnector:
    base = SERVER_MODULE.base_url(server)
    suffix = "/mcp" if transport == "http" else "/sse"
    return McpConnector(
        ConnectorConfig(
            name=f"remote-{transport}",
            transport=transport,
            url=f"{base}{suffix}",
            timeout=10,
            **kwargs,
        )
    )


def _exercise(connector: McpConnector) -> None:
    async def run() -> None:
        try:
            tools = await connector.list_tools()
            assert {tool.name for tool in tools} == {"search_customers", "delete_customer"}
            result = await connector.call_tool("search_customers", {"query": "成都"})
            assert result["rows"][0]["id"] == 1025
            with pytest.raises(ReadOnlyViolation):
                await connector.call_tool("delete_customer", {"customer_id": "1024"})
        finally:
            await connector.close()

    asyncio.run(run())


def test_streamable_http_lists_and_calls(http_server):
    connector = _remote_config(http_server, "http")
    _exercise(connector)
    stats = http_server.stats
    assert stats["initialize"] >= 1
    assert stats["session_ids_seen"], "客户端应在后续请求回传 Mcp-Session-Id"


def test_legacy_sse_lists_and_calls(http_server):
    _exercise(_remote_config(http_server, "sse"))


def test_connector_tools_support_remote_http(http_server):
    config = ConnectorConfig(
        name="crm",
        transport="http",
        url=f"{SERVER_MODULE.base_url(http_server)}/mcp",
        timeout=10,
    )
    registry = ConnectorRegistry({"crm": config})
    specs, fns = asyncio.run(
        build_connector_tools(
            [ConnectorDecl(type="mcp", server="crm", mode="read-only")],
            ["crm.search_customers", "crm.delete_customer"],
            registry,
        )
    )
    assert [spec.name for spec in specs] == ["crm.search_customers"]
    assert "crm.delete_customer" not in fns
    result = asyncio.run(
        fns["crm.search_customers"](
            ToolCall(id="call-remote", name="crm.search_customers", args={"query": "西安"})
        )
    )
    assert result["rows"][0]["id"] == 1024


def test_call_quota_blocks_after_limit(http_server):
    quota.reset()
    connector = _remote_config(http_server, "http", calls_per_minute=2)
    key = connector.quota_key
    try:
        async def run() -> None:
            try:
                assert await connector.call_tool("search_customers", {"query": "西安"})
                assert await connector.call_tool("search_customers", {"query": "成都"})
                with pytest.raises(QuotaExceeded):
                    await connector.call_tool("search_customers", {"query": "西安"})
                assert connector.quota_remaining() == 0
            finally:
                await connector.close()

        asyncio.run(run())
    finally:
        quota.reset(key)


def test_load_connector_configs_supports_remote_alias():
    configs = load_connector_configs(
        '{"crm": {"transport": "streamable_http", "url": "https://crm.example.com/mcp",'
        ' "headers": {"Authorization": "Bearer t"}, "calls_per_minute": 5}}'
    )
    config = configs["crm"]
    assert config.transport == "http"
    assert config.url == "https://crm.example.com/mcp"
    assert config.headers["Authorization"] == "Bearer t"
    assert config.calls_per_minute == 5
    with pytest.raises(ConnectorError):
        load_connector_configs('{"crm": {"transport": "sse"}}')


def test_store_supports_remote_transport_and_encrypts_headers(db):
    store = ConnectorStore(db)
    created = store.upsert(
        name="remote_crm",
        transport="sse",
        url="https://crm.example.com/sse",
        headers={"Authorization": "Bearer secret-token"},
        enabled=True,
        timeout_seconds=15,
        calls_per_minute=120,
    )
    assert created["transport"] == "sse"
    assert created["url"] == "https://crm.example.com/sse"
    assert created["header_keys"] == ["Authorization"]
    assert "secret-token" not in str(created)
    assert created["calls_per_minute"] == 120

    cfg = store.runtime_configs()["remote_crm"]
    assert cfg.transport == "sse"
    assert cfg.url == "https://crm.example.com/sse"
    assert cfg.headers["Authorization"] == "Bearer secret-token"
    assert cfg.calls_per_minute == 120

    # 局部更新（不改 transport/url）保持远程配置。
    updated = store.upsert(name="remote_crm", enabled=False, timeout_seconds=20)
    assert updated["transport"] == "sse"
    assert updated["url"] == "https://crm.example.com/sse"
    assert updated["calls_per_minute"] == 120

    with pytest.raises(ConnectorError):
        store.upsert(name="broken", transport="http")


def test_connector_api_tests_remote_server(db, http_server):
    client = TestClient(build_component_app("kernel"))
    created = client.post(
        "/connectors",
        json={
            "name": "remote_crm",
            "transport": "http",
            "url": f"{SERVER_MODULE.base_url(http_server)}/mcp",
            "enabled": True,
            "timeout_seconds": 10,
            "calls_per_minute": 30,
        },
    )
    assert created.status_code == 200, created.text
    payload = created.json()["connector"]
    assert payload["transport"] == "http"
    assert payload["url"].endswith("/mcp")

    tested = client.post("/connectors/remote_crm/test")
    assert tested.status_code == 200, tested.text
    body = tested.json()
    assert body["transport"] == "http"
    assert body["calls_per_minute"] == 30
    assert {tool["name"] for tool in body["tools"]} == {"search_customers", "delete_customer"}

    listed = client.get("/connectors").json()["items"]
    assert listed[0]["transport"] == "http"
    assert listed[0]["calls_per_minute"] == 30


def test_connector_api_allows_chinese_name(db, http_server):
    client = TestClient(build_component_app("kernel"))
    created = client.post(
        "/connectors",
        json={
            "name": "远程CRM",
            "transport": "sse",
            "url": f"{SERVER_MODULE.base_url(http_server)}/sse",
            "enabled": True,
            "timeout_seconds": 10,
        },
    )
    assert created.status_code == 200, created.text
    assert created.json()["connector"]["name"] == "远程CRM"
    tested = client.post("/connectors/远程CRM/test")
    assert tested.status_code == 200, tested.text
    assert {tool["name"] for tool in tested.json()["tools"]} == {
        "search_customers",
        "delete_customer",
    }
    assert client.delete("/connectors/远程CRM").status_code == 200
