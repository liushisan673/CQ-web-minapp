"""文件版本管理与变更审查 API（挂在 kernel 组件的 /projects/... 路由下）。"""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from cangqing_product.runtime.kernel.projects.apply import ApplyEngine
from cangqing_product.runtime.kernel.projects.changes import ChangeService, record_audit
from cangqing_product.runtime.kernel.projects.errors import (
    ChangeError,
    IdempotentReplay,
)
from cangqing_product.runtime.kernel.projects.revisions import (
    get_revision,
    list_revision_items,
    list_revisions,
)
from cangqing_product.runtime.kernel.projects.store import ProjectStore, ProjectError
from cangqing_product.runtime.kernel.projects.timeline import (
    project_file_history,
    project_timeline,
)


class ChangeActionIn(BaseModel):
    file_ids: list[str] | None = None
    comment: str = ""
    idempotency_key: str | None = None


class ChangeHoldIn(BaseModel):
    comment: str = ""
    file_change_id: str | None = None


class ChangeSupersedeIn(BaseModel):
    comment: str = ""
    replaced_by_change_set_id: str | None = None
    idempotency_key: str | None = None


class RollbackIn(BaseModel):
    file_id: str
    version_id: str
    confirm: bool = False
    expected_revision_no: int
    comment: str = ""
    idempotency_key: str | None = None


class RestoreIn(BaseModel):
    confirm: bool = False
    expected_project_revision_seq: int
    comment: str = ""
    idempotency_key: str | None = None
    allow_partial: bool = False


class HunkAcceptIn(BaseModel):
    file_id: str
    hunk_ids: list[str] | None = None
    hunk_indexes: list[int] | None = None
    line_ids: list[str] | None = None
    structured_ids: list[str] | None = None
    expected_base_sha: str | None = None
    comment: str = ""
    idempotency_key: str | None = None


class VersionTagIn(BaseModel):
    tag_name: str | None = None
    name: str | None = None


def _error_response(exc: Exception) -> JSONResponse:
    if isinstance(exc, IdempotentReplay):
        return JSONResponse(status_code=exc.status_code, content=exc.body)
    if isinstance(exc, ChangeError):
        return JSONResponse(status_code=exc.status_code, content=exc.payload())
    if isinstance(exc, ProjectError):
        return JSONResponse(status_code=400, content={"detail": str(exc)})
    raise exc


def _actor_type(role: str) -> str:
    return "admin" if str(role or "") == "admin" else "user"


def register_project_change_routes(
    app: FastAPI,
    *,
    db_factory: Callable[[], Any],
    actor_role: Callable[[Request], tuple[str, str]],
    project_role: Callable[..., str],
    require_writer: Callable[..., str],
    record_admin: Callable[..., None],
) -> None:
    def _service(db: Any, store: ProjectStore) -> ChangeService:
        return ChangeService(db, store=store)

    def _engine(db: Any, store: ProjectStore) -> ApplyEngine:
        return ApplyEngine(db, store=store)

    @app.get("/projects/{project_id}/changes")
    async def project_changes_list(
        request: Request, project_id: str,
        status: str | None = None, origin_type: str | None = None,
        open: bool | None = None, limit: int = 20, cursor: str | None = None,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        project_role(store, project_id, actor, role)
        try:
            return _service(db, store).list_change_sets(
                project_id, status=status, origin_type=origin_type,
                open=open, limit=limit, cursor=cursor,
            )
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    @app.get("/projects/{project_id}/changes/{change_set_id}")
    async def project_change_detail(request: Request, project_id: str, change_set_id: str) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        project_role(store, project_id, actor, role)
        try:
            return _service(db, store).get_change_set_detail(project_id, change_set_id)
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    @app.get("/projects/{project_id}/changes/{change_set_id}/diff")
    async def project_change_diff(
        request: Request, project_id: str, change_set_id: str,
        file_id: str | None = None, path: str | None = None,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        project_role(store, project_id, actor, role)
        try:
            return _service(db, store).diff_change(
                project_id, change_set_id, file_id=file_id, path=path,
            )
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    @app.post("/projects/{project_id}/changes/{change_set_id}/accept")
    async def project_change_accept(
        request: Request, project_id: str, change_set_id: str,
        body: ChangeActionIn | None = None,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        require_writer(store, project_id, actor, role)
        body = body or ChangeActionIn()
        try:
            result = await asyncio.to_thread(
                _service(db, store).accept_change_set,
                project_id, change_set_id, file_ids=body.file_ids,
                actor=actor, actor_type=_actor_type(role), comment=body.comment or "",
                idempotency_key=body.idempotency_key,
            )
            return result
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    @app.post("/projects/{project_id}/changes/{change_set_id}/reject")
    async def project_change_reject(
        request: Request, project_id: str, change_set_id: str,
        body: ChangeActionIn | None = None,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        require_writer(store, project_id, actor, role)
        body = body or ChangeActionIn()
        try:
            return await asyncio.to_thread(
                _service(db, store).reject_change_set,
                project_id, change_set_id, file_ids=body.file_ids,
                actor=actor, actor_type=_actor_type(role), comment=body.comment or "",
                idempotency_key=body.idempotency_key,
            )
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    @app.post("/projects/{project_id}/changes/{change_set_id}/hold")
    async def project_change_hold(
        request: Request, project_id: str, change_set_id: str,
        body: ChangeHoldIn | None = None,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        require_writer(store, project_id, actor, role)
        body = body or ChangeHoldIn()
        try:
            return await asyncio.to_thread(
                _service(db, store).hold_change_set,
                project_id, change_set_id, actor=actor, actor_type=_actor_type(role),
                comment=body.comment or "", file_change_id=body.file_change_id,
            )
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    @app.post("/projects/{project_id}/changes/{change_set_id}/supersede")
    async def project_change_supersede(
        request: Request, project_id: str, change_set_id: str,
        body: ChangeSupersedeIn | None = None,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        require_writer(store, project_id, actor, role)
        body = body or ChangeSupersedeIn()
        comment = body.comment or ""
        if body.replaced_by_change_set_id:
            comment = (comment + f" [replaced_by={body.replaced_by_change_set_id}]").strip()
        try:
            return await asyncio.to_thread(
                _service(db, store).supersede_change_set,
                project_id, change_set_id, actor=actor, actor_type=_actor_type(role),
                comment=comment, idempotency_key=body.idempotency_key,
            )
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    @app.get("/projects/{project_id}/revisions")
    async def project_revisions_list(
        request: Request, project_id: str, limit: int = 50, cursor: str | None = None,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        project_role(store, project_id, actor, role)
        store._baseline_if_needed(project_id)
        return list_revisions(
            db, db.tenant_id, project_id, limit=limit, cursor=cursor,
        )

    @app.get("/projects/{project_id}/revisions/{revision_id}/items")
    async def project_revision_items(
        request: Request, project_id: str, revision_id: str,
        limit: int = 100, cursor: str | None = None,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        project_role(store, project_id, actor, role)
        if get_revision(db, db.tenant_id, project_id, revision_id) is None:
            return JSONResponse(status_code=404, content={"detail": "修订不存在", "code": "revision_not_found"})
        return list_revision_items(
            db, db.tenant_id, project_id, revision_id, limit=limit, cursor=cursor,
        )

    @app.get("/projects/{project_id}/revisions/{revision_id}/restore-preview")
    async def project_revision_restore_preview(
        request: Request, project_id: str, revision_id: str, sample: int = 5,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        project_role(store, project_id, actor, role)
        try:
            return _engine(db, store).restore_preview(project_id, revision_id, sample=sample)
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    @app.get("/projects/{project_id}/revisions/{revision_id}/restore-preview/items")
    async def project_revision_restore_preview_items(
        request: Request, project_id: str, revision_id: str,
        action: str | None = None, limit: int = 50, cursor: str | None = None,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        project_role(store, project_id, actor, role)
        try:
            return _engine(db, store).restore_preview_items(
                project_id, revision_id, action=action, limit=limit, cursor=cursor,
            )
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    @app.post("/projects/{project_id}/revisions/{revision_id}/restore")
    async def project_revision_restore(
        request: Request, project_id: str, revision_id: str, body: RestoreIn,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        require_writer(store, project_id, actor, role)
        try:
            return await asyncio.to_thread(
                _engine(db, store).restore_revision,
                project_id, revision_id, confirm=body.confirm,
                expected_project_revision_seq=body.expected_project_revision_seq,
                actor=actor, actor_type=_actor_type(role), comment=body.comment or "",
                idempotency_key=body.idempotency_key,
                allow_partial=bool(getattr(body, "allow_partial", False)),
            )
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    @app.get("/projects/{project_id}/files/rollback-preview")
    async def project_file_rollback_preview(
        request: Request, project_id: str,
        file_id: str | None = None, version_id: str | None = None,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        project_role(store, project_id, actor, role)
        try:
            return _engine(db, store).rollback_preview(
                project_id, file_id=file_id, version_id=version_id,
            )
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    @app.post("/projects/{project_id}/files/rollback")
    async def project_file_rollback(
        request: Request, project_id: str, body: RollbackIn,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        require_writer(store, project_id, actor, role)
        try:
            return await asyncio.to_thread(
                _engine(db, store).rollback_file,
                project_id, file_id=body.file_id, version_id=body.version_id,
                confirm=body.confirm, expected_revision_no=body.expected_revision_no,
                actor=actor, actor_type=_actor_type(role), comment=body.comment or "",
                idempotency_key=body.idempotency_key,
            )
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    # ------------------------------------------------- P1-1 版本间对比
    @app.get("/projects/{project_id}/files/versions/diff")
    async def project_file_versions_diff(
        request: Request, project_id: str,
        file_id: str | None = None, from_: str | None = None, to: str | None = None,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        project_role(store, project_id, actor, role)
        # 兼容 query 参数名 from（Python 关键字，使用别名）
        query = request.query_params
        from_id = query.get("from") or from_
        try:
            return _engine(db, store).diff_versions(
                project_id, file_id=file_id, from_id=from_id, to_id=to,
            )
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    # ------------------------------------------------- P1-2 Hunk 级接受
    @app.post("/projects/{project_id}/changes/{change_set_id}/hunks/accept")
    async def project_change_hunks_accept(
        request: Request, project_id: str, change_set_id: str, body: HunkAcceptIn,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        require_writer(store, project_id, actor, role)
        try:
            return await asyncio.to_thread(
                _engine(db, store).hunk_accept,
                project_id, change_set_id, file_id=body.file_id,
                hunk_ids=body.hunk_ids, hunk_indexes=body.hunk_indexes,
                line_ids=body.line_ids, structured_ids=body.structured_ids,
                expected_base_sha=body.expected_base_sha,
                actor=actor, actor_type=_actor_type(role), comment=body.comment or "",
                idempotency_key=body.idempotency_key,
            )
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    # ------------------------------------------------- P1-2 Hunk / 行级拒绝
    @app.post("/projects/{project_id}/changes/{change_set_id}/hunks/reject")
    async def project_change_hunks_reject(
        request: Request, project_id: str, change_set_id: str, body: HunkAcceptIn,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        require_writer(store, project_id, actor, role)
        try:
            return await asyncio.to_thread(
                _engine(db, store).hunk_reject,
                project_id, change_set_id, file_id=body.file_id,
                hunk_ids=body.hunk_ids, hunk_indexes=body.hunk_indexes,
                line_ids=body.line_ids, structured_ids=body.structured_ids,
                expected_base_sha=body.expected_base_sha,
                actor=actor, actor_type=_actor_type(role), comment=body.comment or "",
                idempotency_key=body.idempotency_key,
            )
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    # ------------------------------------------------- P3-2 按文件历史（分页）
    @app.get("/projects/{project_id}/files/history")
    async def project_files_history(
        request: Request, project_id: str,
        page: int = 1, page_size: int = 20, query: str | None = None,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        project_role(store, project_id, actor, role)
        try:
            store._baseline_if_needed(project_id)
            return project_file_history(
                db, db.tenant_id, project_id,
                page=page, page_size=page_size, query=query,
            )
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    # ------------------------------------------------- P3-1 版本标签
    @app.post("/projects/{project_id}/files/versions/{version_id}/tags")
    async def project_version_tag_add(
        request: Request, project_id: str, version_id: str, body: VersionTagIn,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        require_writer(store, project_id, actor, role)
        tag_name = body.tag_name if body.tag_name is not None else (body.name or "")
        try:
            result = store.add_file_version_tag(project_id, version_id, tag_name, actor)
            record_audit(
                db, action="file_version_tag_add", target=project_id, actor=actor,
                detail={
                    "version_id": version_id, "tag_name": str(tag_name or "").strip(),
                    "file_id": result.get("tag", {}).get("file_id"),
                    "actor_type": _actor_type(role), "created": result.get("created"),
                },
            )
            return result
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    @app.delete("/projects/{project_id}/files/versions/{version_id}/tags/{tag_name}")
    async def project_version_tag_remove(
        request: Request, project_id: str, version_id: str, tag_name: str,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        require_writer(store, project_id, actor, role)
        try:
            result = store.remove_file_version_tag(project_id, version_id, tag_name)
            record_audit(
                db, action="file_version_tag_remove", target=project_id, actor=actor,
                detail={
                    "version_id": version_id, "tag_name": tag_name,
                    "file_id": result.get("file_id"), "actor_type": _actor_type(role),
                },
            )
            return result
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    # ------------------------------------------------- 版本删除（手动 / 过期清理）
    @app.delete("/projects/{project_id}/files/versions/{version_id}")
    async def project_version_delete(
        request: Request, project_id: str, version_id: str,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        require_writer(store, project_id, actor, role)
        try:
            result = await asyncio.to_thread(
                store.delete_file_version, project_id, version_id,
            )
            record_audit(
                db, action="file_version_delete", target=project_id, actor=actor,
                detail={
                    "version_id": version_id,
                    "file_id": result.get("file_id"),
                    "path": result.get("path"),
                    "revision_no": result.get("revision_no"),
                    "removed_blob": result.get("removed_blob"),
                    "actor_type": _actor_type(role),
                },
            )
            return result
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)

    # ------------------------------------------------- P3-2 操作记录时间线
    @app.get("/projects/{project_id}/timeline")
    async def project_timeline_list(
        request: Request, project_id: str, limit: int = 50, cursor: str | None = None,
    ) -> Any:
        actor, role = actor_role(request)
        db = db_factory()
        store = ProjectStore(db)
        project_role(store, project_id, actor, role)
        try:
            store._baseline_if_needed(project_id)
            return project_timeline(
                db, db.tenant_id, project_id, limit=limit, cursor=cursor,
            )
        except Exception as exc:  # noqa: BLE001
            return _error_response(exc)
