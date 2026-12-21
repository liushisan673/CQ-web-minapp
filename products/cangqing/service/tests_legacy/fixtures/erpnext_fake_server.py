"""测试/演示用 ERPNext 只读 API（G5d）。

只实现 adapter 用到的只读端点：

- ``GET /api/resource/<doctype>``：单据列表（支持 filters/fields/limit）
- ``GET /api/resource/<doctype>/<name>``：单据详情
- ``GET /api/method/frappe.client.get_count``：计数
- ``GET /api/method/frappe.desk.query_report.run``：Query Report

认证：要求 ``Authorization: token <key>:<secret>``，默认 key/secret 为
``test-key`` / ``test-secret``（可用 --api-key/--api-secret 覆盖）。

手工启动::

    python erpnext_fake_server.py --port 8090
    # ERPNEXT_URL=http://127.0.0.1:8090
    # ERPNEXT_API_KEY=test-key
    # ERPNEXT_API_SECRET=test-secret
"""

from __future__ import annotations

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

API_KEY = "test-key"
API_SECRET = "test-secret"

CUSTOMERS = [
    {"name": "CUST-001", "customer_name": "西安某软件科技有限公司", "region": "西北", "owner": "张伟"},
    {"name": "CUST-002", "customer_name": "成都某教育科技有限公司", "region": "西南", "owner": "李娜"},
]
REPORT_COLUMNS = [
    {"fieldname": "name", "label": "单据", "fieldtype": "Link"},
    {"fieldname": "customer", "label": "客户", "fieldtype": "Data"},
    {"fieldname": "region", "label": "区域", "fieldtype": "Data"},
    {"fieldname": "amount", "label": "金额", "fieldtype": "Currency"},
]
REPORT_ROWS = [
    ["SI-001", "西安某软件科技有限公司", "西北", 1000.0],
    ["SI-002", "成都某教育科技有限公司", "西南", 2000.0],
]


def _parse_filters(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def _match(row: dict[str, Any], filters: Any) -> bool:
    if not isinstance(filters, list):
        return True
    for item in filters:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        field, op, value = item[0], item[1], item[2]
        left = row.get(field)
        if op == "=" and left != value:
            return False
        if op == "!=" and left == value:
            return False
        if op == "in" and left not in (value if isinstance(value, list) else [value]):
            return False
    return True


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def _authorized(self) -> bool:
        auth = self.headers.get("Authorization", "")
        return auth == f"token {API_KEY}:{API_SECRET}"

    def _send_json(self, status: int, payload: Any) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _unauthorized(self) -> None:
        self._send_json(401, {"exc_type": "AuthenticationError", "message": "Invalid token"})

    def do_GET(self) -> None:  # noqa: N802
        if not self._authorized():
            self._unauthorized()
            return
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        stats = getattr(self.server, "stats", {})
        lock = getattr(self.server, "lock", threading.Lock())
        with lock:
            stats["requests"] = int(stats.get("requests", 0)) + 1
            stats["last_path"] = parsed.path
            stats["last_query"] = {k: v[-1] for k, v in query.items()}

        if parsed.path == "/api/method/frappe.desk.query_report.run":
            report = (query.get("report_name") or [""])[-1]
            filters = _parse_filters((query.get("filters") or [""])[-1], {})
            rows = [dict(zip([c["fieldname"] for c in REPORT_COLUMNS], row)) for row in REPORT_ROWS]
            if isinstance(filters, dict):
                for key, value in filters.items():
                    values = value if isinstance(value, list) else [value]
                    rows = [row for row in rows if row.get(key) in values]
            elif isinstance(filters, list):
                rows = [row for row in rows if _match(row, filters)]
            message = {
                "columns": REPORT_COLUMNS,
                "result": [[row[c["fieldname"]] for c in REPORT_COLUMNS] for row in rows],
            }
            self._send_json(200, {"message": message, "report_name": report})
            return

        if parsed.path == "/api/method/frappe.client.get_count":
            doctype = (query.get("doctype") or [""])[-1]
            filters = _parse_filters((query.get("filters") or [""])[-1], [])
            rows = CUSTOMERS if doctype == "Customer" else []
            count = sum(1 for row in rows if _match(row, filters))
            self._send_json(200, {"message": count})
            return

        if parsed.path.startswith("/api/resource/"):
            rest = unquote(parsed.path[len("/api/resource/") :])
            parts = [part for part in rest.split("/") if part]
            if not parts:
                self._send_json(404, {"message": "not found"})
                return
            doctype = parts[0]
            rows = CUSTOMERS if doctype == "Customer" else []
            if len(parts) > 1:
                name = parts[1]
                for row in rows:
                    if row["name"] == name:
                        self._send_json(200, {"data": row})
                        return
                self._send_json(404, {"message": "not found"})
                return
            filters = _parse_filters((query.get("filters") or [""])[-1], [])
            fields_raw = _parse_filters((query.get("fields") or [""])[-1], ["name"])
            rows = [row for row in rows if _match(row, filters)]
            fields = [str(x) for x in fields_raw] if isinstance(fields_raw, list) else ["name"]
            rows = [{field: row.get(field) for field in fields} for row in rows]
            try:
                limit = int((query.get("limit_page_length") or ["20"])[-1])
            except ValueError:
                limit = 20
            self._send_json(200, {"data": rows[: max(1, min(limit, 100))]})
            return

        self._send_json(404, {"message": "not found"})


def create_server(host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), _Handler)
    server.daemon_threads = True
    server.lock = threading.Lock()  # type: ignore[attr-defined]
    server.stats = {"requests": 0}  # type: ignore[attr-defined]
    return server


def start_server(host: str = "127.0.0.1") -> tuple[ThreadingHTTPServer, threading.Thread]:
    server = create_server(host=host, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def stop_server(server: ThreadingHTTPServer) -> None:
    server.shutdown()
    server.server_close()


def base_url(server: ThreadingHTTPServer) -> str:
    host, port = server.server_address[:2]
    return f"http://{host}:{port}"


def main() -> None:
    global API_KEY, API_SECRET
    parser = argparse.ArgumentParser(description="Fake ERPNext read-only API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--api-key", default=API_KEY)
    parser.add_argument("--api-secret", default=API_SECRET)
    args = parser.parse_args()
    API_KEY, API_SECRET = args.api_key, args.api_secret
    server = create_server(host=args.host, port=args.port)
    print(
        f"Fake ERPNext listening on {base_url(server)} "
        f"(key={API_KEY}, secret={API_SECRET})",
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
