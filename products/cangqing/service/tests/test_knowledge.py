"""W3 知识库门面：响应对等、旧路径别名、上传透传、跨租户拒绝。"""

from __future__ import annotations

import json

import httpx
import pytest

from cangqing_product.bff import create_app

IDENTITY = {"x-cq-user": "dev", "x-cq-role": "admin", "x-cq-tenant-id": "default"}
DOCUMENT = {
    "id": "doc-1",
    "employee_id": "test",
    "file": "handbook.md",
    "size": 128,
    "indexed": True,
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
class TestKnowledgeRead:
    async def test_sources_and_documents_forward_with_identity(self):
        calls: list[httpx.Request] = []
        app = create_app(
            kernel_transport=_transport(
                calls, payload={"items": [DOCUMENT], "total": 1}
            )
        )

        sources = await _request(
            app, "GET", "/api/knowledge/sources?employee_id=test"
        )
        documents = await _request(
            app, "GET", "/api/knowledge/documents?employee_id=test"
        )

        assert sources.status_code == 200
        assert documents.json() == {"items": [DOCUMENT], "total": 1}
        assert [call.url.path for call in calls] == [
            "/knowledge/sources",
            "/knowledge/documents",
        ]
        assert calls[0].url.params["employee_id"] == "test"
        assert calls[0].headers["x-cq-user"] == "dev"
        assert calls[0].headers["x-cq-role"] == "admin"
        assert calls[0].headers["x-cq-tenant-id"] == "default"

    async def test_search_forwards_json_body(self):
        calls: list[httpx.Request] = []
        app = create_app(
            kernel_transport=_transport(
                calls, payload={"backend": "local", "items": [], "total": 0}
            )
        )
        body = {"employee_id": "test", "query": "付款条款", "top_k": 3}

        response = await _request(app, "POST", "/api/knowledge/search", json_body=body)

        assert response.status_code == 200
        assert response.json()["backend"] == "local"
        assert calls[0].url.path == "/knowledge/search"
        assert json.loads(calls[0].content) == body

    async def test_retrieval_settings_roundtrip(self):
        calls: list[httpx.Request] = []
        app = create_app(kernel_transport=_transport(calls, payload={"detail": "ok"}))

        read = await _request(app, "GET", "/api/knowledge/retrieval")
        saved = await _request(
            app,
            "PUT",
            "/api/knowledge/retrieval",
            json_body={"vector_backend": "local"},
        )
        tested = await _request(
            app, "POST", "/api/knowledge/retrieval/test", json_body={"text": "hi"}
        )

        assert read.status_code == 200
        assert saved.status_code == 200
        assert tested.status_code == 200
        assert [call.method for call in calls] == ["GET", "PUT", "POST"]
        assert [call.url.path for call in calls] == [
            "/knowledge/retrieval",
            "/knowledge/retrieval",
            "/knowledge/retrieval/test",
        ]

    async def test_document_detail_forwards_query(self):
        calls: list[httpx.Request] = []
        app = create_app(
            kernel_transport=_transport(calls, payload={"id": "doc-1", "content": "x"})
        )

        response = await _request(
            app, "GET", "/api/knowledge/documents/doc-1?employee_id=test"
        )

        assert response.status_code == 200
        assert calls[0].url.path == "/knowledge/documents/doc-1"
        assert calls[0].url.params["employee_id"] == "test"

    async def test_move_document_forwards_json_body(self):
        calls: list[httpx.Request] = []
        app = create_app(kernel_transport=_transport(calls, payload={"detail": "ok"}))
        body = {"employee_id": "test", "folder_id": "folder-1"}

        response = await _request(
            app,
            "POST",
            "/api/knowledge/documents/doc-1/move",
            json_body=body,
        )

        assert response.status_code == 200
        assert calls[0].url.path == "/knowledge/documents/doc-1/move"
        assert json.loads(calls[0].content) == body

    async def test_folders_list_and_create_forward(self):
        calls: list[httpx.Request] = []
        payload = {
            "folder": {
                "id": "folder-1",
                "parent_id": "",
                "name": "合同模板",
                "depth": 1,
            },
            "items": [],
        }
        app = create_app(kernel_transport=_transport(calls, payload=payload))

        listed = await _request(
            app, "GET", "/api/knowledge/folders?employee_id=test"
        )
        created = await _request(
            app,
            "POST",
            "/api/knowledge/folders",
            json_body={"employee_id": "test", "name": "合同模板", "parent_id": ""},
        )

        assert listed.status_code == 200
        assert created.status_code == 200
        assert created.json()["folder"]["name"] == "合同模板"
        assert [call.method for call in calls] == ["GET", "POST"]
        assert [call.url.path for call in calls] == [
            "/knowledge/folders",
            "/knowledge/folders",
        ]
        assert calls[0].url.params["employee_id"] == "test"
        assert json.loads(calls[1].content) == {
            "employee_id": "test",
            "name": "合同模板",
            "parent_id": "",
        }


@pytest.mark.asyncio
class TestKnowledgeWrite:
    async def test_upload_forwards_multipart_body_and_content_type(self):
        calls: list[httpx.Request] = []
        app = create_app(
            kernel_transport=_transport(
                calls, payload={"document": DOCUMENT, "documents": [DOCUMENT], "indexed": 1}
            )
        )
        body = (
            "--xyz\r\nContent-Disposition: form-data; name=\"employee_id\"\r\n\r\ntest\r\n"
            "--xyz\r\nContent-Disposition: form-data; name=\"file\"; filename=\"handbook.md\"\r\n\r\n"
            "# 手册\r\n--xyz--\r\n"
        ).encode("utf-8")

        response = await _request(
            app,
            "POST",
            "/api/knowledge/upload",
            content=body,
            content_type="multipart/form-data; boundary=xyz",
        )

        assert response.status_code == 200
        assert response.json()["indexed"] == 1
        assert calls[0].url.path == "/knowledge/upload"
        assert calls[0].content == body
        assert calls[0].headers["content-type"] == "multipart/form-data; boundary=xyz"

    async def test_rebuild_delete_and_rebuild_all_forward(self):
        calls: list[httpx.Request] = []
        app = create_app(kernel_transport=_transport(calls, payload={"detail": "ok"}))

        rebuilt = await _request(
            app, "POST", "/api/knowledge/rebuild", json_body={"employee_id": "test"}
        )
        deleted = await _request(app, "DELETE", "/api/knowledge/documents/doc-1")
        rebuilt_all = await _request(app, "POST", "/api/knowledge/rebuild-all")

        assert rebuilt.status_code == 200
        assert deleted.status_code == 200
        assert rebuilt_all.status_code == 200
        assert [call.method for call in calls] == ["POST", "DELETE", "POST"]
        assert [call.url.path for call in calls] == [
            "/knowledge/rebuild",
            "/knowledge/documents/doc-1",
            "/knowledge/rebuild-all",
        ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "upstream_path"),
    [
        ("GET", "/api/kernel/knowledge/sources", "/knowledge/sources"),
        ("POST", "/api/kernel/knowledge/search", "/knowledge/search"),
        ("GET", "/api/kernel/knowledge/documents", "/knowledge/documents"),
        ("GET", "/api/kernel/knowledge/documents/doc-1", "/knowledge/documents/doc-1"),
        ("GET", "/api/kernel/knowledge/documents/doc-1/download", "/knowledge/documents/doc-1/download"),
        ("GET", "/api/kernel/knowledge/folders", "/knowledge/folders"),
        ("POST", "/api/kernel/knowledge/folders", "/knowledge/folders"),
        ("DELETE", "/api/kernel/knowledge/folders/folder-1", "/knowledge/folders/folder-1"),
        ("POST", "/api/kernel/knowledge/documents/doc-1/move", "/knowledge/documents/doc-1/move"),
        ("POST", "/api/kernel/knowledge/upload", "/knowledge/upload"),
        ("POST", "/api/kernel/knowledge/rebuild", "/knowledge/rebuild"),
        ("DELETE", "/api/kernel/knowledge/documents/doc-1", "/knowledge/documents/doc-1"),
        ("GET", "/api/kernel/knowledge/retrieval", "/knowledge/retrieval"),
        ("PUT", "/api/kernel/knowledge/retrieval", "/knowledge/retrieval"),
        ("POST", "/api/kernel/knowledge/retrieval/test", "/knowledge/retrieval/test"),
        ("POST", "/api/kernel/knowledge/rebuild-all", "/knowledge/rebuild-all"),
    ],
)
async def test_legacy_console_knowledge_paths_are_aliases(method, path, upstream_path):
    calls: list[httpx.Request] = []
    app = create_app(kernel_transport=_transport(calls, payload={"detail": "ok"}))

    body = {} if method in {"POST", "PUT"} else None
    response = await _request(app, method, path, json_body=body)

    assert response.status_code == 200
    assert calls[0].method == method
    assert calls[0].url.path == upstream_path


@pytest.mark.asyncio
async def test_cross_tenant_knowledge_access_is_rejected():
    calls: list[httpx.Request] = []
    app = create_app(
        kernel_transport=_transport(
            calls, status=404, payload={"detail": "员工不存在"}
        )
    )
    headers = {"x-cq-user": "eve", "x-cq-role": "member", "x-cq-tenant-id": "tenant-b"}

    response = await _request(
        app, "GET", "/api/knowledge/documents?employee_id=test", headers=headers
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "员工不存在"}
    assert calls[0].headers["x-cq-tenant-id"] == "tenant-b"


@pytest.mark.asyncio
async def test_kernel_unavailable_returns_502():
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("kernel down", request=request)

    app = create_app(kernel_transport=httpx.MockTransport(handler))

    response = await _request(app, "GET", "/api/knowledge/documents?employee_id=test")

    assert response.status_code == 502


@pytest.mark.asyncio
async def test_gateway_identity_is_required_for_knowledge():
    app = create_app(kernel_transport=_transport([]))

    response = await _request(app, "GET", "/api/knowledge/sources?employee_id=test", headers={})

    assert response.status_code == 401
