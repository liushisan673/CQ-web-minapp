"""W2 会话与聊天门面：响应对等、旧路径别名、跨租户拒绝、SSE 重放。"""

from __future__ import annotations

import json

import httpx
import pytest

from cangqing_product.bff import create_app

IDENTITY = {"x-cq-user": "dev", "x-cq-role": "admin", "x-cq-tenant-id": "default"}
SESSION = {
    "session_id": "s1",
    "project_id": "p1",
    "title": "新会话",
    "employee_id": "test",
    "created_at": "2026-12-08T00:00:00+00:00",
    "pinned_at": "",
    "message_count": 0,
}


@pytest.fixture(autouse=True)
def gateway_env(monkeypatch):
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("AICORE_JWT_SECRET", "test-secret")
    monkeypatch.delenv("CQ_KERNEL_URL", raising=False)
    monkeypatch.delenv("CQ_CHANNEL_URL", raising=False)


def _transport(calls: list[httpx.Request], *, status: int = 200, payload=None):
    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(status, json=payload if payload is not None else {"detail": "ok"})

    return httpx.MockTransport(handler)


async def _request(app, method: str, path: str, *, headers=None, json_body=None):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://bff") as client:
        return await client.request(
            method, path, headers=IDENTITY if headers is None else headers, json=json_body
        )


@pytest.mark.asyncio
async def test_project_sessions_list_and_create_forward_to_kernel():
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport(calls, payload={"items": [SESSION]}),
        channel_transport=_transport([]),
    )

    listed = await _request(app, "GET", "/api/projects/p1/sessions")
    created = await _request(app, "POST", "/api/projects/p1/sessions", json_body={})

    assert listed.status_code == 200
    assert listed.json() == {"items": [SESSION]}
    assert created.json() == {"items": [SESSION]}
    assert [call.method for call in calls] == ["GET", "POST"]
    assert [call.url.path for call in calls] == [
        "/projects/p1/sessions",
        "/projects/p1/sessions",
    ]
    assert calls[0].headers["x-cq-user"] == "dev"
    assert calls[0].headers["x-cq-role"] == "admin"
    assert calls[0].headers["x-cq-tenant-id"] == "default"


@pytest.mark.asyncio
async def test_session_messages_update_and_delete_forward_to_kernel():
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport(
            calls, payload={"session_id": "s1", "project_id": "p1", "items": []}
        ),
        channel_transport=_transport([]),
    )

    messages = await _request(app, "GET", "/api/sessions/s1/messages")
    updated = await _request(app, "PATCH", "/api/sessions/s1", json_body={"title": "改名"})
    deleted = await _request(app, "DELETE", "/api/sessions/s1")

    assert messages.json()["project_id"] == "p1"
    assert updated.status_code == 200
    assert deleted.status_code == 200
    assert [call.method for call in calls] == ["GET", "PATCH", "DELETE"]
    assert [call.url.path for call in calls] == [
        "/sessions/s1/messages",
        "/sessions/s1",
        "/sessions/s1",
    ]
    assert json.loads(calls[1].content) == {"title": "改名"}
    assert calls[1].headers["content-type"] == "application/json"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "upstream_path"),
    [
        ("GET", "/api/kernel/projects/p1/sessions", "/projects/p1/sessions"),
        ("POST", "/api/kernel/projects/p1/sessions", "/projects/p1/sessions"),
        ("GET", "/api/kernel/sessions/s1/messages", "/sessions/s1/messages"),
        ("PATCH", "/api/kernel/sessions/s1", "/sessions/s1"),
        ("DELETE", "/api/kernel/sessions/s1", "/sessions/s1"),
    ],
)
async def test_legacy_console_session_paths_are_aliases(method, path, upstream_path):
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport(calls, payload={"detail": "ok"}),
        channel_transport=_transport([]),
    )

    response = await _request(app, method, path, json_body={} if method == "PATCH" else None)

    assert response.status_code == 200
    assert calls[0].url.path == upstream_path
    assert calls[0].method == method


@pytest.mark.asyncio
async def test_chat_message_forwards_to_channel_with_body():
    calls: list[httpx.Request] = []
    payload = {
        "employee_id": "test",
        "session_id": "s1",
        "status": "completed",
        "final_text": "收到。",
        "event_count": 4,
    }
    app = create_app(
        kernel_transport=_transport([]),
        channel_transport=_transport(calls, payload=payload),
    )
    body = {
        "employee_id": "test",
        "chat_id": "s1",
        "user_id": "dev",
        "text": "你好",
        "session_id": "s1",
    }

    response = await _request(app, "POST", "/api/chat/message", json_body=body)

    assert response.status_code == 200
    assert response.json() == payload
    assert calls[0].url.path == "/channels/web/message"
    assert json.loads(calls[0].content) == body
    assert calls[0].headers["x-cq-tenant-id"] == "default"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "upstream_path"),
    [
        ("/api/chat/steer", "/channels/web/steer"),
        ("/api/chat/stop", "/channels/web/stop"),
        ("/api/chat/branch", "/channels/web/branch"),
        ("/api/chat/resume", "/channels/web/resume"),
    ],
)
async def test_chat_control_endpoints_forward_to_channel(path, upstream_path):
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport([]),
        channel_transport=_transport(calls, payload={"detail": "ok"}),
    )

    response = await _request(app, "POST", path, json_body={"session_id": "s1"})

    assert response.status_code == 200
    assert calls[0].url.path == upstream_path
    assert json.loads(calls[0].content) == {"session_id": "s1"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "upstream_path"),
    [
        ("/api/chat/state?session_id=s1", "/channels/web/state"),
        ("/api/channel/channels/web/state?session_id=s1", "/channels/web/state"),
        ("/api/channel/channels/web/message", "/channels/web/message"),
    ],
)
async def test_chat_state_and_legacy_channel_alias(path, upstream_path):
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport([]),
        channel_transport=_transport(calls, payload={"running": False, "queued": 0}),
    )

    method = "GET" if path.startswith("/api/chat/state") or "state" in path else "POST"
    response = await _request(
        app, method, path, json_body={"session_id": "s1"} if method == "POST" else None
    )

    assert response.status_code == 200
    assert calls[0].url.path == upstream_path
    if method == "GET":
        assert calls[0].url.params["session_id"] == "s1"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [403, 404])
async def test_cross_tenant_session_access_is_rejected(status):
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport(calls, status=status, payload={"detail": "会话不存在"}),
        channel_transport=_transport([]),
    )
    headers = {"x-cq-user": "eve", "x-cq-role": "member", "x-cq-tenant-id": "tenant-b"}

    response = await _request(app, "GET", "/api/sessions/s1/messages", headers=headers)

    assert response.status_code == status
    assert response.json() == {"detail": "会话不存在"}
    assert calls[0].headers["x-cq-tenant-id"] == "tenant-b"


@pytest.mark.asyncio
async def test_channel_unavailable_returns_502():
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("channel down", request=request)

    app = create_app(
        kernel_transport=_transport([]),
        channel_transport=httpx.MockTransport(handler),
    )

    response = await _request(app, "POST", "/api/chat/message", json_body={"text": "hi"})

    assert response.status_code == 502


@pytest.mark.asyncio
async def test_gateway_identity_is_required_for_sessions(monkeypatch):
    app = create_app(kernel_transport=_transport([]), channel_transport=_transport([]))

    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    missing = await _request(app, "GET", "/api/sessions/s1/messages", headers={})
    assert missing.status_code == 401

    spoofed = await _request(
        app,
        "GET",
        "/api/sessions/s1/messages",
        headers={"x-cq-user": "dev", "x-cq-role": "system"},
    )
    assert spoofed.status_code == 401


@pytest.mark.asyncio
async def test_run_event_replay_forwards_last_event_id():
    """断线重连只重放事件，不重新执行：Last-Event-ID 透传给 Core。"""
    core_calls: list[httpx.Request] = []
    kernel_calls: list[httpx.Request] = []

    async def core_handler(request: httpx.Request) -> httpx.Response:
        core_calls.append(request)
        if request.url.path == "/v1/runs/run-1":
            return httpx.Response(
                200, json={"run_id": "run-1", "status": "running", "conversation_id": "s1"}
            )
        if request.url.path == "/v1/runs/run-1/events":
            body = (
                'id: 4\nevent: model_delta\ndata: {"id": "4", "type": "model_delta", '
                '"run_id": "run-1", "seq": 4, "ts": "t", "data": {"text": "重放"}}\n\n'
            )
            return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "no"}})

    async def kernel_handler(request: httpx.Request) -> httpx.Response:
        kernel_calls.append(request)
        return httpx.Response(200, json={"session_id": "s1", "project_id": "p1", "items": []})

    app = create_app(
        core_transport=httpx.MockTransport(core_handler),
        kernel_transport=httpx.MockTransport(kernel_handler),
        channel_transport=_transport([]),
    )

    response = await _request(
        app,
        "GET",
        "/api/runs/run-1/events",
        headers={**IDENTITY, "Last-Event-ID": "3"},
    )

    assert response.status_code == 200
    assert "model_delta" in response.text
    assert "重放" in response.text
    stream_call = [call for call in core_calls if call.url.path == "/v1/runs/run-1/events"][0]
    assert stream_call.headers["Last-Event-ID"] == "3"
    assert [call.method for call in core_calls] == ["GET", "GET"]
