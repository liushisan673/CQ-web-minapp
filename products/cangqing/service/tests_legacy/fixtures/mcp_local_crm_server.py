"""本地真实 CRM MCP stdio server（G3.4 连接器联调/测试用）。

不是固定返回的 mock：数据来自 ``CRM_DB_PATH`` 指向的 SQLite 文件，
工具按 SQL 查询真实业务表。只实现 initialize / tools/list / tools/call
的 newline-delimited JSON-RPC，避免把 MCP SDK 依赖带进运行时。
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.stdin.reconfigure(encoding="utf-8")

_DB_PATH = os.environ.get("CRM_DB_PATH", "")


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(_DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _search_customers(query: str) -> dict:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, name, region, owner FROM customers "
            "WHERE name LIKE ? ORDER BY id LIMIT 20",
            (f"%{query}%",),
        ).fetchall()
    return {"query": query, "rows": [dict(row) for row in rows]}


def _get_customer(customer_id: str) -> dict:
    with _connect() as conn:
        row = conn.execute(
            "SELECT id, name, region, owner FROM customers WHERE id = ?",
            (customer_id,),
        ).fetchone()
    return {"customer": dict(row) if row else None}


def send(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _tools() -> list[dict]:
    return [
        {
            "name": "customer_search",
            "description": "按客户名称搜索客户（只读）",
            "inputSchema": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
        {
            "name": "search_customers",
            "description": "按客户名称搜索客户（只读，customer_search 的别名）",
            "inputSchema": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
        {
            "name": "get_customer",
            "description": "按客户编号读取客户（只读）",
            "inputSchema": {
                "type": "object",
                "properties": {"customer_id": {"type": "string"}},
                "required": ["customer_id"],
            },
        },
        {
            "name": "delete_customer",
            "description": "删除客户（写操作，应被只读白名单拒绝）",
            "inputSchema": {
                "type": "object",
                "properties": {"customer_id": {"type": "string"}},
                "required": ["customer_id"],
            },
        },
    ]


def main() -> None:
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
            send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "local-crm", "version": "1.0"},
                    },
                }
            )
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": _tools()}})
        elif method == "tools/call":
            params = req.get("params") or {}
            name = params.get("name")
            args = params.get("arguments") or {}
            try:
                if name in ("customer_search", "search_customers"):
                    data = _search_customers(str(args.get("query") or ""))
                elif name == "get_customer":
                    data = _get_customer(str(args.get("customer_id") or ""))
                elif name == "delete_customer":
                    data = {"error": "write tool must not be called"}
                else:
                    send(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {"code": -32601, "message": "unknown tool"},
                        }
                    )
                    continue
            except Exception as exc:  # noqa: BLE001 - 业务错误回传给调用方
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": str(exc)}],
                            "isError": True,
                        },
                    }
                )
                continue
            send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                        "isError": False,
                    },
                }
            )
        elif req_id is not None:
            send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": "method not found"},
                }
            )


if __name__ == "__main__":
    main()
