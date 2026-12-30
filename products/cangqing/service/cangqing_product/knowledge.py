"""W3：知识库门面（docs/73 §4 W3）。

知识库来源、文档导入、检索、重建与知识库设置仍由 legacy kernel 的
``KnowledgeStore`` + vector store 持有；产品服务不直连向量库，检索统一经
legacy kernel 的 ``/knowledge/*`` 入口。本模块只搬入口，响应结构、状态码与
错误体保持与旧入口一致，并注册旧控制台路径 ``/api/kernel/*`` 作为兼容别名。
"""

from __future__ import annotations

import os

import httpx
from fastapi import APIRouter, Request, Response

from cangqing_product.identity import identity_guard
from cangqing_product.legacy_proxy import forward_request


def create_knowledge_router(
    *,
    kernel_base_url: str | None = None,
    kernel_transport: httpx.AsyncBaseTransport | None = None,
) -> APIRouter:
    base_url = kernel_base_url or os.environ.get(
        "CQ_KERNEL_URL", "http://127.0.0.1:8001"
    )
    router = APIRouter()

    def _identity_headers(request: Request) -> dict[str, str]:
        headers, error = identity_guard(request)
        if error is not None:
            raise error
        assert headers is not None
        return headers

    async def _kernel(request: Request, path: str) -> Response:
        headers, error = identity_guard(request)
        if error is not None:
            return error
        assert headers is not None
        return await forward_request(
            request,
            base_url=base_url,
            path=path,
            transport=kernel_transport,
            headers=headers,
        )

    @router.get("/api/knowledge/sources")
    @router.get("/api/kernel/knowledge/sources", include_in_schema=False)
    async def knowledge_sources(request: Request) -> Response:
        return await _kernel(request, "/knowledge/sources")

    @router.post("/api/knowledge/search")
    @router.post("/api/kernel/knowledge/search", include_in_schema=False)
    async def knowledge_search(request: Request) -> Response:
        return await _kernel(request, "/knowledge/search")

    @router.get("/api/knowledge/documents")
    @router.get("/api/kernel/knowledge/documents", include_in_schema=False)
    async def knowledge_documents(request: Request) -> Response:
        return await _kernel(request, "/knowledge/documents")

    @router.get("/api/knowledge/documents/{doc_id}")
    @router.get("/api/kernel/knowledge/documents/{doc_id}", include_in_schema=False)
    async def knowledge_document_detail(request: Request, doc_id: str) -> Response:
        return await _kernel(request, f"/knowledge/documents/{doc_id}")

    @router.get("/api/knowledge/documents/{doc_id}/download")
    @router.get(
        "/api/kernel/knowledge/documents/{doc_id}/download", include_in_schema=False
    )
    async def knowledge_document_download(request: Request, doc_id: str) -> Response:
        return await _kernel(request, f"/knowledge/documents/{doc_id}/download")

    @router.get("/api/knowledge/folders")
    @router.get("/api/kernel/knowledge/folders", include_in_schema=False)
    async def knowledge_folders(request: Request) -> Response:
        return await _kernel(request, "/knowledge/folders")

    @router.post("/api/knowledge/folders")
    @router.post("/api/kernel/knowledge/folders", include_in_schema=False)
    async def knowledge_folder_create(request: Request) -> Response:
        return await _kernel(request, "/knowledge/folders")

    @router.delete("/api/knowledge/folders/{folder_id}")
    @router.delete(
        "/api/kernel/knowledge/folders/{folder_id}", include_in_schema=False
    )
    async def knowledge_folder_delete(request: Request, folder_id: str) -> Response:
        return await _kernel(request, f"/knowledge/folders/{folder_id}")

    @router.post("/api/knowledge/documents/{doc_id}/move")
    @router.post(
        "/api/kernel/knowledge/documents/{doc_id}/move", include_in_schema=False
    )
    async def knowledge_document_move(request: Request, doc_id: str) -> Response:
        return await _kernel(request, f"/knowledge/documents/{doc_id}/move")

    @router.post("/api/knowledge/upload")
    @router.post("/api/kernel/knowledge/upload", include_in_schema=False)
    async def knowledge_upload(request: Request) -> Response:
        return await _kernel(request, "/knowledge/upload")

    @router.post("/api/knowledge/rebuild")
    @router.post("/api/kernel/knowledge/rebuild", include_in_schema=False)
    async def knowledge_rebuild(request: Request) -> Response:
        return await _kernel(request, "/knowledge/rebuild")

    @router.delete("/api/knowledge/documents/{doc_id}")
    @router.delete(
        "/api/kernel/knowledge/documents/{doc_id}", include_in_schema=False
    )
    async def knowledge_delete(request: Request, doc_id: str) -> Response:
        return await _kernel(request, f"/knowledge/documents/{doc_id}")

    @router.get("/api/knowledge/retrieval")
    @router.get("/api/kernel/knowledge/retrieval", include_in_schema=False)
    async def get_retrieval_settings(request: Request) -> Response:
        return await _kernel(request, "/knowledge/retrieval")

    @router.put("/api/knowledge/retrieval")
    @router.put("/api/kernel/knowledge/retrieval", include_in_schema=False)
    async def save_retrieval_settings(request: Request) -> Response:
        return await _kernel(request, "/knowledge/retrieval")

    @router.post("/api/knowledge/retrieval/test")
    @router.post("/api/kernel/knowledge/retrieval/test", include_in_schema=False)
    async def test_retrieval(request: Request) -> Response:
        return await _kernel(request, "/knowledge/retrieval/test")

    @router.post("/api/knowledge/rebuild-all")
    @router.post("/api/kernel/knowledge/rebuild-all", include_in_schema=False)
    async def rebuild_all_knowledge(request: Request) -> Response:
        return await _kernel(request, "/knowledge/rebuild-all")

    return router
