"""G3.4b 真实 MCP 连接器联调回归（SQLite 业务数据，不是固定 mock）。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from pathlib import Path

from cangqing_product.runtime.audit import AuditQuery
from cangqing_product.runtime.connectors import ConnectorConfig, ConnectorRegistry
from cangqing_product.runtime.connectors.tools import build_connector_tools
from cangqing_product.runtime.kernel.llm.base import ToolCall
from cangqing_product.runtime.kernel.runner.audit import (
    AuditRecorder,
    AuditedTool,
    make_audit_ctx,
)
from cangqing_product.runtime.kernel.runner.builtin_tools import build_builtin_tools
from cangqing_product.runtime.pack.models import ConnectorDecl
from cangqing_product.runtime.storage.db import Database

SERVER = Path(__file__).resolve().parents[1] / "fixtures" / "mcp_local_crm_server.py"


def _seed_crm(path: Path) -> None:
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT, region TEXT, owner TEXT)"
        )
        conn.executemany(
            "INSERT INTO customers (id, name, region, owner) VALUES (?,?,?,?)",
            [
                (1024, "西安某软件科技有限公司", "西北", "张伟"),
                (1025, "成都某教育科技有限公司", "西南", "李娜"),
            ],
        )
        conn.commit()


def _config(db_path: Path) -> ConnectorConfig:
    return ConnectorConfig(
        name="crm",
        command=sys.executable,
        args=[str(SERVER)],
        env={"CRM_DB_PATH": str(db_path)},
        cwd=str(SERVER.parent),
    )


def test_local_crm_connector_reads_real_db_and_hides_write(tmp_path):
    crm_db = tmp_path / "crm.db"
    _seed_crm(crm_db)
    registry = ConnectorRegistry({"crm": _config(crm_db)})
    specs, fns = asyncio.run(
        build_connector_tools(
            [ConnectorDecl(type="mcp", server="crm", mode="read-only")],
            ["crm.customer_search", "crm.delete_customer"],
            registry,
        )
    )
    assert [spec.name for spec in specs] == ["crm.customer_search"]
    assert "crm.delete_customer" not in fns
    result = asyncio.run(
        fns["crm.customer_search"](
            ToolCall(id="call-1", name="crm.customer_search", args={"query": "西安"})
        )
    )
    assert result["rows"][0]["id"] == 1024
    assert result["rows"][0]["owner"] == "张伟"


def test_local_crm_connector_call_is_audited(tmp_path, monkeypatch):
    crm_db = tmp_path / "crm.db"
    _seed_crm(crm_db)
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/audit.db")
    monkeypatch.setenv(
        "CQ_MCP_CONNECTORS",
        json.dumps(
            {
                "crm": {
                    "command": sys.executable,
                    "args": [str(SERVER)],
                    "cwd": str(SERVER.parent),
                    "env": {"CRM_DB_PATH": str(crm_db)},
                }
            }
        ),
    )
    db = Database()
    db.init()
    config = {
        "pack": {
            "tools": {
                "allowed": ["crm.customer_search"],
                "connectors": [{"type": "mcp", "server": "crm", "mode": "read-only"}],
            }
        }
    }
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?)",
        ("emp-1", "合同审查员", "contract-reviewer", "1.0.0", "active", json.dumps(config)),
    )
    specs, fns = asyncio.run(
        build_builtin_tools(db, "emp-1", ["crm.customer_search"])
    )
    assert [spec.name for spec in specs] == ["crm.customer_search"]

    recorder = AuditRecorder(db, tenant_id=db.tenant_id)
    actx = make_audit_ctx(recorder, "emp-1", "sess-connector", "web")
    audited = AuditedTool(
        "crm.customer_search",
        fns["crm.customer_search"],
        actx,
        spec=specs[0],
    )
    result = asyncio.run(
        audited(ToolCall(id="call-2", name="crm.customer_search", args={"query": "成都"}))
    )
    assert result["rows"][0]["id"] == 1025

    events = AuditQuery(db, tenant_id=db.tenant_id).by_session("sess-connector")
    assert len(events) == 1
    event = events[0]
    assert event["event_type"] == "tool_call"
    assert event["payload"]["tool"] == "crm.customer_search"
    assert event["payload"]["duration_ms"] >= 0
    assert "error" not in event["payload"]
