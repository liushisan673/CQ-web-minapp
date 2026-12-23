"""ERPNext ACL 参考 Hook（默认关闭，G5d）。

客户口径未定，本 Hook 不默认启用；启用方式：

    CQ_CONNECTOR_ACL_ENFORCE=1
    CQ_CONNECTOR_ACL_HOOK=cangqing_product.runtime.connectors.adapters.erpnext_acl:ErpNextAclHook

规则来源：``permission_acl`` 中匹配 ``erpnext.<tool>`` 的 ``rows`` / ``fields``。
- ``rows``：``FilterExpr(field, op, value)``，文档查询翻译为 ERPNext
  ``filters`` 数组；报表对象 filters 只支持 ``eq`` / ``in``。
- ``fields``：``None`` 全量、``[]`` 拒绝、非空为字段白名单；查询侧翻译成
  ERPNext ``fields``，``get_document`` / 报表在结果侧裁剪。

这是“可插拔执行点”的参考实现，不代表客户最终口径；真实启用前需确认字段名、
操作符与 ERPNext 版本行为。
"""

from __future__ import annotations

import json
import os
from typing import Any

from cangqing_product.runtime.auth.acl import FilterExpr
from cangqing_product.runtime.connectors.acl import (
    ConnectorAclDecision,
    ConnectorAclDenied,
    ConnectorCallContext,
)

_ERP_TOOLS = {
    "list_documents",
    "search_documents",
    "get_document",
    "count_documents",
    "run_report",
}
_OP_MAP = {
    "eq": "=",
    "ne": "!=",
    "in": "in",
    "gt": ">",
    "ge": ">=",
    "lt": "<",
    "le": "<=",
    "contains": "like",
}


def _enabled() -> bool:
    return os.environ.get("CQ_CONNECTOR_ACL_ENFORCE", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def _loads(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (list, dict)):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError as e:
            raise ConnectorAclDenied(f"ACL 无法解析查询 filters JSON: {e}") from e
    return value


def _row_condition(rows: FilterExpr) -> list[Any]:
    op = _OP_MAP.get(rows.op, "=")
    value = rows.value
    if rows.op == "contains":
        value = f"%{value}%"
    return [rows.field, op, value]


def _merge_doc_filters(raw: Any, rows: FilterExpr) -> str:
    filters = _loads(raw, [])
    if not isinstance(filters, list):
        raise ConnectorAclDenied("文档行级 ACL 需要 filters 为 JSON 数组")
    return json.dumps([*filters, _row_condition(rows)], ensure_ascii=False)


def _merge_report_filters(raw: Any, rows: FilterExpr) -> str:
    filters = _loads(raw, {})
    if isinstance(filters, list):
        return json.dumps([*filters, _row_condition(rows)], ensure_ascii=False)
    if not isinstance(filters, dict):
        raise ConnectorAclDenied("报表行级 ACL 需要 filters 为 JSON 对象或数组")
    if rows.op == "eq":
        out = dict(filters)
        out[rows.field] = rows.value
        return json.dumps(out, ensure_ascii=False)
    if rows.op == "in":
        values = rows.value if isinstance(rows.value, list) else [rows.value]
        out = dict(filters)
        out[rows.field] = values
        return json.dumps(out, ensure_ascii=False)
    raise ConnectorAclDenied("报表对象 filters 的行级 ACL 仅支持 eq / in")


def _merge_fields(raw: Any, fields: list[str]) -> str:
    requested = _loads(raw, None)
    if not requested:
        merged = list(fields)
    else:
        allowed = set(fields)
        merged = [str(item) for item in requested if str(item) in allowed]
        if not merged:
            raise ConnectorAclDenied("字段 ACL 与请求字段无交集")
    return json.dumps(merged, ensure_ascii=False)


def _filter_dict(result: dict[str, Any], fields: list[str]) -> dict[str, Any]:
    if fields == []:
        raise ConnectorAclDenied("字段 ACL 为拒绝")
    allowed = set(fields)
    return {key: value for key, value in result.items() if key in allowed}


def _row_match(row: dict[str, Any], rows: FilterExpr) -> bool:
    value = row.get(rows.field)
    if rows.op == "eq":
        return value == rows.value
    if rows.op == "ne":
        return value != rows.value
    if rows.op == "in":
        values = rows.value if isinstance(rows.value, list) else [rows.value]
        return value in values
    if rows.op == "contains":
        return str(rows.value) in str(value)
    try:
        left = float(value)  # type: ignore[arg-type]
        right = float(rows.value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    if rows.op == "gt":
        return left > right
    if rows.op == "ge":
        return left >= right
    if rows.op == "lt":
        return left < right
    if rows.op == "le":
        return left <= right
    return False


def _column_name(column: Any, index: int) -> str:
    if isinstance(column, dict):
        return str(column.get("fieldname") or column.get("label") or index)
    return str(index)


def _filter_report(
    result: dict[str, Any],
    rows: FilterExpr | None,
    fields: list[str] | None,
) -> dict[str, Any]:
    columns = result.get("columns") or []
    data = result.get("data") or []
    if not isinstance(data, list):
        return result
    names = [_column_name(col, idx) for idx, col in enumerate(columns)]
    if data and isinstance(data[0], list) and names:
        data = [dict(zip(names, row)) for row in data]
    if fields is not None:
        if fields == []:
            raise ConnectorAclDenied("字段 ACL 为拒绝")
        allowed = set(fields)
        if columns:
            columns = [
                col
                for idx, col in enumerate(columns)
                if _column_name(col, idx) in allowed
            ]
        data = [
            {key: value for key, value in row.items() if key in allowed}
            for row in data
            if isinstance(row, dict)
        ]
    if rows is not None:
        data = [row for row in data if isinstance(row, dict) and _row_match(row, rows)]
    return {
        **result,
        "columns": columns,
        "count": len(data),
        "data": data,
        "truncated": False,
    }


class ErpNextAclHook:
    """把 ``permission_acl`` 的 rows/fields 翻译到 ERPNext 工具参数/结果。"""

    async def before_call(self, ctx: ConnectorCallContext) -> ConnectorAclDecision | None:
        if not _enabled() or ctx.rule is None or ctx.tool not in _ERP_TOOLS:
            return None
        rows = ctx.rule.rows
        fields = ctx.rule.fields
        if fields == []:
            raise ConnectorAclDenied("字段 ACL 为拒绝")
        args = dict(ctx.arguments or {})
        if ctx.tool == "run_report":
            if rows is not None:
                args["filters"] = _merge_report_filters(args.get("filters", "{}"), rows)
        elif ctx.tool in ("list_documents", "search_documents", "count_documents"):
            if rows is not None:
                args["filters"] = _merge_doc_filters(args.get("filters", "[]"), rows)
            if fields is not None and ctx.tool != "count_documents":
                args["fields"] = _merge_fields(args.get("fields"), fields)
        return ConnectorAclDecision(arguments=args)

    async def after_call(self, ctx: ConnectorCallContext, result: Any) -> Any:
        if not _enabled() or ctx.rule is None or ctx.tool not in _ERP_TOOLS:
            return result
        rows = ctx.rule.rows
        fields = ctx.rule.fields
        if ctx.tool == "get_document" and isinstance(result, dict):
            if rows is not None and not _row_match(result, rows):
                raise ConnectorAclDenied(f"行级 ACL 拒绝：{rows.field} 不匹配")
            if fields is not None:
                return _filter_dict(result, fields)
        elif ctx.tool == "run_report" and isinstance(result, dict):
            return _filter_report(result, rows, fields)
        return result
