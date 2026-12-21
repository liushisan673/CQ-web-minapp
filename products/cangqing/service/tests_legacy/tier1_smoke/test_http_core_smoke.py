"""Opt-in real TCP smoke: gateway -> BFF -> Core -> KernelRunner.

Run with ``CQ_RUN_HTTP_SMOKE=1``.  Uses isolated local ports, a temporary
SQLite database and MockChatModel; no real model credentials are required.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from cangqing_product.runtime.kernel.graph import import_pack, parse_pack_file
from cangqing_product.runtime.kernel.license import LicenseFacade
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.storage.db import Database

pytestmark = pytest.mark.skipif(
    os.environ.get("CQ_RUN_HTTP_SMOKE") != "1",
    reason="set CQ_RUN_HTTP_SMOKE=1 for real local process smoke",
)
ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests_legacy" / "fixtures" / "contract-reviewer"


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait(url: str) -> None:
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            if httpx.get(url, timeout=1.0, trust_env=False).status_code < 500:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"service did not become ready: {url}")


def test_gateway_bff_core_http_sse_and_project_messages(tmp_path):
    db_path = tmp_path / "http-smoke.db"
    data_dir = tmp_path / "data"
    db = Database(f"sqlite:///{db_path}")
    db.init()
    pack = parse_pack_file(FIXTURE / "pack.yaml")
    import_pack(pack, db, content_root=FIXTURE, license_facade=LicenseFacade.load_dev())
    projects = ProjectStore(db, data_root=data_dir)
    project = projects.create(
        name="HTTP 冒烟项目", employee_id="contract-reviewer", owner_id="admin"
    )
    session = projects.create_session(project["id"], "admin")
    db.close()

    kernel_port, core_port, bff_port, gateway_port = (_port() for _ in range(4))
    secret = "http-smoke-jwt-secret"
    base_env = os.environ.copy()
    base_env.update({
        "PYTHONPATH": os.pathsep.join([
            str(ROOT),
            str(ROOT.parents[2] / "packages" / "core"),
        ]),
        "CQ_DB_URL": f"sqlite:///{db_path}",
        "CQ_DATA_DIR": str(data_dir),
        "CQ_MASTER_KEY": "ab" * 32,
        "CQ_AUTH_ENABLED": "1",
        "CQ_AUTH_USERS": json.dumps({"admin": {"password": "smoke-pass", "role": "admin"}}),
        "CQ_SECRET_KEY": "http-smoke-session-secret",
        "CQ_TRUST_GATEWAY_HEADERS": "1",
        "AICORE_JWT_SECRET": secret,
        "AICORE_JWT_ISSUER": "cangqing-product",
        "AICORE_HEARTBEAT_SECONDS": "0.2",
        "CQ_KERNEL_URL": f"http://127.0.0.1:{kernel_port}",
        "AICORE_URL": f"http://127.0.0.1:{core_port}",
        "CQ_PRODUCT_URL": f"http://127.0.0.1:{bff_port}",
        "CQ_LOCAL": "1",
    })
    processes: list[subprocess.Popen] = []
    python = sys.executable
    try:
        # Kernel/gateway use the legacy package entry point; BFF and the Core
        # composition root have explicit module entry points.
        specs = [
            ([python, "-m", "cangqing_product.runtime.services", "kernel"], kernel_port, "CQ_PORT"),
            ([python, "-m", "cangqing_product.bff"], bff_port, "CANGQING_PRODUCT_PORT"),
            ([python, "-m", "cangqing_product.runtime.services.core_server"], core_port, "AICORE_PORT"),
            ([python, "-m", "cangqing_product.runtime.services", "gateway"], gateway_port, "CQ_PORT"),
        ]
        # Core needs the deterministic model without changing production model
        # selection.  Use a small -c launcher around the same factory.
        core_code = (
            "import uvicorn; "
            "from cangqing_product.runtime.services.core_server import create_service_app; "
            "from cangqing_product.runtime.kernel.llm.mock import MockChatModel; "
            f"uvicorn.run(create_service_app(kernel_model=MockChatModel()), "
            f"host='127.0.0.1', port={core_port}, log_level='info')"
        )
        for command, port, port_env in specs:
            env = base_env.copy()
            if port == core_port:
                command = [python, "-c", core_code]
            else:
                env[port_env] = str(port)
            processes.append(subprocess.Popen(
                command, cwd=ROOT, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            ))
        _wait(f"http://127.0.0.1:{kernel_port}/healthz")
        _wait(f"http://127.0.0.1:{core_port}/v1/health")
        _wait(f"http://127.0.0.1:{bff_port}/health")
        _wait(f"http://127.0.0.1:{gateway_port}/api/auth/me")

        with httpx.Client(
            base_url=f"http://127.0.0.1:{gateway_port}", timeout=30, trust_env=False
        ) as client:
            login = client.post("/api/auth/login", json={
                "username": "admin", "password": "smoke-pass"
            })
            assert login.status_code == 200, login.text
            created = client.post("/api/runs", json={
                "project_id": project["id"],
                "session_id": session["session_id"],
                "employee_id": "contract-reviewer",
                "message": "真实网关 HTTP/SSE 冒烟",
            }, headers={"Idempotency-Key": "http-smoke-create-1"})
            assert created.status_code == 202, created.text
            run_id = created.json()["run_id"]
            with client.stream("GET", f"/api/runs/{run_id}/events") as response:
                assert response.status_code == 200, response.read().decode()
                assert response.headers["content-type"].startswith("text/event-stream")
                types = []
                event_lines = []
                for line in response.iter_lines():
                    event_lines.append(line)
                    if line.startswith("event:"):
                        types.append(line.split(":", 1)[1].strip())
                    if "run_finished" in types:
                        break
                assert "run_started" in types, "\n".join(event_lines[-30:])
                assert "run_finished" in types, "\n".join(event_lines[-30:])
                if "error" in types:
                    raise AssertionError("\n".join(event_lines[-50:]))
            status = client.get(f"/api/runs/{run_id}")
            assert status.status_code == 200, status.text
            assert status.json()["status"] == "completed", status.text
            messages = client.get(
                f"/api/kernel/sessions/{session['session_id']}/messages"
            )
            assert messages.status_code == 200, messages.text
            roles = [item["role"] for item in messages.json()["items"]]
            assert roles == ["user", "assistant"], roles
    finally:
        for process in reversed(processes):
            process.terminate()
        for process in reversed(processes):
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            if process.returncode not in (0, -15):
                output = process.stdout.read() if process.stdout else ""
                print(output[-6000:])
