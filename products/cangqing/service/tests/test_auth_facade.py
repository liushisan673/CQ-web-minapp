"""W1 身份门面：登录/登出/当前用户与 legacy gateway 行为一致。"""

from __future__ import annotations

import json

import httpx
import pytest

from cangqing_product.bff import create_app

ME = {
    "auth_enabled": False,
    "authenticated": True,
    "user": {"username": "dev", "role": "admin", "tenant_id": "default", "can_manage": True},
}


@pytest.fixture(autouse=True)
def no_gateway_headers(monkeypatch):
    # 身份接口本身就是登录入口，不能要求网关注入身份。
    monkeypatch.delenv("CQ_TRUST_GATEWAY_HEADERS", raising=False)
    monkeypatch.delenv("CQ_GATEWAY_URL", raising=False)


def _gateway_transport(calls: list[httpx.Request], *, status=200, payload=None, set_cookies=()):
    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        headers = [("set-cookie", value) for value in set_cookies]
        return httpx.Response(
            status, json=payload if payload is not None else {}, headers=headers
        )

    return httpx.MockTransport(handler)


async def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bff")


@pytest.mark.asyncio
async def test_auth_me_forwards_cookie_and_payload():
    calls: list[httpx.Request] = []
    app = create_app(gateway_transport=_gateway_transport(calls, payload=ME))

    async with await _client(app) as client:
        response = await client.get("/api/auth/me", headers={"cookie": "cq_session=token-1"})

    assert response.status_code == 200
    assert response.json() == ME
    assert calls[0].url.path == "/api/auth/me"
    assert calls[0].headers["cookie"] == "cq_session=token-1"


@pytest.mark.asyncio
async def test_auth_login_preserves_status_body_and_cookie():
    calls: list[httpx.Request] = []
    ok_payload = {"detail": "ok", "user": ME["user"]}
    app = create_app(
        gateway_transport=_gateway_transport(
            calls,
            payload=ok_payload,
            set_cookies=("cq_session=new-token; Path=/; HttpOnly; SameSite=lax",),
        )
    )

    async with await _client(app) as client:
        response = await client.post(
            "/api/auth/login", json={"username": "dev", "password": "secret"}
        )

    assert response.status_code == 200
    assert response.json() == ok_payload
    assert response.headers.get_list("set-cookie") == [
        "cq_session=new-token; Path=/; HttpOnly; SameSite=lax"
    ]
    assert calls[0].url.path == "/api/auth/login"
    assert json.loads(calls[0].content) == {"username": "dev", "password": "secret"}
    assert calls[0].headers["content-type"].startswith("application/json")


@pytest.mark.asyncio
async def test_auth_login_failure_status_is_passed_through():
    calls: list[httpx.Request] = []
    app = create_app(
        gateway_transport=_gateway_transport(
            calls, status=401, payload={"detail": "用户名或密码错误"}
        )
    )

    async with await _client(app) as client:
        response = await client.post(
            "/api/auth/login", json={"username": "dev", "password": "bad"}
        )

    assert response.status_code == 401
    assert response.json() == {"detail": "用户名或密码错误"}


@pytest.mark.asyncio
async def test_auth_logout_passes_through():
    calls: list[httpx.Request] = []
    app = create_app(gateway_transport=_gateway_transport(calls, payload={"detail": "ok"}))

    async with await _client(app) as client:
        response = await client.post("/api/auth/logout")

    assert response.status_code == 200
    assert response.json() == {"detail": "ok"}
    assert calls[0].url.path == "/api/auth/logout"


@pytest.mark.asyncio
async def test_auth_upstream_unavailable_returns_502():
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("gateway down", request=request)

    app = create_app(gateway_transport=httpx.MockTransport(handler))

    async with await _client(app) as client:
        response = await client.get("/api/auth/me")

    assert response.status_code == 502
