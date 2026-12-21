"""W1 项目/团队读取门面：响应对等 + 网关身份 + 跨租户拒绝。"""

from __future__ import annotations

import httpx
import pytest

from cangqing_product.bff import create_app

PROJECT = {
    "id": "p1",
    "name": "W1 项目",
    "description": "",
    "employee_id": "test",
    "owner_id": "dev",
    "workspace_dir": "projects/p1",
    "status": "active",
    "created_at": "2026-12-08T00:00:00+00:00",
    "updated_at": "2026-12-08T00:00:00+00:00",
    "pinned_at": "",
    "file_count": 0,
    "session_count": 0,
}

IDENTITY = {"x-cq-user": "dev", "x-cq-role": "admin", "x-cq-tenant-id": "default"}


@pytest.fixture(autouse=True)
def gateway_env(monkeypatch):
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.delenv("CQ_KERNEL_URL", raising=False)


def _kernel_transport(calls: list[httpx.Request], *, status=200, payload=None):
    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(status, json=payload if payload is not None else {})

    return httpx.MockTransport(handler)


async def _get(app, path: str, headers: dict[str, str] | None = None):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://bff") as client:
        return await client.get(path, headers=IDENTITY if headers is None else headers)


@pytest.mark.asyncio
async def test_projects_list_keeps_legacy_shape_and_identity():
    calls: list[httpx.Request] = []
    payload = {"items": [{**PROJECT, "role": "owner"}], "total": 1}
    app = create_app(kernel_transport=_kernel_transport(calls, payload=payload))

    response = await _get(app, "/api/projects?include_archived=true")

    assert response.status_code == 200
    assert response.json() == payload
    assert calls[0].url.path == "/projects"
    assert calls[0].url.params["include_archived"] == "true"
    assert calls[0].headers["x-cq-user"] == "dev"
    assert calls[0].headers["x-cq-role"] == "admin"
    assert calls[0].headers["x-cq-tenant-id"] == "default"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "upstream_path", "payload"),
    [
        ("/api/projects/p1", "/projects/p1", {"project": PROJECT, "role": "owner"}),
        (
            "/api/projects/p1/members",
            "/projects/p1/members",
            {"items": [{"user_id": "dev", "role": "owner", "created_at": "2026-12-08T00:00:00+00:00"}]},
        ),
        (
            "/api/projects/p1/team",
            "/projects/p1/team",
            {"items": [{"employee_id": "test", "capabilities": []}]},
        ),
    ],
)
async def test_project_read_endpoints_match_legacy_payload(path, upstream_path, payload):
    calls: list[httpx.Request] = []
    app = create_app(kernel_transport=_kernel_transport(calls, payload=payload))

    response = await _get(app, path)

    assert response.status_code == 200
    assert response.json() == payload
    assert calls[0].url.path == upstream_path


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [403, 404])
async def test_cross_tenant_read_is_rejected_without_leaking(status):
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_kernel_transport(calls, status=status, payload={"detail": "项目不存在"})
    )
    headers = {"x-cq-user": "eve", "x-cq-role": "member", "x-cq-tenant-id": "tenant-b"}

    response = await _get(app, "/api/projects/p1", headers=headers)

    assert response.status_code == status
    assert response.json() == {"detail": "项目不存在"}
    assert calls[0].headers["x-cq-tenant-id"] == "tenant-b"


@pytest.mark.asyncio
async def test_gateway_identity_is_required_for_projects(monkeypatch):
    app = create_app(kernel_transport=_kernel_transport([]))

    monkeypatch.delenv("CQ_TRUST_GATEWAY_HEADERS", raising=False)
    disabled = await _get(app, "/api/projects")
    assert disabled.status_code == 503

    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    missing = await _get(app, "/api/projects", headers={})
    assert missing.status_code == 401

    spoofed = await _get(
        app,
        "/api/projects",
        headers={"x-cq-user": "dev", "x-cq-role": "system"},
    )
    assert spoofed.status_code == 401


@pytest.mark.asyncio
async def test_kernel_unavailable_returns_502():
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("kernel down", request=request)

    app = create_app(kernel_transport=httpx.MockTransport(handler))

    response = await _get(app, "/api/projects")

    assert response.status_code == 502
