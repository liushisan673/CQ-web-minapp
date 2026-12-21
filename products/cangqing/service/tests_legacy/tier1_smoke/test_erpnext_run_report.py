"""G5d ERPNext run_report 只读工具回归。"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from cangqing_product.runtime.connectors import ConnectorConfig, McpConnector
from cangqing_product.runtime.connectors.adapters import erpnext_stdio

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "erpnext_fake_server.py"
SERVICE_ROOT = Path(__file__).resolve().parents[2]


def _load_fixture():
    spec = importlib.util.spec_from_file_location("erpnext_fake_server", FIXTURE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ERP_SERVER = _load_fixture()


@pytest.fixture()
def erpnext_server():
    server, _thread = ERP_SERVER.start_server()
    try:
        yield server
    finally:
        ERP_SERVER.stop_server(server)


def test_run_report_normalizes_rows_and_blocks_system_reports(monkeypatch):
    captured: dict[str, object] = {}

    def fake_request(self, method, path, *, params=None, data=None):
        captured["path"] = path
        captured["params"] = params
        return {
            "message": {
                "columns": [
                    {"fieldname": "name"},
                    {"fieldname": "customer"},
                    {"fieldname": "amount"},
                ],
                "result": [["SI-001", "西安某软件科技有限公司", 1000.0]],
            }
        }

    monkeypatch.delenv("ERPNEXT_ALLOWED_REPORTS", raising=False)
    monkeypatch.setattr(erpnext_stdio.ERPNextClient, "request", fake_request)
    client = erpnext_stdio.ERPNextClient("http://erpnext", "key", "secret")
    result = client.run_report("Sales Register", '{"region":"西北"}', 10)
    assert captured["path"] == "/api/method/frappe.desk.query_report.run"
    assert result["count"] == 1
    assert result["data"] == [
        {"name": "SI-001", "customer": "西安某软件科技有限公司", "amount": 1000.0}
    ]
    assert result["truncated"] is False

    with pytest.raises(erpnext_stdio.ERPNextError):
        client.run_report("User Permission", "{}")

    monkeypatch.setenv("ERPNEXT_ALLOWED_REPORTS", "Sales Register")
    with pytest.raises(erpnext_stdio.ERPNextError):
        client.run_report("Other Report", "{}")


def test_run_report_via_stdio_connector(erpnext_server):
    base = ERP_SERVER.base_url(erpnext_server)
    config = ConnectorConfig(
        name="erpnext",
        command=sys.executable,
        args=["-m", "cangqing_product.runtime.connectors.adapters.erpnext_stdio"],
        cwd=str(SERVICE_ROOT),
        env={
            "ERPNEXT_URL": base,
            "ERPNEXT_API_KEY": "test-key",
            "ERPNEXT_API_SECRET": "test-secret",
            "PYTHONPATH": str(SERVICE_ROOT),
        },
        timeout=20,
    )

    async def run() -> None:
        connector = McpConnector(config)
        try:
            tools = await connector.list_tools()
            assert "run_report" in {tool.name for tool in tools}
            result = await connector.call_tool(
                "run_report",
                {
                    "report_name": "Sales Register",
                    "filters": json.dumps({"region": "西南"}, ensure_ascii=False),
                    "limit": 10,
                },
            )
            assert result["count"] == 1
            assert result["data"][0]["name"] == "SI-002"
            assert result["data"][0]["region"] == "西南"
        finally:
            await connector.close()

    asyncio.run(run())
    assert erpnext_server.stats["requests"] == 1
    assert erpnext_server.stats["last_path"] == "/api/method/frappe.desk.query_report.run"
