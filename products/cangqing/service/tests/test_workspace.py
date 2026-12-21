"""W6 控制台剩余入口：项目写/文件/团队运行/license/用量门面对等与闸门。"""

from __future__ import annotations

import httpx
import pytest

from cangqing_product.bff import create_app

IDENTITY = {"x-cq-user": "dev", "x-cq-role": "admin", "x-cq-tenant-id": "default"}
MEMBER = {"x-cq-user": "eve", "x-cq-role": "member", "x-cq-tenant-id": "tenant-b"}


@pytest.fixture(autouse=True)
def gateway_env(monkeypatch):
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.delenv("CQ_KERNEL_URL", raising=False)


def _transport(calls: list[httpx.Request], *, status=200, payload=None, headers=None):
    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            status,
            json=payload if payload is not None else {},
            headers=headers,
        )

    return httpx.MockTransport(handler)


async def _call(app, method: str, path: str, headers=None, **kwargs):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://bff") as client:
        return await client.request(
            method, path, headers=IDENTITY if headers is None else headers, **kwargs
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "upstream_path"),
    [
        ("POST", "/api/projects", "/projects"),
        ("POST", "/api/kernel/projects", "/projects"),
        ("PATCH", "/api/projects/p1", "/projects/p1"),
        ("DELETE", "/api/projects/p1", "/projects/p1"),
        ("POST", "/api/projects/p1/members", "/projects/p1/members"),
        ("PATCH", "/api/projects/p1/members/u1", "/projects/p1/members/u1"),
        ("DELETE", "/api/projects/p1/members/u1", "/projects/p1/members/u1"),
        ("POST", "/api/projects/p1/transfer", "/projects/p1/transfer"),
        ("PUT", "/api/projects/p1/team", "/projects/p1/team"),
        ("POST", "/api/projects/p1/route", "/projects/p1/route"),
        ("POST", "/api/projects/p1/team/start", "/projects/p1/team/start"),
        ("POST", "/api/projects/p1/team/runs", "/projects/p1/team/runs"),
        ("GET", "/api/projects/p1/team/runs", "/projects/p1/team/runs"),
        ("GET", "/api/projects/p1/team/runs/r1", "/projects/p1/team/runs/r1"),
        (
            "POST",
            "/api/projects/p1/team/runs/r1/tasks/t1/confirm",
            "/projects/p1/team/runs/r1/tasks/t1/confirm",
        ),
        (
            "POST",
            "/api/projects/p1/team/runs/r1/cancel",
            "/projects/p1/team/runs/r1/cancel",
        ),
        (
            "POST",
            "/api/projects/p1/team/runs/r1/retry",
            "/projects/p1/team/runs/r1/retry",
        ),
    ],
)
async def test_project_and_team_writes_match_legacy(method, path, upstream_path):
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport(calls, payload={"detail": "ok"})
    )

    response = await _call(app, method, path, json={"name": "W6"})

    assert response.status_code == 200
    assert calls[0].method == method
    assert calls[0].url.path == upstream_path
    assert calls[0].headers["x-cq-tenant-id"] == "default"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "upstream_path"),
    [
        ("/api/projects/p1/files", "/projects/p1/files"),
        ("/api/projects/p1/files/versions", "/projects/p1/files/versions"),
        ("/api/projects/p1/files/version", "/projects/p1/files/version"),
        ("/api/projects/p1/files/text", "/projects/p1/files/text"),
        ("/api/projects/p1/file", "/projects/p1/file"),
        ("/api/projects/p1/download", "/projects/p1/download"),
    ],
)
async def test_project_file_reads_match_legacy(path, upstream_path):
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport(calls, payload={"items": [], "total": 0})
    )

    response = await _call(app, "GET", f"{path}?path=docs/a.md")

    assert response.status_code == 200
    assert calls[0].url.path == upstream_path
    assert calls[0].url.params["path"] == "docs/a.md"


@pytest.mark.asyncio
async def test_project_file_upload_keeps_multipart_body():
    calls: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"detail": "ok", "file": {"path": "a.txt"}})

    app = create_app(kernel_transport=httpx.MockTransport(handler))

    response = await _call(
        app,
        "POST",
        "/api/projects/p1/files",
        data={"path": "a.txt"},
        files={"file": ("a.txt", b"hello", "text/plain")},
    )

    assert response.status_code == 200
    assert calls[0].headers["content-type"].startswith("multipart/form-data")
    assert b'name="path"' in calls[0].content
    assert b"text/plain" in calls[0].content


@pytest.mark.asyncio
async def test_file_download_passes_content_disposition():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"zip-bytes",
            headers={
                "content-type": "application/zip",
                "content-disposition": 'attachment; filename="p1.zip"',
            },
        )

    app = create_app(kernel_transport=httpx.MockTransport(handler))

    response = await _call(app, "GET", "/api/projects/p1/download")

    assert response.status_code == 200
    assert response.content == b"zip-bytes"
    assert response.headers["content-type"] == "application/zip"
    assert "attachment" in response.headers["content-disposition"]


@pytest.mark.asyncio
async def test_team_run_stream_is_not_buffered_and_keeps_events():
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/projects/p1/team/runs/r1/stream"

        async def body():
            yield b'data: {"status":"running"}\n\n'
            yield b"event: done\ndata: {}\n\n"

        return httpx.Response(
            200, content=body(), headers={"content-type": "text/event-stream"}
        )

    app = create_app(kernel_transport=httpx.MockTransport(handler))

    response = await _call(app, "GET", "/api/projects/p1/team/runs/r1/stream")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text == 'data: {"status":"running"}\n\nevent: done\ndata: {}\n\n'


@pytest.mark.asyncio
async def test_team_run_stream_preserves_upstream_error():
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport(
            calls, status=404, payload={"detail": "run not found"}
        )
    )

    response = await _call(app, "GET", "/api/projects/p1/team/runs/r1/stream")

    assert response.status_code == 404
    assert response.json() == {"detail": "run not found"}


@pytest.mark.asyncio
async def test_license_status_matches_legacy_and_alias():
    calls: list[httpx.Request] = []
    payload = {"sku": "agent", "max_employees": 1, "employee_count": 0}
    app = create_app(kernel_transport=_transport(calls, payload=payload))

    modern = await _call(app, "GET", "/api/license")
    alias = await _call(app, "GET", "/api/kernel/license")

    assert modern.json() == payload
    assert alias.json() == payload
    assert calls[0].url.path == "/license"


@pytest.mark.asyncio
async def test_license_import_requires_admin_before_upstream():
    calls: list[httpx.Request] = []
    app = create_app(kernel_transport=_transport(calls, payload={"detail": "license 已导入"}))

    denied = await _call(
        app,
        "POST",
        "/api/license/import",
        headers=MEMBER,
        files={"file": ("license.json", b"{}", "application/json")},
    )

    assert denied.status_code == 403
    assert denied.json() == {"detail": "该操作需要管理员角色", "code": "forbidden"}
    assert calls == []

    ok = await _call(
        app,
        "POST",
        "/api/license/import",
        files={"file": ("license.json", b"{}", "application/json")},
    )

    assert ok.status_code == 200
    assert calls[0].url.path == "/license/import"
    assert calls[0].headers["x-cq-role"] == "admin"


@pytest.mark.asyncio
async def test_usage_summary_matches_legacy_and_alias():
    calls: list[httpx.Request] = []
    payload = {"token_usage": {"total_tokens": 10}, "counts": {"projects": 2}}
    app = create_app(kernel_transport=_transport(calls, payload=payload))

    modern = await _call(app, "GET", "/api/usage/summary")
    alias = await _call(app, "GET", "/api/kernel/usage/summary")

    assert modern.json() == payload
    assert alias.json() == payload
    assert calls[0].url.path == "/usage/summary"


@pytest.mark.asyncio
async def test_cross_tenant_headers_are_passed_through():
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport(
            calls, status=404, payload={"detail": "项目不存在"}
        )
    )

    response = await _call(app, "GET", "/api/projects/p1/files", headers=MEMBER)

    assert response.status_code == 404
    assert calls[0].headers["x-cq-user"] == "eve"
    assert calls[0].headers["x-cq-tenant-id"] == "tenant-b"


@pytest.mark.asyncio
async def test_gateway_identity_required_for_workspace_router(monkeypatch):
    app = create_app(kernel_transport=_transport([]))

    monkeypatch.delenv("CQ_TRUST_GATEWAY_HEADERS", raising=False)
    disabled = await _call(app, "GET", "/api/license")
    assert disabled.status_code == 503

    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    missing = await _call(app, "GET", "/api/license", headers={})
    assert missing.status_code == 401
