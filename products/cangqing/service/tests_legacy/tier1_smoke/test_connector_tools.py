"""M2 连接器工具装配回归。"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from cangqing_product.runtime.connectors import ConnectorConfig, ConnectorRegistry
from cangqing_product.runtime.connectors.tools import build_connector_tools
from cangqing_product.runtime.kernel.llm.base import ToolCall
from cangqing_product.runtime.kernel.runner.builtin_tools import build_builtin_tools
from cangqing_product.runtime.pack.models import ConnectorDecl
from cangqing_product.runtime.storage.db import Database

SERVER = Path(__file__).resolve().parents[1] / "fixtures" / "mcp_crm_server.py"


def _registry() -> ConnectorRegistry:
    return ConnectorRegistry(
        {
            "crm": ConnectorConfig(
                name="crm",
                command=sys.executable,
                args=[str(SERVER)],
                cwd=str(SERVER.parent),
            )
        }
    )


def test_connector_tools_hide_write_and_call_read():
    specs, fns = asyncio.run(
        build_connector_tools(
            [ConnectorDecl(type="mcp", server="crm", mode="read-only")],
            ["crm.search_customers", "crm.delete_customer"],
            _registry(),
        )
    )
    assert [s.name for s in specs] == ["crm.search_customers"]
    assert "crm.delete_customer" not in fns
    result = asyncio.run(
        fns["crm.search_customers"](
            ToolCall(id="call-1", name="crm.search_customers", args={"query": "西安"})
        )
    )
    assert result["rows"][0]["id"] == 1024


def test_builtin_tools_use_declared_connector(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/connector.db")
    monkeypatch.setenv(
        "CQ_MCP_CONNECTORS",
        json.dumps(
            {
                "crm": {
                    "command": sys.executable,
                    "args": [str(SERVER)],
                    "cwd": str(SERVER.parent),
                }
            }
        ),
    )
    db = Database()
    db.init()
    config = {
        "pack": {
            "tools": {
                "allowed": ["crm.search_customers"],
                "connectors": [{"type": "mcp", "server": "crm", "mode": "read-only"}],
            }
        }
    }
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?)",
        ("emp-1", "测试员工", "pack-1", "1.0.0", "active", json.dumps(config)),
    )
    specs, fns = asyncio.run(build_builtin_tools(db, "emp-1", ["crm.search_customers"]))
    assert [s.name for s in specs] == ["crm.search_customers"]
    result = asyncio.run(
        fns["crm.search_customers"](
            ToolCall(id="call-2", name="crm.search_customers", args={"query": "西安"})
        )
    )
    assert result["query"] == "西安"
