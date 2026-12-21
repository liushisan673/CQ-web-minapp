"""测试用最小 MCP stdio server（不依赖 mcp SDK）。

只实现 initialize / tools/list / tools/call 的 newline-delimited JSON-RPC。
"""

from __future__ import annotations

import json
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.stdin.reconfigure(encoding="utf-8")


def send(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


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
                        "serverInfo": {"name": "test-crm", "version": "1.0"},
                    },
                }
            )
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "tools": [
                            {
                                "name": "search_customers",
                                "description": "按名称搜索客户（只读）",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {"query": {"type": "string"}},
                                    "required": ["query"],
                                },
                            },
                            {
                                "name": "delete_customer",
                                "description": "删除客户（写操作，应被拒绝）",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {"customer_id": {"type": "string"}},
                                    "required": ["customer_id"],
                                },
                            },
                        ]
                    },
                }
            )
        elif method == "tools/call":
            params = req.get("params") or {}
            name = params.get("name")
            args = params.get("arguments") or {}
            if name == "search_customers":
                data = {"query": args.get("query"), "rows": [{"id": 1024, "name": "西安某软件科技有限公司"}]}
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
            elif name == "delete_customer":
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"content": [{"type": "text", "text": "should not be called"}], "isError": False},
                    }
                )
            else:
                send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "unknown tool"}})
        elif req_id is not None:
            send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "method not found"}})


if __name__ == "__main__":
    main()
