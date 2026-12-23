"""项目级修订（全量清单）与存量基线初始化（§7.5）。"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from pathlib import Path
from typing import Any

from cangqing_product.runtime.kernel.projects import config
from cangqing_product.runtime.kernel.projects.blobs import BlobStore, blob_rel, now_iso
from cangqing_product.runtime.kernel.projects.errors import ChangeError
from cangqing_product.runtime.storage.tenant import normalize_tenant_id

logger = logging.getLogger("cangqing_product.runtime.kernel.projects.revisions")


def live_file_rows(db: Any, tenant_id: str, project_id: str) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT id, file_id, path, size, sha256, content_type, revision_no, created_at, updated_at "
        "FROM project_file WHERE tenant_id = ? AND project_id = ? ORDER BY path ASC",
        (tenant_id, project_id),
    )
    items: list[dict[str, Any]] = []
    for row in rows:
        items.append({
            "id": str(row[0]),
            "file_id": str(row[1] or row[0]),
            "path": str(row[2]),
            "size": int(row[3] or 0),
            "sha256": str(row[4]),
            "content_type": str(row[5] or "application/octet-stream"),
            "revision_no": int(row[6] or 1),
            "created_at": str(row[7] or ""),
            "updated_at": str(row[8] or row[7] or ""),
        })
    return items


def _manifest_sha(items: list[dict[str, Any]]) -> str:
    payload = [
        [item["file_id"], item["path"], item["sha256"], int(item["size"]), int(item["revision_no"])]
        for item in sorted(items, key=lambda x: x["path"])
    ]
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def create_project_revision(
    db: Any, *, tenant_id: str, project_id: str, source: str,
    change_set_id: str | None = None, apply_id: str | None = None,
    actor: str | None = None, summary: str = "",
    parent_revision_id: str | None = None,
    items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """在当前事务内追加一条项目修订 + 全量存活文件清单。"""
    tenant_id = normalize_tenant_id(tenant_id)
    if items is None:
        items = live_file_rows(db, tenant_id, project_id)
    limit = config.manifest_max_files()
    if len(items) > limit:
        raise ChangeError(
            f"项目修订清单超过上限 {limit}",
            code="manifest_limit_exceeded",
            details={"count": len(items), "limit": limit},
        )
    max_rows = db.query(
        "SELECT COALESCE(MAX(seq), 0) FROM project_revision "
        "WHERE tenant_id = ? AND project_id = ?",
        (tenant_id, project_id),
    )
    next_seq = int(max_rows[0][0] if max_rows else 0) + 1
    revision_id = uuid.uuid4().hex
    now = now_iso()
    manifest_sha = _manifest_sha(items)
    db.execute(
        "INSERT INTO project_revision "
        "(id, tenant_id, project_id, seq, source, change_set_id, apply_id, actor, summary, "
        "manifest_sha256, file_count, parent_revision_id, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            revision_id, tenant_id, project_id, next_seq, source, change_set_id,
            apply_id, actor, summary, manifest_sha, len(items), parent_revision_id, now,
        ),
    )
    for item in items:
        sha = str(item["sha256"])
        storage_rel = str(item.get("storage_rel") or blob_rel(sha))
        db.execute(
            "INSERT INTO project_revision_item "
            "(id, tenant_id, project_id, revision_id, file_id, path, sha256, size, "
            "content_type, file_revision_no, storage_rel) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                uuid.uuid4().hex, tenant_id, project_id, revision_id,
                str(item["file_id"]), str(item["path"]), sha,
                int(item.get("size") or 0),
                str(item.get("content_type") or "application/octet-stream"),
                int(item.get("revision_no") or item.get("file_revision_no") or 1),
                storage_rel,
            ),
        )
    return {
        "id": revision_id,
        "seq": next_seq,
        "source": source,
        "file_count": len(items),
        "manifest_sha256": manifest_sha,
        "apply_id": apply_id,
    }


def create_empty_project_revision(db: Any, *, tenant_id: str, project_id: str) -> dict[str, Any]:
    return create_project_revision(
        db, tenant_id=tenant_id, project_id=project_id,
        source="project_init", items=[],
    )


def ensure_baseline(store: Any, project_id: str) -> dict[str, Any]:
    """存量项目基线初始化（幂等）：补齐 file_id/当前版本/Blob/legacy_unlinked/基线修订。"""
    from cangqing_product.runtime.kernel.projects.locks import ProjectLock

    tenant = store.tenant_id
    existing = store.db.query(
        "SELECT id FROM project_revision WHERE tenant_id = ? AND project_id = ? "
        "ORDER BY seq ASC LIMIT 1",
        (tenant, project_id),
    )
    if existing:
        return {"created": False, "revision_id": str(existing[0][0])}

    project = store.get(project_id, include_archived=True)
    if project is None:
        raise ChangeError("项目不存在", status_code=404, code="project_not_found")

    lock = ProjectLock(store.db, tenant_id=tenant)
    lease = lock.acquire_write(project_id)
    try:
        # 锁内再次检查（其它进程可能已完成基线）
        existing = store.db.query(
            "SELECT id FROM project_revision WHERE tenant_id = ? AND project_id = ? "
            "ORDER BY seq ASC LIMIT 1",
            (tenant, project_id),
        )
        if existing:
            return {"created": False, "revision_id": str(existing[0][0])}
        blobs = BlobStore(store.root)
        linked = 0
        unlinked = 0
        project_dir = store.root / project_id
        db = store.db
        try:
            with db.transaction():
                # 1) 历史快照（无 file_id）一律标 legacy_unlinked，不盲目按路径合并
                legacy_rows = db.query(
                    "SELECT id FROM project_file_version WHERE tenant_id = ? AND project_id = ? "
                    "AND (file_id IS NULL OR file_id = '')",
                    (tenant, project_id),
                )
                for (row_id,) in legacy_rows:
                    db.execute(
                        "UPDATE project_file_version SET legacy_unlinked = 1 "
                        "WHERE tenant_id = ? AND project_id = ? AND id = ?",
                        (tenant, project_id, row_id),
                    )
                    unlinked += 1

                # 2) 当前正式文件：唯一稳定 file_id + 当前版本记录 + 内容入 Blob
                rows = db.query(
                    "SELECT id, file_id, path, size, sha256, content_type, revision_no, updated_at "
                    "FROM project_file WHERE tenant_id = ? AND project_id = ? ORDER BY path ASC",
                    (tenant, project_id),
                )
                for row in rows:
                    row_id, file_id, path, size, sha, ctype, rev, updated_at = (
                        str(row[0]), str(row[1] or "").strip(), str(row[2]),
                        int(row[3] or 0), str(row[4]), str(row[5] or "application/octet-stream"),
                        int(row[6] or 1), row[7],
                    )
                    if not file_id:
                        # 优先沿用既有行 ID 作为稳定身份
                        file_id = row_id
                    if rev <= 0:
                        rev = 1
                    actual_sha, actual_size, actual_blob_rel = sha, size, blob_rel(sha)
                    formal = project_dir / path
                    if formal.is_file() and not formal.is_symlink():
                        try:
                            payload = formal.read_bytes()
                            actual_sha = hashlib.sha256(payload).hexdigest()
                            actual_size = len(payload)
                            _, actual_blob_rel = blobs.put(payload)
                        except OSError:
                            logger.warning("基线读取正式文件失败: project=%s path=%s", project_id, path)
                    if actual_sha != sha or actual_size != size:
                        db.execute(
                            "UPDATE project_file SET sha256 = ?, size = ?, updated_at = ? "
                            "WHERE tenant_id = ? AND project_id = ? AND id = ?",
                            (actual_sha, actual_size, updated_at or now_iso(), tenant, project_id, row_id),
                        )
                    db.execute(
                        "UPDATE project_file SET file_id = ?, revision_no = ?, "
                        "updated_at = COALESCE(updated_at, CAST(created_at AS TEXT)) "
                        "WHERE tenant_id = ? AND project_id = ? AND id = ?",
                        (file_id, rev, tenant, project_id, row_id),
                    )
                    has_version = db.query(
                        "SELECT 1 FROM project_file_version WHERE tenant_id = ? AND project_id = ? "
                        "AND file_id = ? AND revision_no = ?",
                        (tenant, project_id, file_id, rev),
                    )
                    if not has_version:
                        db.execute(
                            "INSERT INTO project_file_version "
                            "(id, tenant_id, project_id, file_id, revision_no, path, previous_path, "
                            "size, sha256, content_type, storage_rel, deleted, change_type, source, "
                            "legacy_unlinked, created_at) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                uuid.uuid4().hex, tenant, project_id, file_id, rev, path, None,
                                actual_size, actual_sha, ctype, actual_blob_rel, 0,
                                "legacy", "legacy", 0, now_iso(),
                            ),
                        )
                    linked += 1

                items = live_file_rows(db, tenant, project_id)
                revision = create_project_revision(
                    db, tenant_id=tenant, project_id=project_id, source="baseline",
                    actor="system", summary="存量项目基线", items=items,
                )
        except Exception as exc:
            logger.exception("项目基线初始化失败: project=%s", project_id)
            from cangqing_product.runtime.kernel.projects.errors import ChangeError as _CE

            if isinstance(exc, _CE):
                raise
            raise
        logger.info(
            "项目基线完成: tenant=%s project=%s linked=%s unlinked=%s files=%s",
            tenant, project_id, linked, unlinked, len(items),
        )
        return {
            "created": True, "revision_id": revision["id"],
            "linked": linked, "unlinked": unlinked,
            "file_count": revision["file_count"],
        }
    finally:
        lease.release()


def list_revisions(
    db: Any, tenant_id: str, project_id: str, *, limit: int = 50, cursor: str | None = None,
) -> dict[str, Any]:
    limit = max(1, min(int(limit), 200))
    params: list[Any] = [tenant_id, project_id]
    where = "tenant_id = ? AND project_id = ?"
    if cursor:
        # cursor 为上一页最后一条的 seq（倒序分页）
        try:
            cursor_seq = int(cursor)
        except (TypeError, ValueError):
            cursor_seq = 0
        where += " AND seq < ?"
        params.append(cursor_seq)
    rows = db.query(
        "SELECT id, seq, source, change_set_id, apply_id, parent_revision_id, actor, summary, "
        f"file_count, created_at FROM project_revision WHERE {where} ORDER BY seq DESC LIMIT ?",
        (*params, limit + 1),
    )
    has_more = len(rows) > limit
    rows = rows[:limit]
    items = [
        {
            "id": str(r[0]), "seq": int(r[1]), "source": r[2],
            "change_set_id": r[3], "apply_id": r[4],
            "parent_revision_id": r[5], "actor": r[6],
            "summary": r[7] or "", "file_count": int(r[8]),
            "created_at": str(r[9]),
        }
        for r in rows
    ]
    next_cursor = str(items[-1]["seq"]) if has_more and items else None
    return {"items": items, "next_cursor": next_cursor, "has_more": has_more}


def list_revision_items(
    db: Any, tenant_id: str, project_id: str, revision_id: str,
    *, limit: int = 100, cursor: str | None = None,
) -> dict[str, Any]:
    limit = max(1, min(int(limit), 500))
    params: list[Any] = [tenant_id, project_id, revision_id]
    where = "tenant_id = ? AND project_id = ? AND revision_id = ?"
    if cursor:
        where += " AND path > ?"
        params.append(cursor)
    rows = db.query(
        "SELECT i.file_id, i.path, i.sha256, i.size, i.content_type, i.file_revision_no, "
        "i.storage_rel, (SELECT v.id FROM project_file_version v "
        "WHERE v.tenant_id = i.tenant_id AND v.project_id = i.project_id "
        "AND v.file_id = i.file_id AND v.revision_no = i.file_revision_no LIMIT 1) AS version_id, "
        "(SELECT COALESCE(v.cleaned, 0) FROM project_file_version v "
        "WHERE v.tenant_id = i.tenant_id AND v.project_id = i.project_id "
        "AND v.file_id = i.file_id AND v.revision_no = i.file_revision_no LIMIT 1) AS cleaned "
        f"FROM project_revision_item i WHERE {where.replace('tenant_id', 'i.tenant_id').replace('project_id', 'i.project_id').replace('revision_id', 'i.revision_id').replace('path >', 'i.path >')} "
        "ORDER BY i.path ASC LIMIT ?",
        (*params, limit + 1),
    )
    has_more = len(rows) > limit
    rows = rows[:limit]
    items = [
        {
            "file_id": str(r[0]), "path": str(r[1]), "sha256": str(r[2]),
            "size": int(r[3]), "content_type": r[4],
            "file_revision_no": int(r[5]), "storage_rel": r[6],
            "version_id": str(r[7]) if r[7] else None,
            "cleaned": bool(r[8]) if r[8] is not None else False,
        }
        for r in rows
    ]
    next_cursor = items[-1]["path"] if has_more and items else None
    return {"items": items, "next_cursor": next_cursor, "has_more": has_more}


def get_revision(db: Any, tenant_id: str, project_id: str, revision_id: str) -> dict[str, Any] | None:
    rows = db.query(
        "SELECT id, seq, source, change_set_id, apply_id, parent_revision_id, actor, summary, "
        "manifest_sha256, file_count, created_at FROM project_revision "
        "WHERE tenant_id = ? AND project_id = ? AND id = ?",
        (tenant_id, project_id, revision_id),
    )
    if not rows:
        return None
    r = rows[0]
    return {
        "id": str(r[0]), "seq": int(r[1]), "source": r[2],
        "change_set_id": r[3], "apply_id": r[4], "parent_revision_id": r[5],
        "actor": r[6], "summary": r[7] or "", "manifest_sha256": r[8],
        "file_count": int(r[9]), "created_at": str(r[10]),
    }


def latest_revision(db: Any, tenant_id: str, project_id: str) -> dict[str, Any] | None:
    rows = db.query(
        "SELECT id FROM project_revision WHERE tenant_id = ? AND project_id = ? "
        "ORDER BY seq DESC LIMIT 1",
        (tenant_id, project_id),
    )
    if not rows:
        return None
    return get_revision(db, tenant_id, project_id, str(rows[0][0]))


def revision_items_all(db: Any, tenant_id: str, project_id: str, revision_id: str) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT i.file_id, i.path, i.sha256, i.size, i.content_type, i.file_revision_no, "
        "i.storage_rel, (SELECT v.id FROM project_file_version v "
        "WHERE v.tenant_id = i.tenant_id AND v.project_id = i.project_id "
        "AND v.file_id = i.file_id AND v.revision_no = i.file_revision_no LIMIT 1) AS version_id, "
        "(SELECT COALESCE(v.cleaned, 0) FROM project_file_version v "
        "WHERE v.tenant_id = i.tenant_id AND v.project_id = i.project_id "
        "AND v.file_id = i.file_id AND v.revision_no = i.file_revision_no LIMIT 1) AS cleaned "
        "FROM project_revision_item i WHERE i.tenant_id = ? AND i.project_id = ? "
        "AND i.revision_id = ? ORDER BY i.path ASC",
        (tenant_id, project_id, revision_id),
    )
    return [
        {
            "file_id": str(r[0]), "path": str(r[1]), "sha256": str(r[2]),
            "size": int(r[3]), "content_type": r[4],
            "file_revision_no": int(r[5]), "storage_rel": r[6],
            "version_id": str(r[7]) if r[7] else None,
            "cleaned": bool(r[8]) if r[8] is not None else False,
        }
        for r in rows
    ]
