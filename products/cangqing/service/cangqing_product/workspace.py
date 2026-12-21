"""W6：控制台剩余入口门面（项目写、项目文件、团队运行、license、用量）。

W1 只迁了项目/团队读取，W2 留了项目文件与团队运行。控制台 12 页要整体切到
产品服务，必须先补齐这些入口。仍按 docs/73 §3.1「先搬后改」原样转发 legacy
kernel，响应结构、状态码、错误体与旧入口一致；同时注册旧控制台路径
（``/api/kernel/*``）作为兼容别名。

普通响应走 ``forward_request``；团队运行 stream 走 ``forward_stream``，避免
SSE 被缓冲导致控制台拿不到增量事件。
"""

from __future__ import annotations

import os

import httpx
from fastapi import APIRouter, Request, Response

from cangqing_product.identity import gateway_actor, identity_guard
from cangqing_product.legacy_proxy import forward_request, forward_stream


def create_workspace_router(
    *,
    kernel_base_url: str | None = None,
    kernel_transport: httpx.AsyncBaseTransport | None = None,
) -> APIRouter:
    base_url = kernel_base_url or os.environ.get(
        "CQ_KERNEL_URL", "http://127.0.0.1:8001"
    )
    router = APIRouter()

    def _identity_headers(request: Request) -> dict[str, str]:
        actor, role, tenant = gateway_actor(request)
        return {
            "x-cq-user": actor,
            "x-cq-role": role,
            "x-cq-tenant-id": tenant,
        }

    async def _forward(request: Request, path: str) -> Response:
        return await forward_request(
            request,
            base_url=base_url,
            path=path,
            transport=kernel_transport,
            headers=_identity_headers(request),
        )

    async def _stream(request: Request, path: str) -> Response:
        return await forward_stream(
            request,
            base_url=base_url,
            path=path,
            transport=kernel_transport,
            headers=_identity_headers(request),
        )

    # ------------------------------------------------------- 项目写操作（kernel）
    @router.post("/api/projects")
    @router.post("/api/kernel/projects", include_in_schema=False)
    async def create_project(request: Request) -> Response:
        return await _forward(request, "/projects")

    @router.patch("/api/projects/{project_id}")
    @router.patch("/api/kernel/projects/{project_id}", include_in_schema=False)
    async def update_project(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}")

    @router.delete("/api/projects/{project_id}")
    @router.delete("/api/kernel/projects/{project_id}", include_in_schema=False)
    async def delete_project(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}")

    @router.post("/api/projects/{project_id}/members")
    @router.post(
        "/api/kernel/projects/{project_id}/members", include_in_schema=False
    )
    async def add_project_member(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/members")

    @router.patch("/api/projects/{project_id}/members/{user_id}")
    @router.patch(
        "/api/kernel/projects/{project_id}/members/{user_id}",
        include_in_schema=False,
    )
    async def update_project_member(
        request: Request, project_id: str, user_id: str
    ) -> Response:
        return await _forward(request, f"/projects/{project_id}/members/{user_id}")

    @router.delete("/api/projects/{project_id}/members/{user_id}")
    @router.delete(
        "/api/kernel/projects/{project_id}/members/{user_id}",
        include_in_schema=False,
    )
    async def remove_project_member(
        request: Request, project_id: str, user_id: str
    ) -> Response:
        return await _forward(request, f"/projects/{project_id}/members/{user_id}")

    @router.post("/api/projects/{project_id}/transfer")
    @router.post(
        "/api/kernel/projects/{project_id}/transfer", include_in_schema=False
    )
    async def transfer_project(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/transfer")

    # --------------------------------------------------------- 项目文件（kernel）
    @router.get("/api/projects/{project_id}/files")
    @router.get("/api/kernel/projects/{project_id}/files", include_in_schema=False)
    async def list_project_files(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/files")

    @router.post("/api/projects/{project_id}/files")
    @router.post(
        "/api/kernel/projects/{project_id}/files", include_in_schema=False
    )
    async def upload_project_file(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/files")

    @router.delete("/api/projects/{project_id}/files")
    @router.delete(
        "/api/kernel/projects/{project_id}/files", include_in_schema=False
    )
    async def delete_project_file(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/files")

    @router.get("/api/projects/{project_id}/files/versions")
    @router.get(
        "/api/kernel/projects/{project_id}/files/versions", include_in_schema=False
    )
    async def list_project_file_versions(
        request: Request, project_id: str
    ) -> Response:
        return await _forward(request, f"/projects/{project_id}/files/versions")

    @router.get("/api/projects/{project_id}/files/version")
    @router.get(
        "/api/kernel/projects/{project_id}/files/version", include_in_schema=False
    )
    async def get_project_file_version(
        request: Request, project_id: str
    ) -> Response:
        return await _forward(request, f"/projects/{project_id}/files/version")

    @router.get("/api/projects/{project_id}/files/text")
    @router.get(
        "/api/kernel/projects/{project_id}/files/text", include_in_schema=False
    )
    async def read_project_file_text(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/files/text")

    @router.get("/api/projects/{project_id}/file")
    @router.get("/api/kernel/projects/{project_id}/file", include_in_schema=False)
    async def get_project_file(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/file")

    @router.get("/api/projects/{project_id}/download")
    @router.get(
        "/api/kernel/projects/{project_id}/download", include_in_schema=False
    )
    async def download_project(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/download")

    # --------------------------------------------------------- 团队运行（kernel）
    @router.put("/api/projects/{project_id}/team")
    @router.put(
        "/api/kernel/projects/{project_id}/team", include_in_schema=False
    )
    async def set_project_team(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/team")

    @router.post("/api/projects/{project_id}/route")
    @router.post(
        "/api/kernel/projects/{project_id}/route", include_in_schema=False
    )
    async def route_project(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/route")

    @router.post("/api/projects/{project_id}/team/start")
    @router.post(
        "/api/kernel/projects/{project_id}/team/start", include_in_schema=False
    )
    async def start_project_team(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/team/start")

    @router.post("/api/projects/{project_id}/team/runs")
    @router.post(
        "/api/kernel/projects/{project_id}/team/runs", include_in_schema=False
    )
    async def create_team_run(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/team/runs")

    @router.get("/api/projects/{project_id}/team/runs")
    @router.get(
        "/api/kernel/projects/{project_id}/team/runs", include_in_schema=False
    )
    async def list_team_runs(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/team/runs")

    @router.get("/api/projects/{project_id}/team/runs/{run_id}")
    @router.get(
        "/api/kernel/projects/{project_id}/team/runs/{run_id}",
        include_in_schema=False,
    )
    async def get_team_run(
        request: Request, project_id: str, run_id: str
    ) -> Response:
        return await _forward(request, f"/projects/{project_id}/team/runs/{run_id}")

    @router.get("/api/projects/{project_id}/team/runs/{run_id}/stream")
    @router.get(
        "/api/kernel/projects/{project_id}/team/runs/{run_id}/stream",
        include_in_schema=False,
    )
    async def stream_team_run(
        request: Request, project_id: str, run_id: str
    ) -> Response:
        return await _stream(
            request, f"/projects/{project_id}/team/runs/{run_id}/stream"
        )

    @router.post(
        "/api/projects/{project_id}/team/runs/{run_id}/tasks/{task_id}/confirm"
    )
    @router.post(
        "/api/kernel/projects/{project_id}/team/runs/{run_id}"
        "/tasks/{task_id}/confirm",
        include_in_schema=False,
    )
    async def confirm_team_task(
        request: Request, project_id: str, run_id: str, task_id: str
    ) -> Response:
        return await _forward(
            request,
            f"/projects/{project_id}/team/runs/{run_id}/tasks/{task_id}/confirm",
        )

    @router.post("/api/projects/{project_id}/team/runs/{run_id}/cancel")
    @router.post(
        "/api/kernel/projects/{project_id}/team/runs/{run_id}/cancel",
        include_in_schema=False,
    )
    async def cancel_team_run(
        request: Request, project_id: str, run_id: str
    ) -> Response:
        return await _forward(
            request, f"/projects/{project_id}/team/runs/{run_id}/cancel"
        )

    @router.post("/api/projects/{project_id}/team/runs/{run_id}/retry")
    @router.post(
        "/api/kernel/projects/{project_id}/team/runs/{run_id}/retry",
        include_in_schema=False,
    )
    async def retry_team_run(
        request: Request, project_id: str, run_id: str
    ) -> Response:
        return await _forward(
            request, f"/projects/{project_id}/team/runs/{run_id}/retry"
        )

    # ------------------------------------------- 文件变更审查 / 修订 / 回退恢复（kernel）
    @router.get("/api/projects/{project_id}/changes")
    @router.get("/api/kernel/projects/{project_id}/changes", include_in_schema=False)
    async def list_project_changes(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/changes")

    @router.get("/api/projects/{project_id}/changes/{change_set_id}")
    @router.get(
        "/api/kernel/projects/{project_id}/changes/{change_set_id}",
        include_in_schema=False,
    )
    async def get_project_change(
        request: Request, project_id: str, change_set_id: str
    ) -> Response:
        return await _forward(
            request, f"/projects/{project_id}/changes/{change_set_id}"
        )

    @router.get("/api/projects/{project_id}/changes/{change_set_id}/diff")
    @router.get(
        "/api/kernel/projects/{project_id}/changes/{change_set_id}/diff",
        include_in_schema=False,
    )
    async def diff_project_change(
        request: Request, project_id: str, change_set_id: str
    ) -> Response:
        return await _forward(
            request, f"/projects/{project_id}/changes/{change_set_id}/diff"
        )

    @router.post("/api/projects/{project_id}/changes/{change_set_id}/accept")
    @router.post(
        "/api/kernel/projects/{project_id}/changes/{change_set_id}/accept",
        include_in_schema=False,
    )
    async def accept_project_change(
        request: Request, project_id: str, change_set_id: str
    ) -> Response:
        return await _forward(
            request, f"/projects/{project_id}/changes/{change_set_id}/accept"
        )

    @router.post("/api/projects/{project_id}/changes/{change_set_id}/reject")
    @router.post(
        "/api/kernel/projects/{project_id}/changes/{change_set_id}/reject",
        include_in_schema=False,
    )
    async def reject_project_change(
        request: Request, project_id: str, change_set_id: str
    ) -> Response:
        return await _forward(
            request, f"/projects/{project_id}/changes/{change_set_id}/reject"
        )

    @router.post("/api/projects/{project_id}/changes/{change_set_id}/hold")
    @router.post(
        "/api/kernel/projects/{project_id}/changes/{change_set_id}/hold",
        include_in_schema=False,
    )
    async def hold_project_change(
        request: Request, project_id: str, change_set_id: str
    ) -> Response:
        return await _forward(
            request, f"/projects/{project_id}/changes/{change_set_id}/hold"
        )

    @router.post("/api/projects/{project_id}/changes/{change_set_id}/supersede")
    @router.post(
        "/api/kernel/projects/{project_id}/changes/{change_set_id}/supersede",
        include_in_schema=False,
    )
    async def supersede_project_change(
        request: Request, project_id: str, change_set_id: str
    ) -> Response:
        return await _forward(
            request, f"/projects/{project_id}/changes/{change_set_id}/supersede"
        )

    @router.get("/api/projects/{project_id}/revisions")
    @router.get("/api/kernel/projects/{project_id}/revisions", include_in_schema=False)
    async def list_project_revisions(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/revisions")

    @router.get("/api/projects/{project_id}/revisions/{revision_id}/items")
    @router.get(
        "/api/kernel/projects/{project_id}/revisions/{revision_id}/items",
        include_in_schema=False,
    )
    async def list_project_revision_items(
        request: Request, project_id: str, revision_id: str
    ) -> Response:
        return await _forward(
            request, f"/projects/{project_id}/revisions/{revision_id}/items"
        )

    @router.get(
        "/api/projects/{project_id}/revisions/{revision_id}/restore-preview"
    )
    @router.get(
        "/api/kernel/projects/{project_id}/revisions/{revision_id}/restore-preview",
        include_in_schema=False,
    )
    async def preview_project_restore(
        request: Request, project_id: str, revision_id: str
    ) -> Response:
        return await _forward(
            request, f"/projects/{project_id}/revisions/{revision_id}/restore-preview"
        )

    @router.get(
        "/api/projects/{project_id}/revisions/{revision_id}/restore-preview/items"
    )
    @router.get(
        "/api/kernel/projects/{project_id}/revisions/{revision_id}/restore-preview/items",
        include_in_schema=False,
    )
    async def preview_project_restore_items(
        request: Request, project_id: str, revision_id: str
    ) -> Response:
        return await _forward(
            request,
            f"/projects/{project_id}/revisions/{revision_id}/restore-preview/items",
        )

    @router.post("/api/projects/{project_id}/revisions/{revision_id}/restore")
    @router.post(
        "/api/kernel/projects/{project_id}/revisions/{revision_id}/restore",
        include_in_schema=False,
    )
    async def restore_project_revision(
        request: Request, project_id: str, revision_id: str
    ) -> Response:
        return await _forward(
            request, f"/projects/{project_id}/revisions/{revision_id}/restore"
        )

    @router.get("/api/projects/{project_id}/files/rollback-preview")
    @router.get(
        "/api/kernel/projects/{project_id}/files/rollback-preview",
        include_in_schema=False,
    )
    async def preview_project_file_rollback(
        request: Request, project_id: str
    ) -> Response:
        return await _forward(
            request, f"/projects/{project_id}/files/rollback-preview"
        )

    @router.post("/api/projects/{project_id}/files/rollback")
    @router.post(
        "/api/kernel/projects/{project_id}/files/rollback",
        include_in_schema=False,
    )
    async def rollback_project_file(
        request: Request, project_id: str
    ) -> Response:
        return await _forward(request, f"/projects/{project_id}/files/rollback")

    @router.get("/api/projects/{project_id}/files/versions/diff")
    @router.get(
        "/api/kernel/projects/{project_id}/files/versions/diff",
        include_in_schema=False,
    )
    async def diff_project_file_versions(
        request: Request, project_id: str
    ) -> Response:
        return await _forward(request, f"/projects/{project_id}/files/versions/diff")

    @router.post("/api/projects/{project_id}/changes/{change_set_id}/hunks/accept")
    @router.post(
        "/api/kernel/projects/{project_id}/changes/{change_set_id}/hunks/accept",
        include_in_schema=False,
    )
    async def accept_project_change_hunks(
        request: Request, project_id: str, change_set_id: str
    ) -> Response:
        return await _forward(
            request, f"/projects/{project_id}/changes/{change_set_id}/hunks/accept"
        )

    @router.post("/api/projects/{project_id}/changes/{change_set_id}/hunks/reject")
    @router.post(
        "/api/kernel/projects/{project_id}/changes/{change_set_id}/hunks/reject",
        include_in_schema=False,
    )
    async def reject_project_change_hunks(
        request: Request, project_id: str, change_set_id: str
    ) -> Response:
        return await _forward(
            request, f"/projects/{project_id}/changes/{change_set_id}/hunks/reject"
        )

    @router.post(
        "/api/projects/{project_id}/files/versions/{version_id}/tags"
    )
    @router.post(
        "/api/kernel/projects/{project_id}/files/versions/{version_id}/tags",
        include_in_schema=False,
    )
    async def add_project_version_tag(
        request: Request, project_id: str, version_id: str
    ) -> Response:
        return await _forward(
            request, f"/projects/{project_id}/files/versions/{version_id}/tags"
        )

    @router.delete(
        "/api/projects/{project_id}/files/versions/{version_id}/tags/{tag_name}"
    )
    @router.delete(
        "/api/kernel/projects/{project_id}/files/versions/{version_id}/tags/{tag_name}",
        include_in_schema=False,
    )
    async def remove_project_version_tag(
        request: Request, project_id: str, version_id: str, tag_name: str
    ) -> Response:
        return await _forward(
            request,
            f"/projects/{project_id}/files/versions/{version_id}/tags/{tag_name}",
        )

    @router.delete("/api/projects/{project_id}/files/versions/{version_id}")
    @router.delete(
        "/api/kernel/projects/{project_id}/files/versions/{version_id}",
        include_in_schema=False,
    )
    async def delete_project_version(
        request: Request, project_id: str, version_id: str
    ) -> Response:
        return await _forward(
            request, f"/projects/{project_id}/files/versions/{version_id}"
        )

    @router.get("/api/projects/{project_id}/files/history")
    @router.get(
        "/api/kernel/projects/{project_id}/files/history",
        include_in_schema=False,
    )
    async def list_project_files_history(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/files/history")

    @router.get("/api/projects/{project_id}/timeline")
    @router.get("/api/kernel/projects/{project_id}/timeline", include_in_schema=False)
    async def list_project_timeline(request: Request, project_id: str) -> Response:
        return await _forward(request, f"/projects/{project_id}/timeline")

    # ------------------------------------------------------------- license（kernel）
    @router.get("/api/license")
    @router.get("/api/kernel/license", include_in_schema=False)
    async def license_status(request: Request) -> Response:
        return await _forward(request, "/license")

    @router.post("/api/license/import")
    @router.post("/api/kernel/license/import", include_in_schema=False)
    async def license_import(request: Request) -> Response:
        # license 导入是管理写：产品服务保留网关的管理员闸门，避免 dev 栈
        # kernel 未开 proxy auth 时被成员绕过。
        headers, error = identity_guard(request)
        if error is not None:
            return error
        return await forward_request(
            request,
            base_url=base_url,
            path="/license/import",
            transport=kernel_transport,
            headers=headers,
        )

    # --------------------------------------------------------------- 用量（kernel）
    @router.get("/api/usage/summary")
    @router.get("/api/kernel/usage/summary", include_in_schema=False)
    async def usage_summary(request: Request) -> Response:
        return await _forward(request, "/usage/summary")

    return router
