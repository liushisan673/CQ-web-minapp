"""MCP 连接器只读白名单回归（M2）。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from cangqing_product.runtime.connectors import (
    ConnectorConfig,
    McpConnector,
    ReadOnlyViolation,
    is_read_only_tool,
)

SERVER = Path(__file__).resolve().parents[1] / "fixtures" / "mcp_crm_server.py"


def test_read_only_tool_names():
    assert is_read_only_tool("search_customers")
    assert is_read_only_tool("customer.read")
    assert is_read_only_tool("list_orders")
    assert is_read_only_tool("count_documents")
    assert is_read_only_tool("run_report")
    assert not is_read_only_tool("delete_customer")
    assert not is_read_only_tool("update_customer")
    assert not is_read_only_tool("execute_sql")
    assert not is_read_only_tool("run_sql")


def test_mcp_connector_lists_and_calls_read_tool():
    connector = McpConnector(
        ConnectorConfig(
            name="crm",
            command=sys.executable,
            args=[str(SERVER)],
            cwd=str(SERVER.parent),
        )
    )

    async def run():
        try:
            tools = await connector.list_tools()
            assert {t.name for t in tools} == {"search_customers", "delete_customer"}
            result = await connector.call_tool("search_customers", {"query": "西安"})
            assert result["query"] == "西安"
            assert result["rows"][0]["id"] == 1024
            with pytest.raises(ReadOnlyViolation):
                await connector.call_tool("delete_customer", {"customer_id": "1024"})
        finally:
            await connector.close()

    asyncio.run(run())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows SelectorEventLoop 专用")
def test_mcp_connector_works_on_selector_event_loop():
    """产品服务 W9 用 SelectorEventLoop，必须走线程兜底而不是 asyncio 子进程。"""
    old_policy = asyncio.get_event_loop_policy()
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    connector = McpConnector(
        ConnectorConfig(
            name="crm",
            command=sys.executable,
            args=[str(SERVER)],
            cwd=str(SERVER.parent),
        )
    )

    async def run():
        try:
            result = await connector.call_tool("search_customers", {"query": "西安"})
            assert result["rows"][0]["id"] == 1024
        finally:
            await connector.close()

    try:
        asyncio.run(run())
    finally:
        asyncio.set_event_loop_policy(old_policy)
