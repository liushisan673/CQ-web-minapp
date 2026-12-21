from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import time
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio

from cangqing_core.app import create_app
from cangqing_core.executor import ApprovalMockExecutor

TENANT_A = "00000000-0000-4000-8000-000000000001"
TENANT_B = "00000000-0000-4000-8000-000000000002"
SECRET = "test-secret"


def token(tenant: str = TENANT_A, scopes: list[str] | None = None) -> str:
    def b64(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    now = int(time.time())
    header = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = b64(json.dumps({
        "aud": "cangqing-core",
        "sub": "alice",
        "tenant_id": tenant,
        "actor_type": "user",
        "scopes": scopes or ["core.run", "core.read", "core.cancel", "core.resume"],
        "iat": now,
        "exp": now + 300,
    }).encode())
    sig = b64(hmac.new(SECRET.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest())
    return f"{header}.{payload}.{sig}"


def request_body(tenant: str = TENANT_A, message: str = "hello") -> dict:
    return {
        "tenant_id": tenant,
        "actor": {"type": "user", "id": "alice"},
        "permission_context": {"roles": ["member"]},
        "agent": {
            "id": "cangqing.employee.e_demo",
            "version": "current",
            "prompt_ref": "cangqing://employees/demo/prompt/current",
            "tools": [],
            "capabilities": ["chat"],
        },
        "conversation_id": "session-1",
        "input": {"message": message},
        "metadata": {"project_id": "project-1"},
    }


@pytest_asyncio.fixture
async def client():
    app = create_app(auth_secret=SECRET, heartbeat_seconds=0.05)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://core") as http:
        yield http
    await app.state.store.close()


def auth(tenant: str = TENANT_A) -> dict[str, str]:
    return {"Authorization": f"Bearer {token(tenant)}"}


async def create_run(client: httpx.AsyncClient, *, key: str | None = None) -> str:
    headers = auth()
    if key:
        headers["Idempotency-Key"] = key
    response = await client.post("/v1/runs", json=request_body(), headers=headers)
    assert response.status_code == 202, response.text
    return response.json()["run_id"]


async def read_sse(response: httpx.Response) -> list[dict]:
    events = []
    data_lines: list[str] = []
    async for line in response.aiter_lines():
        if line == "":
            if data_lines:
                raw = "\n".join(data_lines)
                data_lines = []
                if raw:
                    events.append(json.loads(raw))
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    return events


@pytest.mark.asyncio
async def test_health_and_authentication(client):
    assert (await client.get("/v1/health")).status_code == 200
    missing = await client.post("/v1/runs", json=request_body())
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "unauthorized"
    mismatch = await client.post(
        "/v1/runs", json=request_body(TENANT_A), headers=auth(TENANT_B)
    )
    assert mismatch.status_code == 403
    assert mismatch.json()["error"]["code"] == "tenant_mismatch"


@pytest.mark.asyncio
async def test_create_and_stream_lifecycle(client):
    run_id = await create_run(client)
    async with client.stream(
        "GET", f"/v1/runs/{run_id}/events", headers=auth()
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        events = await read_sse(response)
    types = [event["type"] for event in events]
    assert types[0] == "run_started"
    assert "model_delta" in types
    assert types[-1] == "run_finished"
    assert [event["seq"] for event in events] == list(range(len(events)))
    status = await client.get(f"/v1/runs/{run_id}", headers=auth())
    assert status.json()["status"] == "completed"


@pytest.mark.asyncio
async def test_sse_waits_for_finished_event_during_terminal_snapshot_window():
    app = create_app(auth_secret=SECRET, heartbeat_seconds=0.02)
    final_write_started = asyncio.Event()
    release_final_write = asyncio.Event()
    original_append = app.state.store.append

    async def delayed_final_append(run, event_type, data):
        if event_type == "run_finished":
            final_write_started.set()
            await release_final_write.wait()
        return await original_append(run, event_type, data)

    app.state.store.append = delayed_final_append
    import uvicorn

    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=0, log_level="error", lifespan="on"
    ))
    serve_task = asyncio.create_task(server.serve())
    try:
        for _ in range(200):
            if server.started:
                break
            await asyncio.sleep(0.01)
        assert server.started
        port = server.servers[0].sockets[0].getsockname()[1]
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as http:
            run_id = await create_run(http)
            await asyncio.wait_for(final_write_started.wait(), timeout=2)
            async with http.stream(
                "GET", f"/v1/runs/{run_id}/events", headers=auth()
            ) as response:
                assert response.status_code == 200
                reader = asyncio.create_task(read_sse(response))
                await asyncio.sleep(0.12)
                did_not_end_before_final_event = not reader.done()
                release_final_write.set()
                events = await asyncio.wait_for(reader, timeout=2)
            assert did_not_end_before_final_event
            assert events[-1]["type"] == "run_finished"
            assert [event["type"] for event in events].count("run_finished") == 1
    finally:
        release_final_write.set()
        server.should_exit = True
        await asyncio.wait_for(serve_task, timeout=5)
        await app.state.store.close()


@pytest.mark.asyncio
async def test_sse_last_event_id_replay(client):
    run_id = await create_run(client)
    first = await client.get(
        f"/v1/runs/{run_id}/events", headers=auth()
    )
    assert first.status_code == 200
    # ASGI TestClient buffers a non-streaming GET until the terminal event.
    # Decode its SSE body directly.
    events = []
    for block in first.text.strip().split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data:"):
                events.append(json.loads(line[5:].strip()))
    assert events
    after = events[0]["id"]
    replayed = await client.get(
        f"/v1/runs/{run_id}/events", headers={**auth(), "Last-Event-ID": after}
    )
    replay = [
        json.loads(line[5:].strip())
        for block in replayed.text.strip().split("\n\n")
        for line in block.splitlines()
        if line.startswith("data:")
    ]
    assert replay[0]["seq"] == 1
    assert replay[-1]["type"] == "run_finished"


@pytest.mark.asyncio
async def test_cross_tenant_run_is_404(client):
    run_id = await create_run(client)
    other = await client.get(f"/v1/runs/{run_id}", headers=auth(TENANT_B))
    assert other.status_code == 404
    assert other.json()["error"]["code"] == "run_not_found"
    cancel = await client.post(
        f"/v1/runs/{run_id}/cancel", json={}, headers=auth(TENANT_B)
    )
    assert cancel.status_code == 404


@pytest.mark.asyncio
async def test_create_idempotency_and_conflict(client):
    first = await client.post(
        "/v1/runs", json=request_body(), headers={**auth(), "Idempotency-Key": "create-key-1"}
    )
    second = await client.post(
        "/v1/runs", json=request_body(), headers={**auth(), "Idempotency-Key": "create-key-1"}
    )
    assert first.status_code == second.status_code == 202
    assert first.json()["run_id"] == second.json()["run_id"]
    changed = await client.post(
        "/v1/runs",
        json=request_body(message="different"),
        headers={**auth(), "Idempotency-Key": "create-key-1"},
    )
    assert changed.status_code == 409
    assert changed.json()["error"]["code"] == "idempotency_conflict"


@pytest.mark.asyncio
async def test_cancel_is_idempotent(client):
    run_id = await create_run(client)
    response = await client.post(
        f"/v1/runs/{run_id}/cancel", json={"reason": "user"}, headers=auth()
    )
    assert response.status_code == 200
    again = await client.post(
        f"/v1/runs/{run_id}/cancel", json={"reason": "user"}, headers=auth()
    )
    assert again.status_code == 200
    assert again.json()["status"] in {"cancelled", "completed"}


@pytest.mark.asyncio
async def test_sse_from_non_owner_instance_reads_shared_event_store(tmp_path):
    from cangqing_core.persistence import RunPersistence
    from cangqing_core.runtime import RunStore

    url = f"sqlite:///{(tmp_path / 'core-sse-two.db').as_posix()}"
    persistence_a = RunPersistence(url)
    persistence_b = RunPersistence(url)
    app_a = create_app(
        auth_secret=SECRET,
        persistence=persistence_a,
        instance_id="sse-a",
        heartbeat_seconds=0.05,
    )
    app_b = create_app(
        auth_secret=SECRET,
        persistence=persistence_b,
        instance_id="sse-b",
        heartbeat_seconds=0.05,
    )
    assert isinstance(app_a.state.store, RunStore)
    assert app_a.state.store.instance_id == "sse-a"
    assert app_b.state.store.instance_id == "sse-b"
    await app_a.state.store.initialize()
    await app_b.state.store.initialize()
    transport_a = httpx.ASGITransport(app=app_a)
    transport_b = httpx.ASGITransport(app=app_b)
    try:
        async with httpx.AsyncClient(transport=transport_a, base_url="http://a") as http_a:
            run_id = await create_run(http_a)
        async with httpx.AsyncClient(transport=transport_b, base_url="http://b") as http_b:
            async with asyncio.timeout(5):
                async with http_b.stream(
                    "GET", f"/v1/runs/{run_id}/events", headers=auth()
                ) as response:
                    assert response.status_code == 200
                    event_types = []
                    async for line in response.aiter_lines():
                        if line.startswith("data: "):
                            payload = json.loads(line[6:])
                            event_types.append(payload["type"])
                            if payload["type"] == "run_finished":
                                break
                    assert event_types[0] == "run_started"
                    assert event_types[-1] == "run_finished"
                    assert "run_finished" in event_types
    finally:
        await app_a.state.store.close()
        await app_b.state.store.close()


@pytest.mark.asyncio
async def test_sse_replay_after_terminal_closes_stream(tmp_path):
    """非 owner 在 run 已终态后连接，重放到 run_finished 后必须结束。"""
    from cangqing_core.persistence import RunPersistence

    url = f"sqlite:///{(tmp_path / 'core-sse-replay-terminal.db').as_posix()}"
    app_a = create_app(
        auth_secret=SECRET, persistence=RunPersistence(url),
        instance_id="replay-a", heartbeat_seconds=0.05,
    )
    app_b = create_app(
        auth_secret=SECRET, persistence=RunPersistence(url),
        instance_id="replay-b", heartbeat_seconds=0.05,
    )
    await app_a.state.store.initialize()
    await app_b.state.store.initialize()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_a), base_url="http://a"
        ) as http_a:
            run_id = await create_run(http_a)
        for _ in range(100):
            row = app_b.state.store.persistence.get_run(TENANT_A, run_id)
            if row and row["status"] == "completed":
                break
            await asyncio.sleep(0.01)
        assert row is not None and row["status"] == "completed"

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_b), base_url="http://b"
        ) as http_b:
            # 没有修复时这里会挂在 while 循环，timeout 让回归失败而不是卡死 CI。
            async with asyncio.timeout(2):
                async with http_b.stream(
                    "GET", f"/v1/runs/{run_id}/events", headers=auth()
                ) as response:
                    assert response.status_code == 200
                    types = []
                    async for line in response.aiter_lines():
                        if line.startswith("data: "):
                            types.append(json.loads(line[6:])["type"])
                    assert types[0] == "run_started"
                    assert types[-1] == "run_finished"
    finally:
        await app_a.state.store.close()
        await app_b.state.store.close()


@pytest.mark.asyncio
async def test_approval_resume_and_duplicate_conflict():
    app = create_app(
        auth_secret=SECRET,
        executor=ApprovalMockExecutor(),
        heartbeat_seconds=0.05,
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://core") as client:
        run_id = await create_run(client)
        for _ in range(50):
            status = await client.get(f"/v1/runs/{run_id}", headers=auth())
            if status.json()["status"] == "waiting_approval":
                break
            await __import__("asyncio").sleep(0.01)
        assert status.json()["status"] == "waiting_approval"
        assert status.json()["approval_id"] == "approval-1"
        body = {"approval_id": status.json()["approval_id"], "decision": "approved"}
        resumed = await client.post(
            f"/v1/runs/{run_id}/resume", json=body, headers=auth()
        )
        assert resumed.status_code == 202, resumed.text
        duplicate = await client.post(
            f"/v1/runs/{run_id}/resume", json=body, headers=auth()
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["error"]["code"] == "conflict"
    await app.state.store.close()


@pytest.mark.asyncio
async def test_steer_is_tenant_scoped_and_validates_message(client):
    run_id = await create_run(client)
    response = await client.post(
        f"/v1/runs/{run_id}/steer", json={"message": "补充要求"}, headers=auth(),
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "idle", "queued": 0}
    invalid = await client.post(
        f"/v1/runs/{run_id}/steer", json={"message": ""}, headers=auth(),
    )
    assert invalid.status_code == 422
    other_tenant = await client.post(
        f"/v1/runs/{run_id}/steer", json={"message": "越权"},
        headers={"Authorization": f"Bearer {token(TENANT_B)}"},
    )
    assert other_tenant.status_code == 404


@pytest.mark.asyncio
async def test_artifact_listing(client):
    # Inject through the public sink path using a dedicated executor below.
    from cangqing_core.executor import MockExecutor

    class ArtifactExecutor(MockExecutor):
        async def execute(self, context, sink):
            await sink.emit("run_started", {})
            await sink.artifact(file_id="file-1", path="report.docx", size=12)
            await sink.emit("run_finished", {"status": "completed"})

    app = create_app(auth_secret=SECRET, executor=ArtifactExecutor())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://core"
    ) as http:
        run_id = await create_run(http)
        for _ in range(50):
            response = await http.get(f"/v1/runs/{run_id}/artifacts", headers=auth())
            if response.json()["items"]:
                break
            await __import__("asyncio").sleep(0.01)
        assert response.json()["items"][0]["file_id"] == "file-1"
    await app.state.store.close()


@pytest.mark.asyncio
async def test_validation_error_uses_error_envelope(client):
    response = await client.post(
        "/v1/runs",
        json={**request_body(), "extra": True},
        headers=auth(),
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"
    assert response.headers["x-request-id"]
