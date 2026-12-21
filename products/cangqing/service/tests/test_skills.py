"""W3 技能门面：响应对等、旧路径别名、跨租户拒绝、沙箱失败透传。"""

from __future__ import annotations

import json

import httpx
import pytest

from cangqing_product.bff import create_app

IDENTITY = {"x-cq-user": "dev", "x-cq-role": "admin", "x-cq-tenant-id": "default"}
SKILL = {
    "id": "sk-1",
    "employee_id": "test",
    "name": "合同审查",
    "description": "",
    "instruction": "检查合同条款",
    "scope": "employee",
    "enabled": True,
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
async def test_employee_skills_list_and_create_forward_to_kernel():
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport(calls, payload={"items": [SKILL], "total": 1})
    )

    listed = await _request(app, "GET", "/api/employees/test/skills")
    created = await _request(
        app,
        "POST",
        "/api/employees/test/skills",
        json_body={"name": "合同审查", "instruction": "检查合同条款", "scope": "employee"},
    )

    assert listed.status_code == 200
    assert listed.json() == {"items": [SKILL], "total": 1}
    assert created.status_code == 200
    assert [call.method for call in calls] == ["GET", "POST"]
    assert [call.url.path for call in calls] == [
        "/employees/test/skills",
        "/employees/test/skills",
    ]
    assert calls[0].headers["x-cq-user"] == "dev"
    assert calls[0].headers["x-cq-role"] == "admin"
    assert calls[0].headers["x-cq-tenant-id"] == "default"
    assert json.loads(calls[1].content) == {
        "name": "合同审查",
        "instruction": "检查合同条款",
        "scope": "employee",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "upstream_path"),
    [
        ("PUT", "/api/employees/test/skills/sk-1", "/employees/test/skills/sk-1"),
        ("DELETE", "/api/employees/test/skills/sk-1", "/employees/test/skills/sk-1"),
        (
            "POST",
            "/api/employees/test/skills/sk-1/enable",
            "/employees/test/skills/sk-1/enable",
        ),
        (
            "POST",
            "/api/employees/test/skills/sk-1/disable",
            "/employees/test/skills/sk-1/disable",
        ),
        (
            "GET",
            "/api/employees/test/skills/sk-1/revisions",
            "/employees/test/skills/sk-1/revisions",
        ),
        (
            "POST",
            "/api/employees/test/skills/sk-1/rollback",
            "/employees/test/skills/sk-1/rollback",
        ),
        ("POST", "/api/employees/test/skills/sk-1/test", "/employees/test/skills/sk-1/test"),
        (
            "GET",
            "/api/employees/test/skills/sk-1/test-runs",
            "/employees/test/skills/sk-1/test-runs",
        ),
        (
            "GET",
            "/api/employees/test/skills/sk-1/overrides",
            "/employees/test/skills/sk-1/overrides",
        ),
        (
            "PUT",
            "/api/employees/test/skills/sk-1/overrides",
            "/employees/test/skills/sk-1/overrides",
        ),
        (
            "GET",
            "/api/employees/test/skills/sk-1/dependencies",
            "/employees/test/skills/sk-1/dependencies",
        ),
        (
            "PUT",
            "/api/employees/test/skills/sk-1/dependencies",
            "/employees/test/skills/sk-1/dependencies",
        ),
        (
            "POST",
            "/api/employees/test/skills/sk-1/publish",
            "/employees/test/skills/sk-1/publish",
        ),
    ],
)
async def test_employee_skill_management_paths(method, path, upstream_path):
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
        ("GET", "/api/skills/market", "/skills/market"),
        ("POST", "/api/skills/market/m-1/verify", "/skills/market/m-1/verify"),
        ("POST", "/api/skills/market/m-1/approve", "/skills/market/m-1/approve"),
        (
            "POST",
            "/api/employees/test/skills/market/install",
            "/employees/test/skills/market/install",
        ),
        (
            "POST",
            "/api/employees/test/skills/install-office",
            "/employees/test/skills/install-office",
        ),
        (
            "POST",
            "/api/employees/test/skills/generate",
            "/employees/test/skills/generate",
        ),
        (
            "GET",
            "/api/employees/test/skills/generations",
            "/employees/test/skills/generations",
        ),
        (
            "POST",
            "/api/employees/test/skills/generations/g-1/approve",
            "/employees/test/skills/generations/g-1/approve",
        ),
        (
            "POST",
            "/api/employees/test/skills/generations/g-1/reject",
            "/employees/test/skills/generations/g-1/reject",
        ),
        ("POST", "/api/sandbox/execute", "/sandbox/execute"),
    ],
)
async def test_skill_market_generation_and_sandbox_paths(method, path, upstream_path):
    calls: list[httpx.Request] = []
    app = create_app(kernel_transport=_transport(calls, payload={"detail": "ok"}))

    response = await _request(
        app, method, path, json_body={} if method == "POST" else None
    )

    assert response.status_code == 200
    assert calls[0].url.path == upstream_path


@pytest.mark.asyncio
async def test_skill_import_forwards_multipart_body_and_content_type():
    calls: list[httpx.Request] = []
    app = create_app(kernel_transport=_transport(calls, payload={"created": []}))
    body = b"--xyz\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.md\"\r\n\r\nhello\r\n--xyz--\r\n"

    response = await _request(
        app,
        "POST",
        "/api/employees/test/skills/import",
        content=body,
        content_type="multipart/form-data; boundary=xyz",
    )

    assert response.status_code == 200
    assert calls[0].url.path == "/employees/test/skills/import"
    assert calls[0].content == body
    assert calls[0].headers["content-type"] == "multipart/form-data; boundary=xyz"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "upstream_path"),
    [
        ("GET", "/api/kernel/employees/test/skills", "/employees/test/skills"),
        (
            "POST",
            "/api/kernel/employees/test/skills/sk-1/test",
            "/employees/test/skills/sk-1/test",
        ),
        ("GET", "/api/kernel/skills/market", "/skills/market"),
        ("POST", "/api/kernel/sandbox/execute", "/sandbox/execute"),
    ],
)
async def test_legacy_console_skill_paths_are_aliases(method, path, upstream_path):
    calls: list[httpx.Request] = []
    app = create_app(kernel_transport=_transport(calls, payload={"detail": "ok"}))

    response = await _request(
        app, method, path, json_body={} if method == "POST" else None
    )

    assert response.status_code == 200
    assert calls[0].method == method
    assert calls[0].url.path == upstream_path


@pytest.mark.asyncio
async def test_cross_tenant_skill_access_is_rejected():
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport(
            calls, status=404, payload={"detail": "员工不存在"}
        )
    )
    headers = {"x-cq-user": "eve", "x-cq-role": "member", "x-cq-tenant-id": "tenant-b"}

    response = await _request(app, "GET", "/api/employees/test/skills", headers=headers)

    assert response.status_code == 404
    assert response.json() == {"detail": "员工不存在"}
    assert calls[0].headers["x-cq-tenant-id"] == "tenant-b"


@pytest.mark.asyncio
async def test_skill_execution_failure_is_forwarded():
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport(
            calls, status=400, payload={"detail": "沙箱执行失败: 超时"}
        )
    )

    response = await _request(
        app, "POST", "/api/sandbox/execute", json_body={"code": "raise"}
    )

    assert response.status_code == 400
    assert response.json() == {"detail": "沙箱执行失败: 超时"}


@pytest.mark.asyncio
async def test_kernel_unavailable_returns_502():
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("kernel down", request=request)

    app = create_app(kernel_transport=httpx.MockTransport(handler))

    response = await _request(app, "GET", "/api/skills/market")

    assert response.status_code == 502


@pytest.mark.asyncio
async def test_gateway_identity_is_required_for_skills():
    app = create_app(kernel_transport=_transport([]))

    response = await _request(app, "GET", "/api/skills/market", headers={})

    assert response.status_code == 401
