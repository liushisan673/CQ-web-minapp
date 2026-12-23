"""自研 ERPNext 只读 MCP stdio adapter。

不依赖 nanobot / MCP SDK；只实现工具子集：
- list_documents
- search_documents
- get_document
- count_documents
- run_report（只读报表）

环境变量：ERPNEXT_URL / ERPNEXT_API_KEY / ERPNEXT_API_SECRET
可选：ERPNEXT_TIMEOUT、ERPNEXT_ALLOWED_DOCTYPES（逗号分隔；不设则只拦截系统类 doctype）
可选：ERPNEXT_ALLOWED_REPORTS（逗号分隔；不设则只拦截系统/权限类报表）
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any
from urllib.parse import quote

import httpx

_PROTOCOL_VERSION = "2024-11-05"
_BLOCKED_DOCTYPE_PREFIXES = (
    "user", "role", "doctype", "report", "system", "core", "website",
    "email", "oauth", "token", "session", "integration",
)
#: 报表可能暴露权限/账号配置，默认按前缀拦截；可用 ERPNEXT_ALLOWED_REPORTS 收紧。
_BLOCKED_REPORT_PREFIXES = (
    "user", "role", "permission", "system", "token", "session", "oauth",
    "integration", "email", "website", "security",
)


class ERPNextError(RuntimeError):
    pass


class ERPNextClient:
    def __init__(self, base_url: str, api_key: str, api_secret: str, timeout: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout = timeout

    @classmethod
    def from_env(cls) -> "ERPNextClient":
        url = os.environ.get("ERPNEXT_URL", "").strip()
        key = os.environ.get("ERPNEXT_API_KEY", "").strip()
        secret = os.environ.get("ERPNEXT_API_SECRET", "").strip()
        if not url or not key or not secret:
            raise ERPNextError("ERPNext 未配置 ERPNEXT_URL / ERPNEXT_API_KEY / ERPNEXT_API_SECRET")
        try:
            timeout = float(os.environ.get("ERPNEXT_TIMEOUT", "30"))
        except ValueError:
            timeout = 30.0
        return cls(url, key, secret, timeout)

    def request(self, method: str, path: str, *, params: dict[str, Any] | None = None, data: dict[str, Any] | None = None) -> Any:
        headers = {
            "Authorization": f"token {self.api_key}:{self.api_secret}",
            "Accept": "application/json",
        }
        try:
            with httpx.Client(base_url=self.base_url, headers=headers, timeout=self.timeout, follow_redirects=True) as client:
                resp = client.request(method, path, params=params, data=data)
        except httpx.HTTPError as e:
            raise ERPNextError(f"ERPNext 请求失败: {type(e).__name__}") from e
        if resp.status_code >= 400:
            raise ERPNextError(f"ERPNext 返回 HTTP {resp.status_code}: {resp.text[:300]}")
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError as e:
            raise ERPNextError("ERPNext 返回了非 JSON 响应") from e

    def list_documents(self, doctype: str, filters: Any, fields: Any, limit: int, order_by: str) -> dict[str, Any]:
        _check_doctype(doctype)
        limit = max(1, min(int(limit), 100))
        payload = self.request(
            "GET",
            f"/api/resource/{quote(doctype, safe='')}",
            params={
                "filters": _json_param(filters, []),
                "fields": _json_param(fields, ["name"]),
                "limit_page_length": limit,
                "order_by": order_by or "modified desc",
            },
        )
        rows = payload.get("data", []) if isinstance(payload, dict) else []
        return {"doctype": doctype, "count": len(rows), "data": rows}

    def search_documents(self, doctype: str, query: str, filters: Any, fields: Any, limit: int) -> dict[str, Any]:
        filters_list = _parse_json(filters, [])
        if not isinstance(filters_list, list):
            raise ERPNextError("filters 必须是 JSON 数组")
        if query.strip():
            escaped = query.strip().replace("%", "").replace("_", "")
            filters_list = [*filters_list, ["name", "like", f"%{escaped}%"]]
        return self.list_documents(doctype, filters_list, _parse_json(fields, ["name"]), limit, "modified desc")

    def get_document(self, doctype: str, name: str) -> Any:
        _check_doctype(doctype)
        if not name.strip():
            raise ERPNextError("name 不能为空")
        payload = self.request("GET", f"/api/resource/{quote(doctype, safe='')}/{quote(name, safe='')}")
        return payload.get("data", payload) if isinstance(payload, dict) else payload

    def count_documents(self, doctype: str, filters: Any) -> dict[str, Any]:
        _check_doctype(doctype)
        payload = self.request(
            "GET",
            "/api/method/frappe.client.get_count",
            params={"doctype": doctype, "filters": _json_param(filters, [])},
        )
        return {"doctype": doctype, "count": payload.get("message", 0) if isinstance(payload, dict) else 0}

    def run_report(self, report_name: str, filters: Any, limit: int = 100) -> dict[str, Any]:
        """运行 ERPNext Query Report（只读）。

        Frappe 接口：``GET /api/method/frappe.desk.query_report.run``。
        ``result`` 可能是二维数组（配 ``columns``），统一转成对象数组返回。
        """
        _check_report(report_name)
        limit = max(1, min(int(limit), 1000))
        payload = self.request(
            "GET",
            "/api/method/frappe.desk.query_report.run",
            params={
                "report_name": report_name,
                "filters": _json_param(filters, {}),
                "ignore_prepared_report": 1,
            },
        )
        message = payload.get("message", payload) if isinstance(payload, dict) else {}
        if not isinstance(message, dict):
            return {"report": report_name, "columns": [], "count": 0, "data": []}
        columns = message.get("columns") or []
        rows = message.get("result") or []
        if not isinstance(rows, list):
            rows = []
        if rows and isinstance(rows[0], list) and isinstance(columns, list):
            names = [
                str(col.get("fieldname") or col.get("label") or idx)
                if isinstance(col, dict) else str(idx)
                for idx, col in enumerate(columns)
            ]
            rows = [dict(zip(names, row)) for row in rows]
        total = len(rows)
        return {
            "report": report_name,
            "columns": columns,
            "count": total,
            "data": rows[:limit],
            "truncated": total > limit,
        }


def _parse_json(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError as e:
            raise ERPNextError(f"JSON 参数不合法: {e}") from e
    return value


def _json_param(value: Any, default: Any) -> str:
    return json.dumps(_parse_json(value, default), ensure_ascii=False, separators=(",", ":"))


def _check_doctype(doctype: str) -> None:
    dtype = (doctype or "").strip()
    if not dtype or len(dtype) > 140 or any(ch in dtype for ch in "\r\n"):
        raise ERPNextError("doctype 不合法")
    allow_raw = os.environ.get("ERPNEXT_ALLOWED_DOCTYPES", "").strip()
    if allow_raw:
        allowed = {x.strip().lower() for x in allow_raw.split(",") if x.strip()}
        if dtype.lower() not in allowed:
            raise ERPNextError(f"doctype 不在允许清单: {dtype}")
        return
    if dtype.lower().startswith(_BLOCKED_DOCTYPE_PREFIXES):
        raise ERPNextError(f"doctype 属于系统对象，拒绝只读查询: {dtype}")


def _check_report(report_name: str) -> None:
    name = (report_name or "").strip()
    if not name or len(name) > 140 or any(ch in name for ch in "\r\n"):
        raise ERPNextError("report_name 不合法")
    allow_raw = os.environ.get("ERPNEXT_ALLOWED_REPORTS", "").strip()
    if allow_raw:
        allowed = {x.strip().lower() for x in allow_raw.split(",") if x.strip()}
        if name.lower() not in allowed:
            raise ERPNextError(f"报表不在允许清单: {name}")
        return
    if name.lower().startswith(_BLOCKED_REPORT_PREFIXES):
        raise ERPNextError(f"报表属于系统/权限对象，拒绝只读运行: {name}")


TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_documents",
        "description": "查询 ERPNext 单据列表（只读）。filters/fields 传 JSON 字符串。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "doctype": {"type": "string"},
                "filters": {"type": "string", "description": "JSON 数组，如 [[\"status\",\"=\",\"Open\"]]"},
                "fields": {"type": "string", "description": "JSON 数组，如 [\"name\",\"customer_name\"]"},
                "limit": {"type": "integer", "default": 20},
                "order_by": {"type": "string", "default": "modified desc"},
            },
            "required": ["doctype"],
        },
    },
    {
        "name": "search_documents",
        "description": "按关键字搜索 ERPNext 单据（只读，按 name like 匹配）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "doctype": {"type": "string"},
                "query": {"type": "string"},
                "filters": {"type": "string", "default": "[]"},
                "fields": {"type": "string", "default": "[\"name\"]"},
                "limit": {"type": "integer", "default": 20},
            },
            "required": ["doctype"],
        },
    },
    {
        "name": "get_document",
        "description": "读取一条 ERPNext 单据的全部字段（只读）。",
        "inputSchema": {
            "type": "object",
            "properties": {"doctype": {"type": "string"}, "name": {"type": "string"}},
            "required": ["doctype", "name"],
        },
    },
    {
        "name": "count_documents",
        "description": "统计 ERPNext 单据数量（只读）。",
        "inputSchema": {
            "type": "object",
            "properties": {"doctype": {"type": "string"}, "filters": {"type": "string", "default": "[]"}},
            "required": ["doctype"],
        },
    },
    {
        "name": "run_report",
        "description": "运行 ERPNext 报表（只读，Query Report）。filters 传 JSON 对象/数组。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "report_name": {"type": "string"},
                "filters": {"type": "string", "default": "{}"},
                "limit": {"type": "integer", "default": 100, "description": "最多返回行数，1–1000"},
            },
            "required": ["report_name"],
        },
    },
]


def _dispatch(name: str, args: dict[str, Any]) -> Any:
    client = ERPNextClient.from_env()
    if name == "list_documents":
        return client.list_documents(
            str(args.get("doctype") or ""),
            args.get("filters", "[]"),
            args.get("fields", '["name"]'),
            int(args.get("limit") or 20),
            str(args.get("order_by") or "modified desc"),
        )
    if name == "search_documents":
        return client.search_documents(
            str(args.get("doctype") or ""),
            str(args.get("query") or ""),
            args.get("filters", "[]"),
            args.get("fields", '["name"]'),
            int(args.get("limit") or 20),
        )
    if name == "get_document":
        return client.get_document(str(args.get("doctype") or ""), str(args.get("name") or ""))
    if name == "count_documents":
        return client.count_documents(str(args.get("doctype") or ""), args.get("filters", "[]"))
    if name == "run_report":
        return client.run_report(
            str(args.get("report_name") or ""),
            args.get("filters", "{}"),
            int(args.get("limit") or 100),
        )
    raise ERPNextError(f"未知工具: {name}")


def _send(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _result(req_id: Any, data: Any, *, error: bool = False) -> None:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    _send({
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {"content": [{"type": "text", "text": text}], "isError": error},
    })


def main() -> None:
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        method = req.get("method")
        req_id = req.get("id")
        if method == "initialize":
            _send({"jsonrpc": "2.0", "id": req_id, "result": {
                "protocolVersion": _PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "cangqing-erpnext", "version": "0.2.0"},
            }})
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            params = req.get("params") or {}
            name = str(params.get("name") or "")
            args = params.get("arguments") or {}
            try:
                _result(req_id, _dispatch(name, args if isinstance(args, dict) else {}))
            except Exception as e:  # noqa: BLE001 - 工具错误回给客户端，不泄密
                _result(req_id, f"{type(e).__name__}: {e}", error=True)
        elif req_id is not None:
            _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "method not found"}})


if __name__ == "__main__":
    main()
