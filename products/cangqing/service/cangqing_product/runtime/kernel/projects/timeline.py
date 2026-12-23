"""项目内操作记录时间线（P3-2）：只读聚合审查/修订/版本/Apply 关键事件。"""

from __future__ import annotations

import json
from typing import Any


def _cursor_parts(cursor: str | None) -> tuple[str | None, str | None]:
    if not cursor:
        return None, None
    raw = str(cursor)
    if "|" in raw:
        created_at, row_id = raw.split("|", 1)
        return created_at or None, row_id or None
    return raw, None


def _cursor_clause(cursor: str | None, params: list[Any]) -> str:
    created_at, row_id = _cursor_parts(cursor)
    if not created_at:
        return ""
    if row_id:
        params.extend([created_at, created_at, row_id])
        return " AND (created_at < ? OR (created_at = ? AND id < ?))"
    params.append(created_at)
    return " AND created_at < ?"


def project_file_history(
    db: Any, tenant_id: str, project_id: str, *,
    page: int = 1, page_size: int = 20, query: str | None = None,
) -> dict[str, Any]:
    """按文件分组的版本历史（分页）：每个文件一行，包含最新版本信息，版本明细另查。"""
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 20), 100))
    groups = db.query(
        "SELECT file_id, MAX(created_at) AS latest_at, COUNT(*) AS version_count "
        "FROM project_file_version WHERE tenant_id = ? AND project_id = ? "
        "AND COALESCE(legacy_unlinked, 0) = 0 AND file_id IS NOT NULL AND file_id <> '' "
        "GROUP BY file_id ORDER BY latest_at DESC, file_id DESC",
        (tenant_id, project_id),
    )
    needle = str(query or "").strip().lower()
    items: list[dict[str, Any]] = []
    for file_id, latest_at, version_count in groups:
        file_id_s = str(file_id or "")
        if not file_id_s:
            continue
        latest_rows = db.query(
            "SELECT id, revision_no, path, previous_path, size, sha256, content_type, deleted, "
            "change_type, source, actor, summary, created_at FROM project_file_version "
            "WHERE tenant_id = ? AND project_id = ? AND file_id = ? "
            "ORDER BY revision_no DESC, created_at DESC LIMIT 1",
            (tenant_id, project_id, file_id_s),
        )
        if not latest_rows:
            continue
        lr = latest_rows[0]
        live_rows = db.query(
            "SELECT path, revision_no FROM project_file "
            "WHERE tenant_id = ? AND project_id = ? AND file_id = ?",
            (tenant_id, project_id, file_id_s),
        )
        live = bool(live_rows)
        current_path = str(live_rows[0][0]) if live_rows else str(lr[2] or "")
        live_rev = int(live_rows[0][1] or 0) if live_rows else None
        if needle:
            haystack = f"{current_path} {file_id_s}".lower()
            if needle not in haystack:
                continue
        latest_deleted = bool(lr[7]) or not live
        tags: list[str] = []
        try:
            for (tag_name,) in db.query(
                "SELECT tag_name FROM artifact_version_tag "
                "WHERE tenant_id = ? AND project_id = ? AND version_id = ? "
                "ORDER BY created_at ASC",
                (tenant_id, project_id, str(lr[0])),
            ):
                tags.append(str(tag_name))
        except Exception:  # noqa: BLE001 - 旧库尚未应用 067
            tags = []
        items.append({
            "file_id": file_id_s,
            "path": current_path,
            "live": live,
            "deleted": latest_deleted,
            "revision_no": live_rev if live_rev is not None else (
                int(lr[1]) if lr[1] is not None else None
            ),
            "latest_revision_no": int(lr[1]) if lr[1] is not None else None,
            "version_count": int(version_count or 0),
            "latest_at": str(lr[12] or latest_at or ""),
            "latest_version_id": str(lr[0]),
            "latest_change_type": str(lr[8] or ""),
            "latest_source": str(lr[9] or ""),
            "latest_actor": str(lr[10] or ""),
            "latest_summary": str(lr[11] or ""),
            "tags": tags,
        })
    total = len(items)
    start = (page - 1) * page_size
    page_items = items[start:start + page_size]
    return {
        "items": page_items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "has_more": start + page_size < total,
    }


def project_timeline(
    db: Any, tenant_id: str, project_id: str, *, limit: int = 50, cursor: str | None = None,
) -> dict[str, Any]:
    """聚合 artifact_review / project_revision / project_file_version / artifact_apply_log。"""
    limit = max(1, min(int(limit or 50), 200))
    fetch_limit = limit + 1
    events: list[dict[str, Any]] = []

    # 1) artifact_review
    params: list[Any] = [tenant_id, project_id]
    where = " WHERE tenant_id = ? AND project_id = ?"
    clause = _cursor_clause(cursor, params)
    try:
        rows = db.query(
            "SELECT id, change_set_id, file_change_id, scope, actor_type, actor, action, "
            "reason_code, comment, created_at FROM artifact_review"
            f"{where}{clause} ORDER BY created_at DESC, id DESC LIMIT ?",
            (*params, fetch_limit),
        )
        item_map: dict[str, str] = {}
        change_ids = {str(r[1]) for r in rows if r[1]}
        if change_ids:
            try:
                for item_id, file_id, old_path, new_path in db.query(
                    "SELECT id, file_id, old_path, new_path FROM artifact_file_change "
                    f"WHERE tenant_id = ? AND change_set_id IN ({','.join('?' for _ in change_ids)})",
                    (tenant_id, *sorted(change_ids)),
                ):
                    item_map[str(item_id)] = str(new_path or old_path or file_id or "")
            except Exception:  # noqa: BLE001
                item_map = {}
        for r in rows:
            events.append({
                "kind": "review",
                "id": str(r[0]),
                "source_table": "artifact_review",
                "action": str(r[6]),
                "actor": str(r[5] or ""),
                "actor_type": str(r[4] or ""),
                "scope": r[3],
                "reason_code": r[7],
                "summary": str(r[8] or ""),
                "change_set_id": r[1],
                "file_change_id": r[2],
                "path": item_map.get(str(r[2]), "") if r[2] else "",
                "created_at": str(r[9]),
            })
    except Exception:  # noqa: BLE001
        pass

    # 2) project_revision
    params = [tenant_id, project_id]
    clause = _cursor_clause(cursor, params)
    try:
        rows = db.query(
            "SELECT id, seq, source, change_set_id, apply_id, actor, summary, file_count, "
            "parent_revision_id, created_at FROM project_revision"
            f"{where}{clause} ORDER BY created_at DESC, id DESC LIMIT ?",
            (*params, fetch_limit),
        )
        for r in rows:
            events.append({
                "kind": "revision",
                "id": str(r[0]),
                "source_table": "project_revision",
                "action": str(r[2]),
                "actor": str(r[5] or ""),
                "actor_type": "",
                "summary": str(r[6] or ""),
                "seq": int(r[1]),
                "file_count": int(r[7] or 0),
                "change_set_id": r[3],
                "apply_id": r[4],
                "revision_id": str(r[0]),
                "parent_revision_id": r[8],
                "created_at": str(r[9]),
            })
    except Exception:  # noqa: BLE001
        pass

    # 3) project_file_version
    params = [tenant_id, project_id]
    clause = _cursor_clause(cursor, params)
    try:
        rows = db.query(
            "SELECT id, file_id, revision_no, path, change_type, source, actor, summary, "
            "change_set_id, created_at FROM project_file_version "
            "WHERE tenant_id = ? AND project_id = ? AND legacy_unlinked = 0"
            f"{clause} ORDER BY created_at DESC, id DESC LIMIT ?",
            (*params, fetch_limit),
        )
        for r in rows:
            events.append({
                "kind": "version",
                "id": str(r[0]),
                "source_table": "project_file_version",
                "action": str(r[4]),
                "actor": str(r[6] or ""),
                "actor_type": "",
                "summary": str(r[7] or ""),
                "file_id": str(r[1] or ""),
                "revision_no": int(r[2]) if r[2] is not None else None,
                "path": str(r[3] or ""),
                "version_source": str(r[5] or ""),
                "change_set_id": r[8],
                "version_id": str(r[0]),
                "created_at": str(r[9]),
            })
    except Exception:  # noqa: BLE001
        pass

    # 4) artifact_apply_log（关键提交/回滚/恢复事件）
    params = [tenant_id, project_id]
    clause = _cursor_clause(cursor, params)
    try:
        rows = db.query(
            "SELECT id, change_set_id, scope, apply_status, recovery_state, plan, created_at "
            "FROM artifact_apply_log WHERE tenant_id = ? AND project_id = ? "
            "AND (apply_status IN ('committed', 'aborted', 'recovered') "
            "OR recovery_state = 'manual_required')"
            f"{clause} ORDER BY created_at DESC, id DESC LIMIT ?",
            (*params, fetch_limit),
        )
        for r in rows:
            try:
                plan = json.loads(r[5] or "{}")
            except (TypeError, ValueError):
                plan = {}
            events.append({
                "kind": "apply",
                "id": str(r[0]),
                "source_table": "artifact_apply_log",
                "action": str(r[2]),
                "actor": str(plan.get("actor") or "system"),
                "actor_type": str(plan.get("actor_type") or "system"),
                "summary": str(plan.get("comment") or ""),
                "apply_status": str(r[3]),
                "recovery_state": str(r[4]),
                "change_set_id": r[1],
                "apply_id": str(r[0]),
                "created_at": str(r[6]),
            })
    except Exception:  # noqa: BLE001
        pass

    events.sort(key=lambda e: (str(e.get("created_at") or ""), str(e.get("id") or "")), reverse=True)
    has_more = len(events) > limit
    page = events[:limit]
    next_cursor = None
    if has_more and page:
        next_cursor = f"{page[-1].get('created_at') or ''}|{page[-1].get('id') or ''}"
    return {"items": page, "next_cursor": next_cursor, "has_more": has_more}
