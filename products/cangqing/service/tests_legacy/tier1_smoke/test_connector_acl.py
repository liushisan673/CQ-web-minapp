"""G5d 连接器 ACL 可插拔执行点回归。"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from cangqing_product.runtime.connectors import ConnectorConfig, ConnectorRegistry
from cangqing_product.runtime.connectors.acl import (
    ConnectorAclDecision,
    ConnectorAclRuntime,
    PassthroughConnectorAcl,
    load_connector_acl_hook,
)
from cangqing_product.runtime.connectors.adapters.erpnext_acl import ErpNextAclHook
from cangqing_product.runtime.connectors.tools import build_connector_tools
from cangqing_product.runtime.kernel.llm.base import ToolCall
from cangqing_product.runtime.pack.models import ConnectorDecl
from cangqing_product.runtime.storage.db import Database

CRM_SERVER = Path(__file__).resolve().parents[1] / "fixtures" / "mcp_crm_server.py"


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/connector_acl.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    database = Database()
    database.init()
    return database


def add_rule(
    db: Database,
    *,
    subject: str = "emp-acl",
    resource: str = "erpnext.*",
    rows: dict | None = None,
    fields: list[str] | None = None,
    effect: str = "allow",
) -> None:
    db.execute(
        "INSERT INTO permission_acl (tenant_id, subject, resource, rows, fields, effect) "
        "VALUES (?,?,?,?,?,?)",
        (
            db.tenant_id,
            subject,
            resource,
            json.dumps(rows, ensure_ascii=False) if rows is not None else None,
            json.dumps(fields, ensure_ascii=False) if fields is not None else None,
            effect,
        ),
    )


def test_default_hook_keeps_arguments_unchanged(db, monkeypatch):
    monkeypatch.delenv("CQ_CONNECTOR_ACL_HOOK", raising=False)
    add_rule(db, rows={"field": "region", "op": "eq", "value": "西北"}, fields=["name"])
    runtime = ConnectorAclRuntime(db, "emp-acl")
    ctx = runtime.context(
        "erpnext", "list_documents", {"doctype": "Customer", "filters": "[]"}
    )
    assert ctx.rule is not None
    decision = asyncio.run(runtime.before_call(ctx))
    assert decision.denied is False
    assert decision.arguments is None  # 默认空实现：不改语义


def test_reference_hook_translates_rows_and_fields(db, monkeypatch):
    monkeypatch.setenv("CQ_CONNECTOR_ACL_ENFORCE", "1")
    add_rule(
        db,
        rows={"field": "region", "op": "eq", "value": "西北"},
        fields=["name", "region"],
    )
    runtime = ConnectorAclRuntime(db, "emp-acl", hook=ErpNextAclHook())
    ctx = runtime.context(
        "erpnext",
        "list_documents",
        {
            "doctype": "Customer",
            "filters": "[]",
            "fields": json.dumps(["name", "region", "owner"]),
        },
    )
    decision = asyncio.run(runtime.before_call(ctx))
    assert decision.arguments is not None
    assert json.loads(decision.arguments["filters"]) == [["region", "=", "西北"]]
    assert json.loads(decision.arguments["fields"]) == ["name", "region"]


def test_get_document_after_call_denies_and_audits(db, monkeypatch):
    monkeypatch.setenv("CQ_CONNECTOR_ACL_ENFORCE", "1")
    add_rule(
        db,
        rows={"field": "region", "op": "eq", "value": "西北"},
        fields=["name", "region"],
    )
    events: list[dict] = []
    runtime = ConnectorAclRuntime(
        db, "emp-acl", hook=ErpNextAclHook(), emit_event=lambda **kw: events.append(kw)
    )
    ctx = runtime.context("erpnext", "get_document", {"doctype": "Customer", "name": "C1"})
    denied = asyncio.run(runtime.after_call(ctx, {"name": "C1", "region": "西南", "owner": "李娜"}))
    assert denied["error"] == "permission_denied"
    assert events and events[0]["event_type"] == "permission_denied"
    assert events[0]["payload"]["acl_hook"] is True

    allowed = asyncio.run(runtime.after_call(ctx, {"name": "C1", "region": "西北", "owner": "张伟"}))
    assert allowed == {"name": "C1", "region": "西北"}


def test_run_report_after_call_filters_fields_and_rows(db, monkeypatch):
    monkeypatch.setenv("CQ_CONNECTOR_ACL_ENFORCE", "1")
    add_rule(
        db,
        rows={"field": "region", "op": "eq", "value": "西北"},
        fields=["name", "region"],
    )
    runtime = ConnectorAclRuntime(db, "emp-acl", hook=ErpNextAclHook())
    ctx = runtime.context("erpnext", "run_report", {"report_name": "Sales Register"})
    result = {
        "report": "Sales Register",
        "columns": [
            {"fieldname": "name"},
            {"fieldname": "region"},
            {"fieldname": "amount"},
        ],
        "count": 2,
        "data": [
            {"name": "SI-001", "region": "西北", "amount": 1000.0},
            {"name": "SI-002", "region": "西南", "amount": 2000.0},
        ],
    }
    filtered = asyncio.run(runtime.after_call(ctx, result))
    assert filtered["count"] == 1
    assert filtered["data"] == [{"name": "SI-001", "region": "西北"}]
    assert [col["fieldname"] for col in filtered["columns"]] == ["name", "region"]


class _DenyHook:
    async def before_call(self, ctx):
        return ConnectorAclDecision(denied=True, reason="测试拦截")

    async def after_call(self, ctx, result):
        return result


class _RewriteHook:
    async def before_call(self, ctx):
        return ConnectorAclDecision(arguments={**ctx.arguments, "query": "西安"})

    async def after_call(self, ctx, result):
        return result


def _crm_registry() -> ConnectorRegistry:
    config = ConnectorConfig(
        name="crm",
        command=sys.executable,
        args=[str(CRM_SERVER)],
        cwd=str(CRM_SERVER.parent),
    )
    return ConnectorRegistry({"crm": config})


def test_build_connector_tools_applies_deny_and_argument_rewrite():
    denied_specs, denied_fns = asyncio.run(
        build_connector_tools(
            [ConnectorDecl(type="mcp", server="crm", mode="read-only")],
            ["crm.search_customers"],
            _crm_registry(),
            acl=ConnectorAclRuntime(None, None, hook=_DenyHook()),
        )
    )
    assert [spec.name for spec in denied_specs] == ["crm.search_customers"]
    denied = asyncio.run(
        denied_fns["crm.search_customers"](
            ToolCall(id="acl-deny", name="crm.search_customers", args={"query": "成都"})
        )
    )
    assert denied["error"] == "permission_denied"
    assert denied["detail"] == "测试拦截"

    _specs, fns = asyncio.run(
        build_connector_tools(
            [ConnectorDecl(type="mcp", server="crm", mode="read-only")],
            ["crm.search_customers"],
            _crm_registry(),
            acl=ConnectorAclRuntime(None, None, hook=_RewriteHook()),
        )
    )
    rewritten = asyncio.run(
        fns["crm.search_customers"](
            ToolCall(id="acl-rewrite", name="crm.search_customers", args={})
        )
    )
    assert rewritten["query"] == "西安"
    assert rewritten["rows"][0]["id"] == 1024


def test_hook_loader_from_env_and_invalid_fallback(monkeypatch):
    monkeypatch.setenv(
        "CQ_CONNECTOR_ACL_HOOK",
        "cangqing_product.runtime.connectors.adapters.erpnext_acl:ErpNextAclHook",
    )
    assert isinstance(load_connector_acl_hook(), ErpNextAclHook)
    monkeypatch.setenv("CQ_CONNECTOR_ACL_HOOK", "not_a_module:Hook")
    assert isinstance(load_connector_acl_hook(), PassthroughConnectorAcl)
