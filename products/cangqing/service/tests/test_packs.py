"""W4 模型/能力/员工包门面：响应对等、旧路径别名、multipart、跨租户拒绝。"""

from __future__ import annotations

import json

import httpx
import pytest

from cangqing_product.bff import create_app

IDENTITY = {"x-cq-user": "dev", "x-cq-role": "admin", "x-cq-tenant-id": "default"}
EMPLOYEE = {
    "employee_id": "test",
    "name": "测试",
    "pack_id": "test",
    "pack_version": "0.1.0",
    "status": "active",
    "capability": "111",
}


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


async def _request(
    app,
    method: str,
    path: str,
    *,
    headers=None,
    json_body=None,
    content: bytes | None = None,
    content_type: str | None = None,
):
    transport = httpx.ASGITransport(app=app)
    merged = dict(IDENTITY if headers is None else headers)
    if content_type:
        merged["content-type"] = content_type
    async with httpx.AsyncClient(transport=transport, base_url="http://bff") as client:
        return await client.request(
            method, path, headers=merged, json=json_body, content=content
        )


@pytest.mark.asyncio
async def test_employee_list_and_detail_forward_to_kernel():
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport(calls, payload={"items": [EMPLOYEE], "total": 1})
    )

    listed = await _request(app, "GET", "/api/employees")
    detail = await _request(app, "GET", "/api/employees/test")

    assert listed.status_code == 200
    assert listed.json() == {"items": [EMPLOYEE], "total": 1}
    assert detail.status_code == 200
    assert [call.url.path for call in calls] == ["/employees", "/employees/test"]
    assert calls[0].headers["x-cq-user"] == "dev"
    assert calls[0].headers["x-cq-role"] == "admin"
    assert calls[0].headers["x-cq-tenant-id"] == "default"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "upstream_path"),
    [
        ("POST", "/api/employees", "/employees"),
        ("POST", "/api/employees/import-demo", "/employees/import-demo"),
        ("PATCH", "/api/employees/test", "/employees/test"),
        ("PUT", "/api/employees/test/prompt", "/employees/test/prompt"),
        ("POST", "/api/employees/test/status", "/employees/test/status"),
    ],
)
async def test_employee_pack_management_paths(method, path, upstream_path):
    calls: list[httpx.Request] = []
    app = create_app(kernel_transport=_transport(calls, payload={"detail": "ok"}))

    body = {} if method in {"PUT", "POST", "PATCH"} else None
    response = await _request(app, method, path, json_body=body)

    assert response.status_code == 200
    assert calls[0].method == method
    assert calls[0].url.path == upstream_path


@pytest.mark.asyncio
async def test_pack_import_forwards_multipart_body_and_content_type():
    calls: list[httpx.Request] = []
    app = create_app(kernel_transport=_transport(calls, payload={"employee": EMPLOYEE}))
    body = b"--xyz\r\nContent-Disposition: form-data; name=\"file\"; filename=\"p.zip\"\r\n\r\nPK\r\n--xyz--\r\n"

    response = await _request(
        app,
        "POST",
        "/api/employees/import",
        content=body,
        content_type="multipart/form-data; boundary=xyz",
    )

    assert response.status_code == 200
    assert calls[0].url.path == "/employees/import"
    assert calls[0].content == body
    assert calls[0].headers["content-type"] == "multipart/form-data; boundary=xyz"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "upstream_path"),
    [
        ("GET", "/api/model/status", "/model/status"),
        ("GET", "/api/models/templates", "/models/templates"),
        ("GET", "/api/models/providers", "/models/providers"),
        ("POST", "/api/models/discover", "/models/discover"),
        ("POST", "/api/models/providers", "/models/providers"),
        ("PUT", "/api/models/providers/p-1", "/models/providers/p-1"),
        ("DELETE", "/api/models/providers/p-1", "/models/providers/p-1"),
        (
            "POST",
            "/api/models/providers/p-1/refresh",
            "/models/providers/p-1/refresh",
        ),
        ("POST", "/api/models/providers/p-1/test", "/models/providers/p-1/test"),
        (
            "POST",
            "/api/models/providers/p-1/default",
            "/models/providers/p-1/default",
        ),
        ("GET", "/api/settings/web", "/settings/web"),
        ("PUT", "/api/settings/web", "/settings/web"),
        ("POST", "/api/settings/web/test", "/settings/web/test"),
    ],
)
async def test_model_and_capability_paths(method, path, upstream_path):
    calls: list[httpx.Request] = []
    app = create_app(kernel_transport=_transport(calls, payload={"detail": "ok"}))

    body = {} if method in {"PUT", "POST", "PATCH"} else None
    response = await _request(app, method, path, json_body=body)

    assert response.status_code == 200
    assert calls[0].method == method
    assert calls[0].url.path == upstream_path


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "upstream_path"),
    [
        ("GET", "/api/kernel/employees", "/employees"),
        ("POST", "/api/kernel/employees/import", "/employees/import"),
        ("GET", "/api/kernel/employees/test", "/employees/test"),
        ("PATCH", "/api/kernel/employees/test", "/employees/test"),
        ("GET", "/api/kernel/model/status", "/model/status"),
        ("GET", "/api/kernel/models/providers", "/models/providers"),
        ("GET", "/api/kernel/settings/web", "/settings/web"),
    ],
)
async def test_legacy_console_paths_are_aliases(method, path, upstream_path):
    calls: list[httpx.Request] = []
    app = create_app(kernel_transport=_transport(calls, payload={"detail": "ok"}))

    body = {} if method in {"PUT", "POST", "PATCH"} else None
    response = await _request(app, method, path, json_body=body)

    assert response.status_code == 200
    assert calls[0].method == method
    assert calls[0].url.path == upstream_path


@pytest.mark.asyncio
async def test_cross_tenant_employee_access_is_rejected():
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport(
            calls, status=404, payload={"detail": "员工不存在: test"}
        )
    )
    headers = {"x-cq-user": "eve", "x-cq-role": "member", "x-cq-tenant-id": "tenant-b"}

    response = await _request(app, "GET", "/api/employees/test", headers=headers)

    assert response.status_code == 404
    assert response.json() == {"detail": "员工不存在: test"}
    assert calls[0].headers["x-cq-tenant-id"] == "tenant-b"


@pytest.mark.asyncio
async def test_model_write_requires_admin_from_gateway():
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport(calls, status=403, payload={"detail": "需要管理员权限"})
    )
    headers = {"x-cq-user": "eve", "x-cq-role": "member", "x-cq-tenant-id": "default"}

    response = await _request(
        app, "POST", "/api/models/providers", headers=headers, json_body={}
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "需要管理员权限"}
    assert calls[0].headers["x-cq-role"] == "member"


@pytest.mark.asyncio
async def test_model_status_payload_is_passed_through():
    payload = {"configured": True, "provider": "DeepSeek", "model": "deepseek-flash"}
    calls: list[httpx.Request] = []
    app = create_app(kernel_transport=_transport(calls, payload=payload))

    response = await _request(app, "GET", "/api/model/status")

    assert response.json() == payload


@pytest.mark.asyncio
async def test_kernel_unavailable_returns_502():
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("kernel down", request=request)

    app = create_app(kernel_transport=httpx.MockTransport(handler))

    response = await _request(app, "GET", "/api/employees")

    assert response.status_code == 502


@pytest.mark.asyncio
async def test_gateway_identity_is_required_for_packs():
    app = create_app(kernel_transport=_transport([]))

    response = await _request(app, "GET", "/api/employees", headers={})

    assert response.status_code == 401
