"""自研 ERPNext 只读 adapter 的静态安全/工具约定测试。"""

from __future__ import annotations

import pytest

from cangqing_product.runtime.connectors.adapters import erpnext_stdio as erp


def test_erpnext_readonly_tools_only():
    names = {tool["name"] for tool in erp.TOOLS}
    assert names == {
        "list_documents",
        "search_documents",
        "get_document",
        "count_documents",
        "run_report",
    }
    assert "create_document" not in names
    assert "update_document" not in names
    assert "submit_document" not in names


def test_erpnext_system_doctype_blocked(monkeypatch):
    monkeypatch.delenv("ERPNEXT_ALLOWED_DOCTYPES", raising=False)
    with pytest.raises(erp.ERPNextError):
        erp._check_doctype("User")
    with pytest.raises(erp.ERPNextError):
        erp._check_doctype("DocType")
    erp._check_doctype("Customer")


def test_erpnext_allowed_doctypes_env(monkeypatch):
    monkeypatch.setenv("ERPNEXT_ALLOWED_DOCTYPES", "Customer,Sales Order")
    erp._check_doctype("Customer")
    erp._check_doctype("sales order")
    with pytest.raises(erp.ERPNextError):
        erp._check_doctype("Supplier")
