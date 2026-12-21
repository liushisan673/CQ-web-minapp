"""W5 渠道/渠道账号/连接器门面：路径转发、旧路径别名、错误透传。"""

from __future__ import annotations

import httpx
import pytest

from cangqing_product.bff import create_app

IDENTITY = {"x-cq-user": "dev", "x-cq-role": "admin", "x-cq-tenant-id": "default"}
MEMBER = {"x-cq-user": "eve", "x-cq-role": "member", "x-cq-tenant-id": "default"}


@pytest.fixture(autouse=True)
def gateway_env(monkeypatch):
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("AICORE_JWT_SECRET", "test-secret")
    monkeypatch.delenv("CQ_KERNEL_URL", raising=False)
    monkeypatch.delenv("CQ_CHANNEL_URL", raising=False)


def _transport(calls: list[httpx.Request], *, status: int = 200, payload=None):
    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            status, json=payload if payload is not None else {"detail": "ok"}
        )

    return httpx.MockTransport(handler)


def _app(calls: list[httpx.Request], *, status: int = 200, payload=None):
    transport = _transport(calls, status=status, payload=payload)
    return create_app(channel_transport=transport, kernel_transport=transport)


async def _request(app, method: str, path: str, *, headers=None, json_body=None):
    transport = httpx.ASGITransport(app=app)
    merged = IDENTITY if headers is None else headers
    async with httpx.AsyncClient(transport=transport, base_url="http://bff") as client:
        return await client.request(
            method, path, headers=merged, json=json_body
        )


@pytest.mark.asyncio
async def test_channel_list_and_alias():
    calls: list[httpx.Request] = []
    payload = {"channels": [{"name": "web", "enabled": True}], "accounts": []}
    app = _app(calls, payload=payload)

    modern = await _request(app, "GET", "/api/channels")
    alias = await _request(app, "GET", "/api/kernel/channels")

    assert modern.status_code == 200
    assert modern.json() == alias.json() == payload
    assert [call.url.path for call in calls] == ["/channels", "/channels"]
    assert calls[0].headers["x-cq-tenant-id"] == "default"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "upstream_path"),
    [
        ("PUT", "/api/channels/feishu/config", "/channels/feishu/config"),
        ("GET", "/api/channels/wecom/callback", "/channels/wecom/callback"),
        ("POST", "/api/channels/wecom/callback", "/channels/wecom/callback"),
        ("POST", "/api/channels/feishu/callback", "/channels/feishu/callback"),
        ("POST", "/api/channels/feishu/messages", "/channels/feishu/messages"),
        ("GET", "/api/channel-messages", "/channel-messages"),
        (
            "POST",
            "/api/channel-messages/m1/retry",
            "/channel-messages/m1/retry",
        ),
        (
            "POST",
            "/api/channels/feishu/connect/start",
            "/channels/feishu/connect/start",
        ),
        (
            "POST",
            "/api/channels/feishu/connect/poll",
            "/channels/feishu/connect/poll",
        ),
        (
            "POST",
            "/api/channels/feishu/connect/cancel",
            "/channels/feishu/connect/cancel",
        ),
        ("PUT", "/api/channel-identities/bind", "/channel-identities/bind"),
        ("POST", "/api/channel-org/sync/wecom", "/channel-org/sync/wecom"),
        ("POST", "/api/channel-accounts", "/channel-accounts"),
        ("PATCH", "/api/channel-accounts/acc-1", "/channel-accounts/acc-1"),
        ("DELETE", "/api/channel-accounts/acc-1", "/channel-accounts/acc-1"),
        ("POST", "/api/connectors", "/connectors"),
        ("PUT", "/api/connectors/files", "/connectors/files"),
        ("DELETE", "/api/connectors/files", "/connectors/files"),
        ("POST", "/api/connectors/files/test", "/connectors/files/test"),
    ],
)
async def test_channel_management_paths(method, path, upstream_path):
    calls: list[httpx.Request] = []
    app = _app(calls, payload={"detail": "ok"})

    body = {"enabled": True} if method in {"PUT", "POST", "PATCH"} else None
    response = await _request(app, method, path, json_body=body)

    assert response.status_code == 200
    assert calls[0].method == method
    assert calls[0].url.path == upstream_path


@pytest.mark.asyncio
async def test_channel_identity_list_forwards_query():
    calls: list[httpx.Request] = []
    app = _app(calls, payload={"items": [], "users": []})

    response = await _request(app, "GET", "/api/channel-identities?channel=feishu")

    assert response.status_code == 200
    assert calls[0].url.path == "/channel-identities"
    assert calls[0].url.params["channel"] == "feishu"


@pytest.mark.asyncio
async def test_connector_list_and_alias():
    calls: list[httpx.Request] = []
    payload = {"items": [{"name": "files"}], "total": 1}
    app = _app(calls, payload=payload)

    modern = await _request(app, "GET", "/api/connectors")
    alias = await _request(app, "GET", "/api/kernel/connectors")

    assert modern.json() == alias.json() == payload
    assert [call.url.path for call in calls] == ["/connectors", "/connectors"]


@pytest.mark.asyncio
async def test_member_channel_write_blocked_by_product_gateway():
    calls: list[httpx.Request] = []
    app = _app(calls)

    response = await _request(
        app,
        "PUT",
        "/api/channels/feishu/config",
        headers=MEMBER,
        json_body={"enabled": False},
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "该操作需要管理员角色", "code": "forbidden"}
    assert calls == []


@pytest.mark.asyncio
async def test_member_can_read_channel_list():
    calls: list[httpx.Request] = []
    app = _app(calls, payload={"channels": [], "accounts": []})

    response = await _request(app, "GET", "/api/channels", headers=MEMBER)

    assert response.status_code == 200
    assert calls[0].headers["x-cq-role"] == "member"
