"""W5 调度门面：路径转发、旧路径别名、错误透传。"""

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
async def test_schedule_list_and_alias():
    calls: list[httpx.Request] = []
    payload = {"items": [{"id": "sch-1", "enabled": True}]}
    app = create_app(kernel_transport=_transport(calls, payload=payload))

    modern = await _request(app, "GET", "/api/schedules")
    alias = await _request(app, "GET", "/api/kernel/schedules")

    assert modern.json() == alias.json() == payload
    assert [call.url.path for call in calls] == ["/schedules", "/schedules"]
    assert calls[0].headers["x-cq-user"] == "dev"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "upstream_path"),
    [
        ("POST", "/api/schedules", "/schedules"),
        ("PATCH", "/api/schedules/sch-1", "/schedules/sch-1"),
        ("DELETE", "/api/schedules/sch-1", "/schedules/sch-1"),
        ("POST", "/api/schedules/sch-1/run", "/schedules/sch-1/run"),
        ("GET", "/api/schedules/sch-1/runs", "/schedules/sch-1/runs"),
    ],
)
async def test_schedule_management_paths(method, path, upstream_path):
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport(calls, payload={"schedule": {"id": "sch-1"}})
    )

    body = {"enabled": False} if method in {"POST", "PATCH"} else None
    response = await _request(app, method, path, json_body=body)

    assert response.status_code == 200
    assert calls[0].method == method
    assert calls[0].url.path == upstream_path


@pytest.mark.asyncio
async def test_schedule_error_passthrough():
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport(calls, status=404, payload={"detail": "任务不存在"})
    )

    response = await _request(app, "PATCH", "/api/schedules/missing", json_body={})

    assert response.status_code == 404
    assert response.json() == {"detail": "任务不存在"}


@pytest.mark.asyncio
async def test_member_schedule_write_blocked_by_product_gateway():
    calls: list[httpx.Request] = []
    app = create_app(kernel_transport=_transport(calls))

    response = await _request(
        app, "POST", "/api/schedules", headers=MEMBER, json_body={"name": "x"}
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "该操作需要管理员角色", "code": "forbidden"}
    assert calls == []
