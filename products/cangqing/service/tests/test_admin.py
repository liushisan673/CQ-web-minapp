"""W5 用户/审计门面：路径转发、身份头、旧路径别名、错误透传。"""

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


def _transport(calls: list[httpx.Request], *, status: int = 200, payload=None):
    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            status, json=payload if payload is not None else {"detail": "ok"}
        )

    return httpx.MockTransport(handler)


async def _request(app, method: str, path: str, *, headers=None, json_body=None):
    transport = httpx.ASGITransport(app=app)
    merged = IDENTITY if headers is None else headers
    async with httpx.AsyncClient(transport=transport, base_url="http://bff") as client:
        return await client.request(
            method, path, headers=merged, json=json_body
        )


@pytest.mark.asyncio
async def test_user_directory_list_forwards_identity_headers():
    calls: list[httpx.Request] = []
    users = {"items": [{"username": "dev", "role": "admin", "status": "active"}], "total": 1}
    app = create_app(kernel_transport=_transport(calls, payload=users))

    response = await _request(app, "GET", "/api/auth/users")

    assert response.status_code == 200
    assert response.json() == users
    assert calls[0].url.path == "/auth/users"
    assert calls[0].headers["x-cq-user"] == "dev"
    assert calls[0].headers["x-cq-role"] == "admin"
    assert calls[0].headers["x-cq-tenant-id"] == "default"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "upstream_path"),
    [
        ("POST", "/api/auth/users", "/auth/users"),
        ("PATCH", "/api/auth/users/alice", "/auth/users/alice"),
        ("DELETE", "/api/auth/users/alice", "/auth/users/alice"),
        (
            "POST",
            "/api/auth/users/alice/unlock-login",
            "/auth/users/alice/unlock-login",
        ),
        (
            "PUT",
            "/api/auth/users/alice/departments",
            "/auth/users/alice/departments",
        ),
        (
            "POST",
            "/api/departments/D1/members",
            "/departments/D1/members",
        ),
        (
            "DELETE",
            "/api/departments/D1/members/alice",
            "/departments/D1/members/alice",
        ),
    ],
)
async def test_user_management_paths(method, path, upstream_path):
    calls: list[httpx.Request] = []
    app = create_app(kernel_transport=_transport(calls, payload={"detail": "ok"}))

    body = {"role": "member"} if method in {"POST", "PATCH"} else None
    response = await _request(app, method, path, json_body=body)

    assert response.status_code == 200
    assert calls[0].method == method
    assert calls[0].url.path == upstream_path


@pytest.mark.asyncio
async def test_audit_events_forwards_query_and_alias():
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport(calls, payload={"items": [], "total": 0})
    )

    modern = await _request(
        app, "GET", "/api/audit/events?action=auth_user_create&limit=5"
    )
    alias = await _request(
        app, "GET", "/api/kernel/audit/events?action=auth_user_create&limit=5"
    )

    assert modern.status_code == 200
    assert alias.status_code == 200
    assert modern.json() == alias.json()
    assert [call.url.path for call in calls] == ["/audit/events", "/audit/events"]
    assert calls[0].url.params["action"] == "auth_user_create"
    assert calls[0].url.params["limit"] == "5"


@pytest.mark.asyncio
async def test_audit_event_types_alias():
    calls: list[httpx.Request] = []
    app = create_app(kernel_transport=_transport(calls, payload={"items": ["login"]}))

    response = await _request(app, "GET", "/api/kernel/audit/event-types")

    assert response.status_code == 200
    assert response.json() == {"items": ["login"]}
    assert calls[0].url.path == "/audit/event-types"


@pytest.mark.asyncio
async def test_member_write_blocked_by_product_gateway():
    calls: list[httpx.Request] = []
    app = create_app(kernel_transport=_transport(calls))

    response = await _request(
        app, "POST", "/api/auth/users", headers=MEMBER, json_body={"username": "bob"}
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "该操作需要管理员角色", "code": "forbidden"}
    assert calls == []


@pytest.mark.asyncio
async def test_member_can_read_directory():
    calls: list[httpx.Request] = []
    app = create_app(kernel_transport=_transport(calls, payload={"items": [], "total": 0}))

    response = await _request(app, "GET", "/api/auth/users", headers=MEMBER)

    assert response.status_code == 200
    assert calls[0].headers["x-cq-role"] == "member"


@pytest.mark.asyncio
async def test_missing_gateway_identity_rejected():
    app = create_app(kernel_transport=_transport([]))

    response = await _request(app, "GET", "/api/auth/users", headers={})

    assert response.status_code == 401
