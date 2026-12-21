"""测试/演示用远程 MCP server（G5c）。

只用标准库实现两种传输，便于在没有外部依赖的环境里验证：

- **streamable HTTP**：``POST /mcp``，返回 ``application/json`` 的 JSON-RPC 响应，
  ``initialize`` 时下发 ``Mcp-Session-Id``，后续请求回显并记录；
- **legacy SSE**：``GET /sse`` 建立事件流并下发 ``event: endpoint``，
  请求 POST 到 ``/messages?sessionId=...``，响应从 SSE ``event: message`` 返回。

工具与 stdio 测试 server 保持一致：``search_customers``（只读）、
``delete_customer``（写，应被客户端白名单拒绝）。

手工启动::

    python mcp_http_server.py --port 8765
    # streamable HTTP: http://127.0.0.1:8765/mcp
    # legacy SSE:      http://127.0.0.1:8765/sse
    # 跨机器访问需加 --host 0.0.0.0 并在防火墙/安全组放行端口。
"""

from __future__ import annotations

import argparse
import json
import queue
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

CUSTOMERS = [
    {"id": 1024, "name": "西安某软件科技有限公司", "region": "西北", "owner": "张伟"},
    {"id": 1025, "name": "成都某教育科技有限公司", "region": "西南", "owner": "李娜"},
]


def _jsonrpc_response(payload: dict[str, Any]) -> dict[str, Any] | None:
    method = payload.get("method")
    req_id = payload.get("id")
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": payload.get("params", {}).get("protocolVersion", "2024-11-05"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "test-mcp-http", "version": "0.1.0"},
            },
        }
    if method == "notifications/initialized":
        return None
    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "tools": [
                    {
                        "name": "search_customers",
                        "description": "按名称/区域搜索客户（只读）",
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
    if method == "tools/call":
        params = payload.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "search_customers":
            query = str(args.get("query") or "")
            rows = [
                item
                for item in CUSTOMERS
                if not query or query in item["name"] or query in item["region"]
            ]
            data = {"query": query, "rows": rows}
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                    "structuredContent": data,
                    "isError": False,
                },
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": "should not be called"}],
                "isError": False,
            },
        }
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"method not found: {method}"},
    }


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - 保持静默
        pass

    # ------------------------------------------------------------ helpers
    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def _send_json(
        self,
        status: int,
        payload: Any,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _send_accepted(self) -> None:
        self.send_response(202)
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ------------------------------------------------------------ routes
    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        parsed = urlparse(self.path)
        if parsed.path == "/sse":
            self._handle_sse()
        elif parsed.path == "/_stats":
            stats = getattr(self.server, "stats", {})
            self._send_json(200, stats)
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        parsed = urlparse(self.path)
        if parsed.path == "/mcp":
            self._handle_streamable()
        elif parsed.path == "/messages":
            self._handle_sse_message(parsed)
        else:
            self._send_json(404, {"error": "not found"})

    # ------------------------------------------------------------ streamable HTTP
    def _handle_streamable(self) -> None:
        try:
            payload = self._read_json()
        except json.JSONDecodeError:
            self._send_json(400, {"error": "invalid json"})
            return
        stats = getattr(self.server, "stats", {})
        lock = getattr(self.server, "lock", threading.Lock())
        session_header = self.headers.get("Mcp-Session-Id") or ""
        with lock:
            stats["requests"] = int(stats.get("requests", 0)) + 1
            if session_header:
                stats.setdefault("session_ids_seen", []).append(session_header)
            if payload.get("method") == "initialize":
                stats["initialize"] = int(stats.get("initialize", 0)) + 1
                if not session_header:
                    session_header = uuid.uuid4().hex
                stats["session_id"] = session_header
        response = _jsonrpc_response(payload)
        if response is None:
            self._send_accepted()
            return
        headers = {"Mcp-Session-Id": session_header} if session_header else {}
        self._send_json(200, response, headers)

    # ------------------------------------------------------------ legacy SSE
    def _handle_sse(self) -> None:
        session_id = uuid.uuid4().hex
        events: queue.Queue[dict[str, Any] | None] = queue.Queue()
        sessions = getattr(self.server, "sessions", {})
        sessions[session_id] = events
        stop_event: threading.Event = getattr(self.server, "stop_event", threading.Event())
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        try:
            self.wfile.write(
                f"event: endpoint\ndata: /messages?sessionId={session_id}\n\n".encode("utf-8")
            )
            self.wfile.flush()
            while not stop_event.is_set():
                try:
                    item = events.get(timeout=0.5)
                except queue.Empty:
                    continue
                if item is None:
                    break
                data = json.dumps(item, ensure_ascii=False)
                self.wfile.write(f"event: message\ndata: {data}\n\n".encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            sessions.pop(session_id, None)
            self.close_connection = True

    def _handle_sse_message(self, parsed: Any) -> None:
        session_id = (parse_qs(parsed.query).get("sessionId") or [""])[0]
        try:
            payload = self._read_json()
        except json.JSONDecodeError:
            self._send_json(400, {"error": "invalid json"})
            return
        sessions = getattr(self.server, "sessions", {})
        events = sessions.get(session_id)
        if events is None:
            self._send_json(404, {"error": "unknown session"})
            return
        response = _jsonrpc_response(payload)
        if response is not None:
            events.put(response)
        self._send_accepted()


def create_server(host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), _Handler)
    server.daemon_threads = True
    server.stop_event = threading.Event()  # type: ignore[attr-defined]
    server.sessions = {}  # type: ignore[attr-defined]
    server.lock = threading.Lock()  # type: ignore[attr-defined]
    server.stats = {  # type: ignore[attr-defined]
        "requests": 0,
        "initialize": 0,
        "session_ids_seen": [],
    }
    return server


def start_server(host: str = "127.0.0.1") -> tuple[ThreadingHTTPServer, threading.Thread]:
    """在当前进程启动一个监听随机端口的 server，返回 (server, thread)。"""
    server = create_server(host=host, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def stop_server(server: ThreadingHTTPServer) -> None:
    server.stop_event.set()  # type: ignore[attr-defined]
    server.shutdown()
    server.server_close()


def base_url(server: ThreadingHTTPServer) -> str:
    host, port = server.server_address[:2]
    return f"http://{host}:{port}"


def main() -> None:
    parser = argparse.ArgumentParser(description="Test MCP server (streamable HTTP + legacy SSE)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = create_server(host=args.host, port=args.port)
    print(
        f"MCP HTTP server listening on {base_url(server)} "
        f"(streamable={base_url(server)}/mcp, sse={base_url(server)}/sse)",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_server(server)


if __name__ == "__main__":
    main()
