"""ChangeService：Agent 文件变更提案、Staging、Blob、读己写与审查状态机。"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cangqing_product.runtime.kernel.projects import config
from cangqing_product.runtime.kernel.projects.blobs import BlobStore, blob_rel, now_iso
from cangqing_product.runtime.kernel.projects.diff import compute_diff
from cangqing_product.runtime.kernel.projects.errors import (
    ChangeConflict,
    ChangeError,
    ChangeNotFound,
    ChangePermissionDenied,
    StagingConflict,
)
from cangqing_product.runtime.kernel.projects.revisions import (
    create_project_revision,
    live_file_rows,
)
from cangqing_product.runtime.kernel.projects.store import ProjectError, ProjectStore
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.tenant import resolve_tenant_id

logger = logging.getLogger("cangqing_product.runtime.kernel.projects.changes")

OPEN_ITEM_STATUSES = ("pending", "conflict")
TERMINAL_CHANGE_SET_STATUSES = ("accepted", "rejected", "superseded")
#: 交付型文档格式：同一轮同时产出文档与辅助脚本/图片时，辅助文件按中间产物自动接受。
FINAL_DELIVERABLE_EXTS = frozenset({"docx", "xlsx", "pptx", "pdf", "md", "markdown"})


def _loads(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(str(raw or "{}"))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def intermediate_paths_from_meta(meta: Any) -> set[str]:
    """从 change_set.origin_meta 读取中间产物路径集合（不计入文件变更展示/统计）。"""
    data = _loads(meta)
    raw = data.get("intermediate_paths") or []
    if not isinstance(raw, list):
        return set()
    paths: set[str] = set()
    for path in raw:
        rel = str(path).replace("\\", "/").lstrip("/").strip()
        if not rel or _is_final_deliverable(rel):
            continue
        paths.add(rel)
    return paths


def _is_intermediate_item(item: dict[str, Any], paths: set[str]) -> bool:
    if not paths:
        return False
    return (
        str(item.get("new_path") or "") in paths
        or str(item.get("old_path") or "") in paths
    )


def _path_ext(path: Any) -> str:
    name = str(path or "").replace("\\", "/").rsplit("/", 1)[-1]
    if "." not in name:
        return ""
    return name.rsplit(".", 1)[-1].lower()


def _is_final_deliverable(path: Any) -> bool:
    return _path_ext(path) in FINAL_DELIVERABLE_EXTS


@dataclass
class ChangeContext:
    """执行来源上下文：贯穿 runner → 工具装配 → ChangeService。"""

    session_id: str | None = None
    employee_id: str | None = None
    user_id: str | None = None
    origin_type: str = "unknown"
    origin_id: str = ""
    origin_meta: dict[str, Any] = field(default_factory=dict)
    turn_key: str = ""
    round_id: str | None = None
    title: str = ""

    def __post_init__(self) -> None:
        if not self.turn_key:
            if self.round_id:
                self.turn_key = str(self.round_id)
            elif self.session_id:
                self.turn_key = f"{self.session_id}:{uuid.uuid4().hex[:12]}"
            else:
                self.turn_key = f"turn:{uuid.uuid4().hex}"
        if self.origin_type == "unknown":
            if self.session_id:
                self.origin_type = "web_session"
            else:
                self.origin_type = "unknown"
            if self.session_id and not self.origin_id:
                self.origin_id = self.session_id
        if self.origin_meta is None:
            self.origin_meta = {}


def record_audit(
    db: Database, *, action: str, target: str, actor: str,
    detail: dict[str, Any] | None = None, employee_id: str | None = None,
    session_id: str | None = None,
) -> None:
    """统一审计留痕（失败不阻断业务）。"""
    try:
        from cangqing_product.runtime.audit.admin import record_admin_action

        record_admin_action(
            db, actor=actor or "system", action=action, target=target,
            detail=detail or {}, employee_id=employee_id, session_id=session_id,
        )
    except Exception:  # noqa: BLE001
        logger.exception("文件变更审计留痕失败: action=%s target=%s", action, target)


def insert_review(
    db: Database, *, tenant_id: str, project_id: str, change_set_id: str,
    file_change_id: str | None, scope: str, actor_type: str, actor: str,
    action: str, reason_code: str | None = None, comment: str = "",
) -> str:
    """写 artifact_review；严格校验 scope 与 file_change_id 语义。"""
    if scope == "file":
        if not file_change_id:
            raise ChangeError("scope=file 的审查记录必须带 file_change_id")
    elif file_change_id:
        raise ChangeError("scope=change_set/project 的审查记录不得带 file_change_id")
    review_id = uuid.uuid4().hex
    db.execute(
        "INSERT INTO artifact_review "
        "(id, tenant_id, project_id, change_set_id, file_change_id, scope, actor_type, "
        "actor, action, reason_code, comment, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            review_id, tenant_id, project_id, change_set_id, file_change_id, scope,
            actor_type, actor, action, reason_code, comment or "", now_iso(),
        ),
    )
    return review_id


def recompute_change_set_status(
    db: Database, *, tenant_id: str, change_set_id: str, touch: bool = True,
) -> tuple[str, bool]:
    rows = db.query(
        "SELECT status FROM artifact_file_change WHERE tenant_id = ? AND change_set_id = ?",
        (tenant_id, change_set_id),
    )
    statuses = [str(r[0]) for r in rows]
    pending = sum(1 for s in statuses if s == "pending")
    conflict = sum(1 for s in statuses if s == "conflict")
    accepted = sum(1 for s in statuses if s == "accepted")
    rejected = sum(1 for s in statuses if s == "rejected")
    superseded = sum(1 for s in statuses if s == "superseded")
    open_items = pending + conflict
    open_flag = open_items > 0
    if open_items > 0:
        handled = accepted + rejected + superseded
        status = "partial" if handled > 0 else "pending"
    elif not statuses:
        status = "pending"
    elif accepted > 0 and rejected == 0 and superseded == 0:
        status = "accepted"
    elif rejected > 0 and accepted == 0 and superseded == 0:
        status = "rejected"
    elif superseded > 0 and accepted == 0:
        status = "superseded"
    elif accepted > 0:
        status = "partial"
    elif rejected > 0 and superseded > 0:
        status = "partial"
    else:
        status = "partial"
    if touch:
        now = now_iso()
        if not open_flag:
            db.execute(
                "UPDATE artifact_change_set SET status = ?, updated_at = ?, "
                "reviewed_at = COALESCE(reviewed_at, ?) WHERE tenant_id = ? AND id = ?",
                (status, now, now, tenant_id, change_set_id),
            )
        else:
            db.execute(
                "UPDATE artifact_change_set SET status = ?, updated_at = ? "
                "WHERE tenant_id = ? AND id = ?",
                (status, now, tenant_id, change_set_id),
            )
    return status, open_flag


def change_set_payload(row: tuple) -> dict[str, Any]:
    return {
        "id": str(row[0]),
        "project_id": str(row[1]),
        "origin_type": row[2],
        "origin_id": row[3] or "",
        "origin_meta": _loads(row[4]),
        "session_id": row[5],
        "employee_id": row[6],
        "parent_change_set_id": row[7],
        "turn_key": row[8],
        "title": row[9] or "",
        "summary": row[10] or "",
        "status": row[11],
        "created_at": str(row[12]),
        "updated_at": str(row[13]),
        "reviewed_at": str(row[14]) if row[14] else None,
        "reviewed_by": row[15],
    }


CHANGE_SET_COLUMNS = (
    "id, project_id, origin_type, origin_id, origin_meta, session_id, employee_id, "
    "parent_change_set_id, turn_key, title, summary, status, created_at, updated_at, "
    "reviewed_at, reviewed_by"
)


def change_item_payload(row: tuple) -> dict[str, Any]:
    return {
        "id": str(row[0]),
        "change_set_id": str(row[1]),
        "file_id": str(row[2]),
        "change_type": row[3],
        "old_path": row[4],
        "new_path": row[5],
        "base_sha": row[6],
        "base_revision_no": int(row[7] or 0),
        "new_sha": row[8],
        "new_size": int(row[9]) if row[9] is not None else None,
        "new_content_type": row[10],
        "storage_rel": row[11],
        "status": row[12],
        "conflict_reason": row[13],
        "lock_version": int(row[14] or 1),
        "created_at": str(row[15]),
        "updated_at": str(row[16]),
    }


CHANGE_ITEM_COLUMNS = (
    "id, change_set_id, file_id, change_type, old_path, new_path, base_sha, "
    "base_revision_no, new_sha, new_size, new_content_type, storage_rel, status, "
    "conflict_reason, lock_version, created_at, updated_at"
)


def change_service_for(db: Database, *, tenant_id: str | None = None, store: ProjectStore | None = None) -> "ChangeService":
    return ChangeService(db, tenant_id=tenant_id, store=store)


class ChangeService:
    """统一文件变更提案服务：所有 Agent 文件操作经此进入 staging/提案。"""

    def __init__(
        self, db: Database, *, tenant_id: str | None = None,
        store: ProjectStore | None = None, data_root: Path | None = None,
    ) -> None:
        self.db = db
        self.tenant_id = resolve_tenant_id(tenant_id, db)
        self.store = store or ProjectStore(
            db, data_root=data_root, tenant_id=self.tenant_id
        )
        self.root = self.store.root
        self.blobs = BlobStore(self.root)

    # ------------------------------------------------------------- helpers
    def _new_db(self) -> Database:
        return Database(self.db.url, tenant_id=self.tenant_id, busy_timeout_ms=5000)

    def _audit_denied(self, project_id: str, ctx: ChangeContext, reason: str, action: str = "agent_file_write_denied") -> None:
        detail = {
            "project_id": project_id,
            "reason": reason,
            "origin_type": ctx.origin_type,
            "origin_id": ctx.origin_id,
            "origin_meta": ctx.origin_meta,
            "turn_key": ctx.turn_key,
        }
        record_audit(
            self.db, action=action, target=project_id, actor="system",
            detail=detail, employee_id=ctx.employee_id, session_id=ctx.session_id,
        )

    def _require_project(self, project_id: str, *, active: bool = True) -> dict[str, Any]:
        project = self.store.get(project_id, include_archived=True)
        if project is None:
            raise ChangeNotFound("项目不存在", code="project_not_found")
        if active and project.get("status") == "archived":
            raise ChangeError("项目已归档，请先恢复后再执行此操作", status_code=409, code="project_archived")
        return project

    def _safe_rel(self, rel_path: str) -> str:
        try:
            return self.store._safe_rel(rel_path)
        except ProjectError as exc:
            raise ChangeError(str(exc), status_code=400, code="invalid_path") from exc

    def _get_cs_row(self, project_id: str, change_set_id: str) -> tuple | None:
        rows = self.db.query(
            f"SELECT {CHANGE_SET_COLUMNS} FROM artifact_change_set "
            "WHERE tenant_id = ? AND project_id = ? AND id = ?",
            (self.tenant_id, project_id, change_set_id),
        )
        return rows[0] if rows else None

    def _get_items(self, change_set_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            f"SELECT {CHANGE_ITEM_COLUMNS} FROM artifact_file_change "
            "WHERE tenant_id = ? AND change_set_id = ? ORDER BY created_at ASC, id ASC",
            (self.tenant_id, change_set_id),
        )
        return [change_item_payload(r) for r in rows]

    def _stats(self, change_set_id: str) -> dict[str, int]:
        rows = self.db.query(
            "SELECT origin_meta FROM artifact_change_set WHERE tenant_id = ? AND id = ?",
            (self.tenant_id, change_set_id),
        )
        intermediate = intermediate_paths_from_meta(rows[0][0]) if rows else set()
        stats = {"added": 0, "modified": 0, "deleted": 0, "renamed": 0}
        for item in self._get_items(change_set_id):
            if _is_intermediate_item(item, intermediate):
                continue
            key = item["change_type"]
            if key in stats:
                stats[key] += 1
        return stats

    def mark_intermediate(
        self, project_id: str, change_set_id: str, paths: list[str] | tuple[str, ...],
    ) -> list[str]:
        """把技能输入等中间产物标记为不计入文件变更展示/统计。

        仅标记本提案中新增（added）且仍 pending 的路径；文件仍作为待审查条目保留在
        pending 覆盖层供同轮技能/模型读取，整单接受/拒绝时仍随提案一起生效。
        """
        row = self._get_cs_row(project_id, change_set_id)
        if not row:
            return []
        items = self._get_items(change_set_id)
        eligible = {
            str(item.get("new_path") or "")
            for item in items
            if item["change_type"] == "added"
            and item["status"] in OPEN_ITEM_STATUSES
            and item.get("new_path")
        }
        marked: list[str] = []
        for raw in paths or []:
            try:
                rel = self._safe_rel(str(raw))
            except ChangeError:
                continue
            if rel in eligible and not _is_final_deliverable(rel):
                marked.append(rel)
        marked = sorted(set(marked))
        if not marked:
            return []
        meta = _loads(row[4])
        existing = intermediate_paths_from_meta(meta)
        existing.update(marked)
        meta["intermediate_paths"] = sorted(existing)
        self.db.execute(
            "UPDATE artifact_change_set SET origin_meta = ?, updated_at = ? "
            "WHERE tenant_id = ? AND project_id = ? AND id = ?",
            (json.dumps(meta, ensure_ascii=False), now_iso(), self.tenant_id, project_id, change_set_id),
        )
        self._update_cs_summary(change_set_id)
        return marked

    def auto_accept_turn_deliverables(
        self, project_id: str, turn_key: str,
    ) -> list[dict[str, Any]]:
        """消费端对话最终交付文档自动入库（保留版本历史）。

        仅处理本轮变更集中待审查的正式交付格式（docx/xlsx/pptx/pdf/md），
        接受后成为正式 project_file，便于对话文件卡片、项目文件与小程序展示。
        控制台仍走通用 Diff 审查，不调用本方法。
        """
        if not project_id or not turn_key:
            return []
        rows = self.db.query(
            "SELECT id FROM artifact_change_set WHERE tenant_id = ? AND project_id = ? "
            "AND turn_key = ? AND status IN ('pending', 'partial')",
            (self.tenant_id, project_id, str(turn_key)),
        )
        if not rows:
            return []
        cs_id = str(rows[0][0])
        items = self._get_items(cs_id)
        targets = [
            item for item in items
            if item["status"] == "pending"
            and item["change_type"] in ("added", "modified", "renamed")
            and item.get("new_path")
            and _is_final_deliverable(item.get("new_path"))
        ]
        if not targets:
            return []
        file_ids = list(dict.fromkeys(str(item["file_id"]) for item in targets))
        from cangqing_product.runtime.kernel.projects.apply import ApplyEngine

        try:
            ApplyEngine(
                self.db, tenant_id=self.tenant_id, store=self.store,
            ).accept(
                project_id, cs_id, file_ids=file_ids,
                actor="system", actor_type="system",
                comment="对话交付文档自动入库",
            )
        except Exception:  # noqa: BLE001 - 自动入库失败保留待审查
            logger.warning(
                "交付文档自动入库失败: project=%s change_set=%s paths=%s",
                project_id, cs_id, [item.get("new_path") for item in targets],
                exc_info=True,
            )
            return []
        self._update_cs_summary(cs_id)
        out: list[dict[str, Any]] = []
        for item in targets:
            path = str(item.get("new_path") or "")
            live = self._project_file_by_path(project_id, path)
            if not live:
                continue
            out.append({
                "path": path,
                "size": int(live.get("size") or 0),
                "sha256": str(live.get("sha256") or ""),
                "content_type": str(live.get("content_type") or ""),
                "file_id": str(live.get("file_id") or ""),
            })
        return out

    def auto_accept_turn_intermediates(
        self, project_id: str, turn_key: str,
    ) -> list[str]:
        """按轮次自动接受中间产物（新增的脚本/图片/JSON 等），不留在待审查列表。"""
        if not project_id or not turn_key:
            return []
        rows = self.db.query(
            "SELECT id FROM artifact_change_set WHERE tenant_id = ? AND project_id = ? "
            "AND turn_key = ? AND status IN ('pending', 'partial')",
            (self.tenant_id, project_id, str(turn_key)),
        )
        if not rows:
            return []
        return self.auto_accept_intermediates(project_id, str(rows[0][0]))

    def auto_accept_intermediates(self, project_id: str, change_set_id: str) -> list[str]:
        """把已标记或伴随正式文档产出的中间产物直接应用为正式文件。

        判定：本提案中仍 pending 的「新增」文件，满足任一条件即视为中间产物：
        1. 已被 mark_intermediate 标记（如技能参数引用过的输入脚本/JSON）；
        2. 同一提案存在 docx/xlsx/pptx/pdf/md 等交付文档，且该文件不是交付格式。
        中间产物直接接受后不再出现在待审查列表；仍写入 origin_meta.intermediate_paths
        以便审查详情/统计过滤。
        """
        row = self._get_cs_row(project_id, change_set_id)
        if not row:
            return []
        items = self._get_items(change_set_id)
        pending_files = [
            item for item in items
            if item["status"] == "pending"
            and item["change_type"] in ("added", "modified")
            and item.get("new_path")
        ]
        if not pending_files:
            return []
        existing = intermediate_paths_from_meta(row[4])
        has_final = any(
            item["status"] in OPEN_ITEM_STATUSES
            and item["change_type"] in ("added", "modified", "renamed")
            and _is_final_deliverable(item.get("new_path") or item.get("old_path"))
            for item in items
        )
        chosen = [
            item for item in pending_files
            if not _is_final_deliverable(item.get("new_path"))
            and (
                str(item.get("new_path") or "") in existing
                or has_final
            )
        ]
        if not chosen:
            return []
        file_ids = list(dict.fromkeys(str(item["file_id"]) for item in chosen))
        paths = sorted({str(item["new_path"]) for item in chosen})
        from cangqing_product.runtime.kernel.projects.apply import ApplyEngine

        try:
            ApplyEngine(
                self.db, tenant_id=self.tenant_id, store=self.store,
            ).accept(
                project_id, change_set_id, file_ids=file_ids,
                actor="system", actor_type="system",
                comment="自动接受中间产物",
            )
        except Exception:  # noqa: BLE001 - 自动接受失败保留待审查，不影响本轮回复
            logger.warning(
                "中间产物自动接受失败: project=%s change_set=%s paths=%s",
                project_id, change_set_id, paths, exc_info=True,
            )
            return []
        meta = _loads(row[4])
        existing.update(paths)
        meta["intermediate_paths"] = sorted(existing)
        self.db.execute(
            "UPDATE artifact_change_set SET origin_meta = ?, updated_at = ? "
            "WHERE tenant_id = ? AND project_id = ? AND id = ?",
            (json.dumps(meta, ensure_ascii=False), now_iso(), self.tenant_id, project_id, change_set_id),
        )
        self._update_cs_summary(change_set_id)
        return paths

    def _update_cs_summary(self, change_set_id: str, *, title: str | None = None) -> None:
        stats = self._stats(change_set_id)
        parts = []
        mapping = (("added", "新增"), ("modified", "修改"), ("deleted", "删除"), ("renamed", "重命名"))
        for key, label in mapping:
            if stats.get(key):
                parts.append(f"{label} {stats[key]}")
        summary = "、".join(parts) if parts else "文件变更"
        if title:
            self.db.execute(
                "UPDATE artifact_change_set SET title = ?, summary = ?, updated_at = ? "
                "WHERE tenant_id = ? AND id = ?",
                (title, summary, now_iso(), self.tenant_id, change_set_id),
            )
        else:
            self.db.execute(
                "UPDATE artifact_change_set SET summary = ?, updated_at = ? "
                "WHERE tenant_id = ? AND id = ?",
                (summary, now_iso(), self.tenant_id, change_set_id),
            )

    def _get_or_create_change_set(
        self, project_id: str, ctx: ChangeContext, *, title: str = "",
    ) -> tuple[str, bool]:
        """按 turn_key 幂等复用或创建提案；返回 (change_set_id, created)。"""
        if not ctx.turn_key:
            ctx.turn_key = f"turn:{uuid.uuid4().hex}"
        rows = self.db.query(
            "SELECT id, status FROM artifact_change_set "
            "WHERE tenant_id = ? AND project_id = ? AND turn_key = ?",
            (self.tenant_id, project_id, ctx.turn_key),
        )
        if rows:
            if str(rows[0][1]) in TERMINAL_CHANGE_SET_STATUSES:
                raise ChangeError(
                    "当前执行轮次的变更提案已结束，不能继续写入",
                    status_code=409, code="change_set_closed",
                )
            return str(rows[0][0]), False
        parent_id = None
        if ctx.origin_type and (ctx.origin_id or ctx.session_id):
            if ctx.origin_id:
                parent_rows = self.db.query(
                    "SELECT id FROM artifact_change_set WHERE tenant_id = ? AND project_id = ? "
                    "AND origin_type = ? AND origin_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
                    (self.tenant_id, project_id, ctx.origin_type, ctx.origin_id),
                )
            else:
                parent_rows = self.db.query(
                    "SELECT id FROM artifact_change_set WHERE tenant_id = ? AND project_id = ? "
                    "AND origin_type = ? AND session_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
                    (self.tenant_id, project_id, ctx.origin_type, ctx.session_id),
                )
            if parent_rows:
                parent_id = str(parent_rows[0][0])
        elif ctx.session_id:
            parent_rows = self.db.query(
                "SELECT id FROM artifact_change_set WHERE tenant_id = ? AND project_id = ? "
                "AND session_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
                (self.tenant_id, project_id, ctx.session_id),
            )
            if parent_rows:
                parent_id = str(parent_rows[0][0])
        cs_id = uuid.uuid4().hex
        now = now_iso()
        title_value = title or ctx.title or "文件变更提案"
        self.db.execute(
            "INSERT INTO artifact_change_set "
            "(id, tenant_id, project_id, origin_type, origin_id, origin_meta, session_id, "
            "employee_id, parent_change_set_id, turn_key, title, summary, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                cs_id, self.tenant_id, project_id, ctx.origin_type or "unknown",
                str(ctx.origin_id or ""),
                json.dumps(ctx.origin_meta or {}, ensure_ascii=False),
                ctx.session_id, ctx.employee_id, parent_id, ctx.turn_key,
                title_value, "", "pending", now, now,
            ),
        )
        return cs_id, True

    def _project_file_by_path(self, project_id: str, rel: str) -> dict[str, Any] | None:
        rows = self.db.query(
            "SELECT id, file_id, revision_no, size, sha256, content_type FROM project_file "
            "WHERE tenant_id = ? AND project_id = ? AND path = ?",
            (self.tenant_id, project_id, rel),
        )
        if not rows:
            return None
        r = rows[0]
        return {
            "id": str(r[0]), "file_id": str(r[1] or r[0]),
            "revision_no": int(r[2] or 1), "size": int(r[3] or 0),
            "sha256": str(r[4]), "content_type": str(r[5] or "application/octet-stream"),
        }

    def _project_file_by_id(self, project_id: str, file_id: str) -> dict[str, Any] | None:
        rows = self.db.query(
            "SELECT id, file_id, path, revision_no, size, sha256, content_type "
            "FROM project_file WHERE tenant_id = ? AND project_id = ? AND file_id = ?",
            (self.tenant_id, project_id, file_id),
        )
        if not rows:
            return None
        r = rows[0]
        return {
            "id": str(r[0]), "file_id": str(r[1] or r[0]), "path": str(r[2]),
            "revision_no": int(r[3] or 1), "size": int(r[4] or 0),
            "sha256": str(r[5]), "content_type": str(r[6] or "application/octet-stream"),
        }

    def _find_pending_item(
        self, change_set_id: str, *, file_id: str | None = None,
        new_path: str | None = None, old_path: str | None = None,
    ) -> dict[str, Any] | None:
        if file_id:
            rows = self.db.query(
                f"SELECT {CHANGE_ITEM_COLUMNS} FROM artifact_file_change "
                "WHERE tenant_id = ? AND change_set_id = ? AND file_id = ? "
                "AND status = 'pending' ORDER BY created_at DESC LIMIT 1",
                (self.tenant_id, change_set_id, file_id),
            )
            if rows:
                return change_item_payload(rows[0])
            # 已确定 file_id 时不再按路径误匹配其它文件身份的变更项
            return None
        if new_path:
            rows = self.db.query(
                f"SELECT {CHANGE_ITEM_COLUMNS} FROM artifact_file_change "
                "WHERE tenant_id = ? AND change_set_id = ? AND new_path = ? "
                "AND status = 'pending' ORDER BY created_at DESC LIMIT 1",
                (self.tenant_id, change_set_id, new_path),
            )
            if rows:
                return change_item_payload(rows[0])
        if old_path:
            rows = self.db.query(
                f"SELECT {CHANGE_ITEM_COLUMNS} FROM artifact_file_change "
                "WHERE tenant_id = ? AND change_set_id = ? AND old_path = ? "
                "AND status = 'pending' ORDER BY created_at DESC LIMIT 1",
                (self.tenant_id, change_set_id, old_path),
            )
            if rows:
                return change_item_payload(rows[0])
        return None

    # ------------------------------------------------------------- staging
    def _stage_cas_content(
        self, *, project_id: str, change_set_id: str, ctx: ChangeContext,
        rel: str, content: bytes, content_type: str,
        sha: str, storage_rel: str,
    ) -> dict[str, Any]:
        """候选 → Blob → DB CAS → 物化 staging。"""
        live = self._project_file_by_path(project_id, rel)
        existing = (
            self._find_pending_item(change_set_id, file_id=live["file_id"])
            if live else self._find_pending_item(change_set_id, new_path=rel)
        )
        if existing is not None:
            item_id = existing["id"]
            raw_lock_version = existing.get("lock_version")
            expected_lock_version = int(raw_lock_version) if raw_lock_version is not None else 1
            for attempt in range(6):
                ldb = self._new_db()
                try:
                    with ldb.transaction():
                        rows = ldb.query(
                            "SELECT lock_version, status, change_type FROM artifact_file_change "
                            "WHERE tenant_id = ? AND id = ?",
                            (self.tenant_id, item_id),
                        )
                        if not rows or str(rows[0][1]) != "pending":
                            raise ChangeError("变更项已不在待审查状态", status_code=409, code="staging_conflict")
                        cur = ldb.execute(
                            "UPDATE artifact_file_change SET new_sha = ?, storage_rel = ?, "
                            "new_size = ?, new_content_type = ?, lock_version = lock_version + 1, "
                            "updated_at = ? WHERE tenant_id = ? AND id = ? AND lock_version = ?",
                            (
                                sha, storage_rel, len(content), content_type, now_iso(),
                                self.tenant_id, item_id, expected_lock_version,
                            ),
                        )
                        if not cur or not cur.rowcount:
                            raise StagingConflict("并发写入冲突，请基于最新内容重试")
                    item = next(i for i in self._get_items(change_set_id) if i["id"] == item_id)
                    self._materialize_staged(change_set_id, item, content)
                    self._update_cs_summary(change_set_id)
                    return {
                        "ok": True, "pending_review": True,
                        "change_set_id": change_set_id, "item_id": item_id,
                        "file_id": item["file_id"], "path": item.get("new_path") or rel,
                        "new_path": item.get("new_path") or rel,
                        "change_type": item["change_type"],
                        "size": len(content), "sha256": sha, "status": "pending",
                    }
                except StagingConflict:
                    # CAS 失败绝不覆盖已生效 staging：直接返回冲突，由调用方基于最新内容重试
                    raise
                except sqlite3.OperationalError as exc:
                    message = str(exc).lower()
                    if attempt >= 4 or ("locked" not in message and "busy" not in message):
                        raise StagingConflict("并发写入冲突，请基于最新内容重试") from exc
                    time.sleep(0.02)
                finally:
                    ldb.close()
            raise StagingConflict("并发写入冲突，请基于最新内容重试")

        # 新变更项
        if live:
            file_id = live["file_id"]
            change_type = "modified"
            old_path = rel
            base_sha = live["sha256"]
            base_rev = live["revision_no"]
        else:
            file_id = uuid.uuid4().hex
            change_type = "added"
            old_path = None
            base_sha = None
            base_rev = 0
        item_id = uuid.uuid4().hex
        now = now_iso()
        for attempt in range(6):
            ldb = self._new_db()
            try:
                with ldb.transaction():
                    # 锁内再次检查同文件/同路径（并发新增同一路径合并为同项）
                    rows = ldb.query(
                        f"SELECT {CHANGE_ITEM_COLUMNS} FROM artifact_file_change "
                        "WHERE tenant_id = ? AND change_set_id = ? AND status = 'pending' "
                        "AND (file_id = ? OR new_path = ?) ORDER BY created_at ASC LIMIT 1",
                        (self.tenant_id, change_set_id, file_id, rel),
                    )
                    if rows:
                        # 预读时未发现变更项、事务内却出现：其它并发写入已先行生效，拒绝覆盖
                        raise StagingConflict("并发写入冲突，请基于最新内容重试")
                    else:
                        ldb.execute(
                            "INSERT INTO artifact_file_change "
                            "(id, tenant_id, project_id, change_set_id, file_id, change_type, "
                            "old_path, new_path, base_sha, base_revision_no, new_sha, new_size, "
                            "new_content_type, storage_rel, status, conflict_reason, lock_version, "
                            "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                item_id, self.tenant_id, project_id, change_set_id, file_id,
                                change_type, old_path, rel, base_sha, base_rev, sha,
                                len(content), content_type, storage_rel, "pending", None, 1,
                                now, now,
                            ),
                        )
                item = next(i for i in self._get_items(change_set_id) if i["id"] == item_id)
                self._materialize_staged(change_set_id, item, content)
                self._update_cs_summary(change_set_id)
                return {
                    "ok": True, "pending_review": True,
                    "change_set_id": change_set_id, "item_id": item_id,
                    "file_id": item["file_id"], "path": rel, "new_path": rel,
                    "change_type": item["change_type"],
                    "size": len(content), "sha256": sha, "status": "pending",
                }
            except StagingConflict:
                raise
            except (sqlite3.OperationalError, sqlite3.IntegrityError) as exc:
                message = str(exc).lower()
                if type(exc).__name__ == "IntegrityError":
                    if attempt >= 1:
                        raise StagingConflict("并发写入冲突，请基于最新内容重试") from exc
                elif attempt >= 4 or ("locked" not in message and "busy" not in message):
                    raise StagingConflict("并发写入冲突，请基于最新内容重试") from exc
                time.sleep(0.02)
            finally:
                ldb.close()
        raise StagingConflict("并发写入冲突，请基于最新内容重试")

    def _materialize_staged(self, change_set_id: str, item: dict[str, Any], content: bytes | None = None) -> None:
        change_type = item.get("change_type")
        old_path = item.get("old_path")
        new_path = item.get("new_path")
        if content is None and item.get("storage_rel"):
            try:
                content = self.blobs.read(str(item["storage_rel"]))
            except (OSError, ChangeError):
                content = None
        if change_type == "deleted":
            if old_path:
                self.blobs.remove_staged_path(change_set_id, old_path)
        elif new_path:
            if old_path and old_path != new_path:
                self.blobs.remove_staged_path(change_set_id, old_path)
            if content is not None:
                self.blobs.materialize(change_set_id, new_path, content)

    def stage_write(
        self, project_id: str, rel_path: str, content: bytes,
        content_type: str = "text/plain; charset=utf-8",
        ctx: ChangeContext | None = None,
    ) -> dict[str, Any]:
        """Agent 文本写入（新增/修改）→ 待审查提案；正式文件始终不变。"""
        ctx = ctx or ChangeContext()
        if not config.review_enabled():
            self._audit_denied(project_id, ctx, "file_review_disabled")
            raise ChangeError(
                "文件变更审查已关闭，禁止 Agent 修改正式文件",
                status_code=403, code="file_review_disabled",
            )
        self._require_project(project_id)
        if len(content) > 20 * 1024 * 1024:
            raise ChangeError("单个文件不能超过 20MB", status_code=400, code="file_too_large")
        rel = self._safe_rel(rel_path)
        self.store._baseline_if_needed(project_id)
        cs_id, _created = self._get_or_create_change_set(project_id, ctx)
        # 配额校验（正式配额按变更后预估；历史配额独立统计）
        live = self._project_file_by_path(project_id, rel)
        old_size = int(live["size"]) if live else 0
        total = int(
            self.db.query(
                "SELECT COALESCE(SUM(size), 0) FROM project_file "
                "WHERE tenant_id = ? AND project_id = ?",
                (self.tenant_id, project_id),
            )[0][0]
        )
        if total - old_size + len(content) > config.project_quota_bytes():
            raise ChangeError(
                f"项目工作区已超过 {config.project_quota_bytes() // (1024 * 1024)}MB 配额",
                status_code=400, code="quota_exceeded",
            )
        if not live:
            count = int(self.db.query(
                "SELECT COUNT(*) FROM project_file WHERE tenant_id = ? AND project_id = ?",
                (self.tenant_id, project_id),
            )[0][0])
            if count >= config.max_files():
                raise ChangeError(
                    f"项目文件数超过上限 {config.max_files()}",
                    status_code=400, code="max_files_exceeded",
                )
        self.blobs.ensure_history_quota(project_id, self.db, self.tenant_id, len(content))
        candidate = self.blobs.write_candidate(cs_id, content)
        try:
            digest, storage_rel = self.blobs.put(content)
            if not self.blobs.exists(storage_rel):
                raise ChangeError("Blob 写入校验失败", status_code=500, code="blob_write_failed")
            result = self._stage_cas_content(
                project_id=project_id, change_set_id=cs_id, ctx=ctx, rel=rel,
                content=content, content_type=content_type,
                sha=digest, storage_rel=storage_rel,
            )
        finally:
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                pass
        return result

    def stage_delete(
        self, project_id: str, rel_path: str | None = None, *,
        file_id: str | None = None, ctx: ChangeContext | None = None,
    ) -> dict[str, Any]:
        ctx = ctx or ChangeContext()
        if not config.review_enabled():
            self._audit_denied(project_id, ctx, "file_review_disabled")
            raise ChangeError(
                "文件变更审查已关闭，禁止 Agent 修改正式文件",
                status_code=403, code="file_review_disabled",
            )
        self._require_project(project_id)
        self.store._baseline_if_needed(project_id)
        live = None
        rel = None
        if file_id:
            live = self._project_file_by_id(project_id, file_id)
            if live:
                rel = live["path"]
        if rel_path is not None and rel is None:
            rel = self._safe_rel(rel_path)
            live = self._project_file_by_path(project_id, rel)
        if not rel:
            raise ChangeError("必须提供 path 或 file_id", status_code=400, code="invalid_args")
        cs_id, _ = self._get_or_create_change_set(project_id, ctx)
        existing = (
            self._find_pending_item(cs_id, file_id=live["file_id"])
            if live else self._find_pending_item(cs_id, new_path=rel)
        )
        if not live:
            if existing and existing["change_type"] == "added":
                # 同一轮新增后又删除：净变更为无，移除该项
                ldb = self._new_db()
                try:
                    with ldb.transaction():
                        ldb.execute(
                            "DELETE FROM artifact_file_change WHERE tenant_id = ? AND id = ?",
                            (self.tenant_id, existing["id"]),
                        )
                finally:
                    ldb.close()
                self.blobs.remove_staged_path(cs_id, rel)
                recompute_change_set_status(
                    self.db, tenant_id=self.tenant_id, change_set_id=cs_id,
                )
                self._update_cs_summary(cs_id)
                return {
                    "ok": True, "pending_review": True, "change_set_id": cs_id,
                    "file_id": existing["file_id"], "path": rel, "new_path": None,
                    "change_type": "cancelled", "status": "pending",
                }
            raise ChangeError(f"文件不存在: {rel}", status_code=404, code="file_not_found")
        file_id_value = live["file_id"]
        if existing:
            item_id = existing["id"]
            ldb = self._new_db()
            try:
                with ldb.transaction():
                    ldb.execute(
                        "UPDATE artifact_file_change SET change_type = 'deleted', "
                        "old_path = COALESCE(old_path, ?), new_path = NULL, new_sha = NULL, "
                        "new_size = NULL, new_content_type = NULL, storage_rel = NULL, "
                        "base_sha = COALESCE(base_sha, ?), base_revision_no = CASE "
                        "WHEN base_revision_no IS NULL OR base_revision_no = 0 THEN ? "
                        "ELSE base_revision_no END, lock_version = lock_version + 1, updated_at = ? "
                        "WHERE tenant_id = ? AND id = ? AND status = 'pending'",
                        (rel, live["sha256"], live["revision_no"], now_iso(),
                         self.tenant_id, item_id),
                    )
            finally:
                ldb.close()
        else:
            item_id = uuid.uuid4().hex
            now = now_iso()
            ldb = self._new_db()
            try:
                with ldb.transaction():
                    ldb.execute(
                        "INSERT INTO artifact_file_change "
                        "(id, tenant_id, project_id, change_set_id, file_id, change_type, "
                        "old_path, new_path, base_sha, base_revision_no, new_sha, new_size, "
                        "new_content_type, storage_rel, status, conflict_reason, lock_version, "
                        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            item_id, self.tenant_id, project_id, cs_id, file_id_value,
                            "deleted", rel, None, live["sha256"], live["revision_no"],
                            None, None, None, None, "pending", None, 1, now, now,
                        ),
                    )
            except sqlite3.IntegrityError:
                existing = self._find_pending_item(cs_id, file_id=file_id_value)
                if existing:
                    item_id = existing["id"]
                    self.db.execute(
                        "UPDATE artifact_file_change SET change_type = 'deleted', "
                        "old_path = ?, new_path = NULL, new_sha = NULL, storage_rel = NULL, "
                        "new_size = NULL, new_content_type = NULL, updated_at = ? "
                        "WHERE tenant_id = ? AND id = ?",
                        (rel, now_iso(), self.tenant_id, item_id),
                    )
                else:
                    raise
            finally:
                ldb.close()
        self.blobs.remove_staged_path(cs_id, rel)
        self._update_cs_summary(cs_id)
        return {
            "ok": True, "pending_review": True, "change_set_id": cs_id,
            "item_id": item_id, "file_id": file_id_value, "path": rel,
            "old_path": rel, "new_path": None, "change_type": "deleted",
            "status": "pending",
        }

    def stage_rename(
        self, project_id: str, old_path: str | None, new_path: str, *,
        file_id: str | None = None, ctx: ChangeContext | None = None,
    ) -> dict[str, Any]:
        ctx = ctx or ChangeContext()
        if not config.review_enabled():
            self._audit_denied(project_id, ctx, "file_review_disabled")
            raise ChangeError(
                "文件变更审查已关闭，禁止 Agent 修改正式文件",
                status_code=403, code="file_review_disabled",
            )
        self._require_project(project_id)
        self.store._baseline_if_needed(project_id)
        new_rel = self._safe_rel(new_path)
        live = None
        old_rel = None
        if file_id:
            live = self._project_file_by_id(project_id, file_id)
            if live:
                old_rel = live["path"]
        if old_path and old_rel is None:
            old_rel = self._safe_rel(old_path)
            live = self._project_file_by_path(project_id, old_rel)
        if not old_rel:
            raise ChangeError("必须提供旧路径或 file_id", status_code=400, code="invalid_args")
        if old_rel == new_rel:
            raise ChangeError("新旧路径相同，无需重命名", status_code=400, code="noop_rename")
        cs_id, _ = self._get_or_create_change_set(project_id, ctx)
        existing = (
            self._find_pending_item(cs_id, file_id=live["file_id"])
            if live else self._find_pending_item(cs_id, new_path=old_rel)
        )
        old_staged = old_rel
        if not live:
            # 同一轮新增后又重命名：仅改目标路径
            if existing and existing["change_type"] == "added":
                self.db.execute(
                    "UPDATE artifact_file_change SET new_path = ?, lock_version = lock_version + 1, "
                    "updated_at = ? WHERE tenant_id = ? AND id = ? AND status = 'pending'",
                    (new_rel, now_iso(), self.tenant_id, existing["id"]),
                )
                if existing.get("storage_rel"):
                    try:
                        self.blobs.materialize(
                            cs_id, new_rel, self.blobs.read(existing["storage_rel"])
                        )
                    except (OSError, ChangeError):
                        pass
                self.blobs.remove_staged_path(cs_id, old_rel)
                self._update_cs_summary(cs_id)
                return {
                    "ok": True, "pending_review": True, "change_set_id": cs_id,
                    "item_id": existing["id"], "file_id": existing["file_id"],
                    "path": new_rel, "old_path": None, "new_path": new_rel,
                    "change_type": "added", "status": "pending",
                }
            raise ChangeError(f"文件不存在: {old_rel}", status_code=404, code="file_not_found")
        file_id_value = live["file_id"]
        content = None
        storage_rel = blob_rel(live["sha256"])
        if not self.blobs.exists(storage_rel):
            formal = self._formal_path_safe(project_id, old_rel)
            if formal and formal.is_file():
                try:
                    payload = formal.read_bytes()
                    _, storage_rel = self.blobs.put(payload)
                    content = payload
                except OSError:
                    content = None
        if content is None and self.blobs.exists(storage_rel):
            try:
                content = self.blobs.read(storage_rel)
            except (OSError, ChangeError):
                content = None
        if existing:
            item_id = existing["id"]
            new_type = existing["change_type"]
            if new_type == "added":
                old_path_value = None
            else:
                new_type = "renamed"
                old_path_value = existing.get("old_path") or old_rel
            # 同一轮已修改过内容时保留候选内容（不被正式版本覆盖）
            keep_content = bool(existing.get("storage_rel")) and existing.get("new_sha")
            if keep_content:
                existing_storage = str(existing["storage_rel"])
                if content is None and self.blobs.exists(existing_storage):
                    try:
                        content = self.blobs.read(existing_storage)
                    except (OSError, ChangeError):
                        content = None
                self.db.execute(
                    "UPDATE artifact_file_change SET change_type = ?, old_path = ?, new_path = ?, "
                    "base_sha = COALESCE(base_sha, ?), "
                    "base_revision_no = CASE WHEN base_revision_no IS NULL OR base_revision_no = 0 "
                    "THEN ? ELSE base_revision_no END, lock_version = lock_version + 1, "
                    "updated_at = ? WHERE tenant_id = ? AND id = ? AND status = 'pending'",
                    (
                        new_type, old_path_value, new_rel, live["sha256"],
                        live["revision_no"], now_iso(), self.tenant_id, item_id,
                    ),
                )
            else:
                self.db.execute(
                    "UPDATE artifact_file_change SET change_type = ?, old_path = ?, new_path = ?, "
                    "base_sha = COALESCE(base_sha, ?), "
                    "base_revision_no = CASE WHEN base_revision_no IS NULL OR base_revision_no = 0 "
                    "THEN ? ELSE base_revision_no END, new_sha = ?, new_size = ?, "
                    "new_content_type = ?, storage_rel = ?, lock_version = lock_version + 1, "
                    "updated_at = ? WHERE tenant_id = ? AND id = ? AND status = 'pending'",
                    (
                        new_type, old_path_value, new_rel, live["sha256"],
                        live["revision_no"], live["sha256"], live["size"],
                        live["content_type"], storage_rel, now_iso(), self.tenant_id, item_id,
                    ),
                )
        else:
            item_id = uuid.uuid4().hex
            now = now_iso()
            ldb = self._new_db()
            try:
                with ldb.transaction():
                    ldb.execute(
                        "INSERT INTO artifact_file_change "
                        "(id, tenant_id, project_id, change_set_id, file_id, change_type, "
                        "old_path, new_path, base_sha, base_revision_no, new_sha, new_size, "
                        "new_content_type, storage_rel, status, conflict_reason, lock_version, "
                        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            item_id, self.tenant_id, project_id, cs_id, file_id_value,
                            "renamed", old_rel, new_rel, live["sha256"],
                            live["revision_no"], live["sha256"], live["size"],
                            live["content_type"], storage_rel, "pending", None, 1, now, now,
                        ),
                    )
            finally:
                ldb.close()
        self.blobs.remove_staged_path(cs_id, old_staged)
        if content is not None:
            self.blobs.materialize(cs_id, new_rel, content)
        self._update_cs_summary(cs_id)
        return {
            "ok": True, "pending_review": True, "change_set_id": cs_id,
            "item_id": item_id, "file_id": file_id_value, "path": new_rel,
            "old_path": old_rel, "new_path": new_rel, "change_type": "renamed",
            "status": "pending",
        }

    def _formal_path_safe(self, project_id: str, rel: str) -> Path | None:
        try:
            return self.store._formal_path(project_id, rel)
        except ProjectError:
            return None

    # --------------------------------------------------------- 读己写视图
    def open_change_sets_for_session(self, project_id: str, session_id: str | None) -> list[dict[str, Any]]:
        if not session_id:
            return []
        rows = self.db.query(
            f"SELECT {CHANGE_SET_COLUMNS} FROM artifact_change_set "
            "WHERE tenant_id = ? AND project_id = ? AND session_id = ? "
            "AND status IN ('pending', 'partial') ORDER BY created_at ASC, id ASC",
            (self.tenant_id, project_id, session_id),
        )
        result = []
        for r in rows:
            payload = change_set_payload(r)
            items = self._get_items(payload["id"])
            if any(item["status"] in OPEN_ITEM_STATUSES for item in items):
                result.append(payload)
        return result

    def pending_overlay(self, project_id: str, session_id: str | None) -> dict[str, dict[str, Any] | None]:
        """当前会话 open 提案的路径覆盖：None 表示该路径在待审查视图中不存在。"""
        overlay: dict[str, dict[str, Any] | None] = {}
        for cs in self.open_change_sets_for_session(project_id, session_id):
            items = sorted(self._get_items(cs["id"]), key=lambda x: (x["updated_at"], x["id"]))
            for item in items:
                if item["status"] not in OPEN_ITEM_STATUSES:
                    continue
                ct = item["change_type"]
                if ct == "deleted":
                    if item.get("old_path"):
                        overlay[item["old_path"]] = None
                elif ct == "renamed":
                    if item.get("old_path"):
                        overlay[item["old_path"]] = None
                    if item.get("new_path"):
                        overlay[item["new_path"]] = {
                            "path": item["new_path"], "old_path": item["old_path"],
                            "file_id": item["file_id"], "size": int(item.get("new_size") or 0),
                            "sha256": item.get("new_sha"),
                            "content_type": item.get("new_content_type"),
                            "storage_rel": item.get("storage_rel"),
                            "change_type": "renamed", "pending": True,
                            "change_set_id": cs["id"], "status": item["status"],
                            "revision_no": None,
                        }
                elif ct in ("added", "modified"):
                    if item.get("new_path"):
                        overlay[item["new_path"]] = {
                            "path": item["new_path"], "old_path": item.get("old_path"),
                            "file_id": item["file_id"], "size": int(item.get("new_size") or 0),
                            "sha256": item.get("new_sha"),
                            "content_type": item.get("new_content_type"),
                            "storage_rel": item.get("storage_rel"),
                            "change_type": ct, "pending": True,
                            "change_set_id": cs["id"], "status": item["status"],
                            "revision_no": None,
                        }
        return overlay

    def list_files_effective(self, project_id: str, session_id: str | None) -> list[dict[str, Any]]:
        base = {item["path"]: item for item in self.store.list_files(project_id)}
        overlay = self.pending_overlay(project_id, session_id)
        for path, value in overlay.items():
            if value is None:
                base.pop(path, None)
            else:
                base[path] = {
                    "path": path,
                    "size": int(value.get("size") or 0),
                    "sha256": value.get("sha256"),
                    "content_type": value.get("content_type") or "text/plain",
                    "created_at": now_iso(),
                    "file_id": value.get("file_id"),
                    "revision_no": None,
                    "pending": True,
                    "pending_change_set_id": value.get("change_set_id"),
                    "pending_change_type": value.get("change_type"),
                    "pending_status": value.get("status"),
                }
        return [base[path] for path in sorted(base)]

    def effective_bytes(
        self, project_id: str, rel_path: str, session_id: str | None,
    ) -> tuple[bytes | None, dict[str, Any]]:
        """返回 (有效内容字节, 来源信息)；pending 已删除返回 (None, ...)."""
        rel = self._safe_rel(rel_path)
        overlay = self.pending_overlay(project_id, session_id)
        if rel in overlay:
            value = overlay[rel]
            if value is None:
                return None, {"pending_deleted": True, "path": rel}
            storage_rel = value.get("storage_rel")
            if not storage_rel and value.get("sha256"):
                storage_rel = blob_rel(str(value["sha256"]))
            if not storage_rel or not self.blobs.exists(str(storage_rel)):
                raise ProjectError(f"待审查版本内容不可用: {rel}")
            return self.blobs.read(str(storage_rel)), {
                "pending": True, "change_set_id": value.get("change_set_id"),
                "file_id": value.get("file_id"), "path": rel,
                "change_type": value.get("change_type"),
            }
        target = self.store.file_path(project_id, rel)
        return target.read_bytes(), {"pending": False, "path": rel}

    def extract_text_effective(
        self, project_id: str, rel_path: str, session_id: str | None,
        *, max_chars: int = 200_000, offset: int = 0,
    ) -> dict[str, Any]:
        rel = self._safe_rel(rel_path)
        raw, meta = self.effective_bytes(project_id, rel, session_id)
        if raw is None:
            raise ProjectError(f"文件已在待审查变更中删除: {rel}")
        result = self.store.extract_text_bytes(raw, rel, max_chars=max_chars, offset=offset)
        if meta.get("pending"):
            result["pending"] = True
            result["pending_change_set_id"] = meta.get("change_set_id")
            result["file_id"] = meta.get("file_id")
        return result

    def pending_changes_summary(self, project_id: str) -> dict[str, list[dict[str, Any]]]:
        """按路径汇总 open 提案中的待审查变更（文件列表 pending_changes 展示）。"""
        rows = self.db.query(
            "SELECT i.change_set_id, i.file_id, i.change_type, i.old_path, i.new_path, "
            "i.status, cs.origin_type, cs.origin_id, cs.title, cs.summary, cs.origin_meta "
            "FROM artifact_file_change i JOIN artifact_change_set cs "
            "ON cs.id = i.change_set_id AND cs.tenant_id = i.tenant_id "
            "WHERE i.tenant_id = ? AND i.project_id = ? "
            "AND i.status IN ('pending', 'conflict') "
            "AND cs.status IN ('pending', 'partial') "
            "ORDER BY cs.created_at DESC",
            (self.tenant_id, project_id),
        )
        result: dict[str, list[dict[str, Any]]] = {}
        intermediate_cache: dict[str, set[str]] = {}
        for r in rows:
            cs_id = str(r[0])
            if cs_id not in intermediate_cache:
                intermediate_cache[cs_id] = intermediate_paths_from_meta(r[10])
            intermediate = intermediate_cache[cs_id]
            if str(r[3] or "") in intermediate or str(r[4] or "") in intermediate:
                continue
            info = {
                "change_set_id": str(r[0]), "file_id": str(r[1]),
                "change_type": r[2], "status": r[5],
                "origin_type": r[6], "origin_id": r[7] or "",
                "title": r[8] or "", "summary": r[9] or "",
                "old_path": r[3], "new_path": r[4],
            }
            for path in {str(x) for x in (r[3], r[4]) if x}:
                result.setdefault(path, []).append(info)
        return result

    # ------------------------------------------------------ 提案查询/Diff
    def list_change_sets(
        self, project_id: str, *, status: str | None = None,
        origin_type: str | None = None, open: bool | None = None,
        limit: int = 20, cursor: str | None = None,
    ) -> dict[str, Any]:
        self._require_project(project_id, active=False)
        self.store._baseline_if_needed(project_id)
        limit = max(1, min(int(limit), 100))
        where = ["tenant_id = ?", "project_id = ?"]
        params: list[Any] = [self.tenant_id, project_id]
        if status:
            statuses = [s.strip() for s in status.split(",") if s.strip()]
            if statuses:
                where.append(f"status IN ({','.join('?' for _ in statuses)})")
                params.extend(statuses)
        if origin_type:
            where.append("origin_type = ?")
            params.append(origin_type)
        if cursor:
            where.append("created_at < ?")
            params.append(cursor)
        rows = self.db.query(
            f"SELECT {CHANGE_SET_COLUMNS} FROM artifact_change_set "
            f"WHERE {' AND '.join(where)} ORDER BY created_at DESC, id DESC LIMIT ?",
            (*params, limit + 1 if open is None else limit + 10),
        )
        items: list[dict[str, Any]] = []
        for r in rows:
            payload = change_set_payload(r)
            cs_items = self._get_items(payload["id"])
            intermediate = intermediate_paths_from_meta(payload.get("origin_meta"))
            visible_items = [i for i in cs_items if not _is_intermediate_item(i, intermediate)]
            is_open = any(i["status"] in OPEN_ITEM_STATUSES for i in visible_items)
            if open is not None and bool(open) != is_open:
                continue
            payload["open"] = is_open
            payload["file_count"] = len(visible_items)
            payload["stats"] = {
                "added": sum(1 for i in visible_items if i["change_type"] == "added"),
                "modified": sum(1 for i in visible_items if i["change_type"] == "modified"),
                "deleted": sum(1 for i in visible_items if i["change_type"] == "deleted"),
                "renamed": sum(1 for i in visible_items if i["change_type"] == "renamed"),
            }
            items.append(payload)
            if len(items) >= limit:
                break
        has_more = len(items) >= limit and len(rows) > limit
        next_cursor = items[-1]["created_at"] if has_more and items else None
        return {"items": items, "next_cursor": next_cursor, "has_more": has_more}

    def get_change_set_detail(self, project_id: str, change_set_id: str) -> dict[str, Any]:
        self._require_project(project_id, active=False)
        self.store._baseline_if_needed(project_id)
        row = self._get_cs_row(project_id, change_set_id)
        if not row:
            raise ChangeNotFound("变更提案不存在", code="change_set_not_found")
        payload = change_set_payload(row)
        items = self._get_items(change_set_id)
        intermediate = intermediate_paths_from_meta(payload.get("origin_meta"))
        visible_items = [i for i in items if not _is_intermediate_item(i, intermediate)]
        payload["items"] = visible_items
        payload["file_count"] = len(visible_items)
        payload["open"] = any(i["status"] in OPEN_ITEM_STATUSES for i in visible_items)
        payload["stats"] = {
            "added": sum(1 for i in visible_items if i["change_type"] == "added"),
            "modified": sum(1 for i in visible_items if i["change_type"] == "modified"),
            "deleted": sum(1 for i in visible_items if i["change_type"] == "deleted"),
            "renamed": sum(1 for i in visible_items if i["change_type"] == "renamed"),
        }
        children = self.db.query(
            "SELECT id FROM artifact_change_set WHERE tenant_id = ? AND project_id = ? "
            "AND parent_change_set_id = ? ORDER BY created_at ASC",
            (self.tenant_id, project_id, change_set_id),
        )
        payload["children_change_set_ids"] = [str(r[0]) for r in children]
        reviews = self.db.query(
            "SELECT id, file_change_id, scope, actor_type, actor, action, reason_code, "
            "comment, created_at FROM artifact_review "
            "WHERE tenant_id = ? AND change_set_id = ? ORDER BY created_at ASC",
            (self.tenant_id, change_set_id),
        )
        payload["reviews"] = [
            {
                "id": str(r[0]), "file_change_id": r[1], "scope": r[2],
                "actor_type": r[3], "actor": r[4], "action": r[5],
                "reason_code": r[6], "comment": r[7] or "",
                "created_at": str(r[8]),
            }
            for r in reviews
        ]
        return payload

    def diff_change(
        self, project_id: str, change_set_id: str, *,
        file_id: str | None = None, path: str | None = None,
    ) -> dict[str, Any]:
        self._require_project(project_id, active=False)
        row = self._get_cs_row(project_id, change_set_id)
        if not row:
            raise ChangeNotFound("变更提案不存在", code="change_set_not_found")
        items = self._get_items(change_set_id)
        item = None
        if file_id:
            item = next((i for i in items if i["file_id"] == file_id), None)
        elif path:
            item = next(
                (i for i in items if i.get("new_path") == path or i.get("old_path") == path),
                None,
            )
        if item is None:
            raise ChangeNotFound("变更项不存在", code="change_item_not_found")
        old_bytes = None
        new_bytes = None
        if item.get("base_sha"):
            # 优先取 base 版本 Blob；缺失时取当前正式文件
            base_rel = blob_rel(str(item["base_sha"]))
            if self.blobs.exists(base_rel):
                old_bytes = self.blobs.read(base_rel)
            else:
                old_path = item.get("old_path")
                if old_path:
                    formal = self._formal_path_safe(project_id, old_path)
                    if formal and formal.is_file():
                        old_bytes = formal.read_bytes()
        if item.get("change_type") == "added" and not item.get("base_sha"):
            old_bytes = None
        if item.get("change_type") == "deleted":
            new_bytes = None
        elif item.get("storage_rel") and self.blobs.exists(str(item["storage_rel"])):
            new_bytes = self.blobs.read(str(item["storage_rel"]))
        elif item.get("new_sha"):
            rel = blob_rel(str(item["new_sha"]))
            if self.blobs.exists(rel):
                new_bytes = self.blobs.read(rel)
        if item.get("change_type") == "renamed" and old_bytes is None and new_bytes is not None:
            old_bytes = new_bytes
        diff = compute_diff(
            old_bytes, new_bytes, change_type=item["change_type"],
            old_path=item.get("old_path"), new_path=item.get("new_path"),
            file_id=item["file_id"],
        )
        if item["change_type"] != "deleted":
            from cangqing_product.runtime.kernel.projects.structured_diff import structured_diff

            structured = structured_diff(
                old_bytes, new_bytes, path=item.get("new_path") or item.get("old_path"),
            )
            if structured is not None:
                diff["structured"] = structured
        diff["status"] = item["status"]
        diff["conflict_reason"] = item.get("conflict_reason")
        return diff

    # ------------------------------------------------------ 审查动作入口（P0-B/C）
    def accept_change_set(
        self, project_id: str, change_set_id: str, *, file_ids: list[str] | None = None,
        actor: str, actor_type: str = "user", comment: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.projects.apply import ApplyEngine

        return ApplyEngine(self.db, tenant_id=self.tenant_id, store=self.store).accept(
            project_id, change_set_id, file_ids=file_ids, actor=actor,
            actor_type=actor_type, comment=comment, idempotency_key=idempotency_key,
        )

    def reject_change_set(
        self, project_id: str, change_set_id: str, *, file_ids: list[str] | None = None,
        actor: str, actor_type: str = "user", comment: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.projects.apply import ApplyEngine

        return ApplyEngine(self.db, tenant_id=self.tenant_id, store=self.store).reject(
            project_id, change_set_id, file_ids=file_ids, actor=actor,
            actor_type=actor_type, comment=comment, idempotency_key=idempotency_key,
        )

    def hold_change_set(
        self, project_id: str, change_set_id: str, *, actor: str,
        actor_type: str = "user", comment: str = "", file_change_id: str | None = None,
    ) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.projects.apply import ApplyEngine

        return ApplyEngine(self.db, tenant_id=self.tenant_id, store=self.store).hold(
            project_id, change_set_id, actor=actor, actor_type=actor_type,
            comment=comment, file_change_id=file_change_id,
        )

    def supersede_change_set(
        self, project_id: str, change_set_id: str, *, actor: str,
        actor_type: str = "user", comment: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.projects.apply import ApplyEngine

        return ApplyEngine(self.db, tenant_id=self.tenant_id, store=self.store).supersede(
            project_id, change_set_id, actor=actor, actor_type=actor_type,
            comment=comment, idempotency_key=idempotency_key,
        )

    # ------------------------------------------------- 用户文件/回退/恢复入口
    def user_upload(
        self, project_id: str, rel_path: str, content: bytes, content_type: str,
        *, actor: str, actor_type: str = "user", comment: str = "",
    ) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.projects.apply import ApplyEngine

        return ApplyEngine(self.db, tenant_id=self.tenant_id, store=self.store).user_upload(
            project_id, rel_path, content, content_type, actor=actor,
            actor_type=actor_type, comment=comment,
        )

    def user_delete(
        self, project_id: str, *, path: str | None = None, file_id: str | None = None,
        actor: str, actor_type: str = "user", comment: str = "",
    ) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.projects.apply import ApplyEngine

        return ApplyEngine(self.db, tenant_id=self.tenant_id, store=self.store).user_delete(
            project_id, path=path, file_id=file_id, actor=actor,
            actor_type=actor_type, comment=comment,
        )

    def rollback_preview(
        self, project_id: str, *, file_id: str | None = None, version_id: str | None = None,
    ) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.projects.apply import ApplyEngine

        return ApplyEngine(self.db, tenant_id=self.tenant_id, store=self.store).rollback_preview(
            project_id, file_id=file_id, version_id=version_id,
        )

    def rollback_file(self, project_id: str, **kwargs: Any) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.projects.apply import ApplyEngine

        return ApplyEngine(self.db, tenant_id=self.tenant_id, store=self.store).rollback_file(
            project_id, **kwargs,
        )

    def restore_preview(self, project_id: str, revision_id: str, **kwargs: Any) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.projects.apply import ApplyEngine

        return ApplyEngine(self.db, tenant_id=self.tenant_id, store=self.store).restore_preview(
            project_id, revision_id, **kwargs,
        )

    def restore_preview_items(self, project_id: str, revision_id: str, **kwargs: Any) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.projects.apply import ApplyEngine

        return ApplyEngine(self.db, tenant_id=self.tenant_id, store=self.store).restore_preview_items(
            project_id, revision_id, **kwargs,
        )

    def restore_revision(self, project_id: str, revision_id: str, **kwargs: Any) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.projects.apply import ApplyEngine

        return ApplyEngine(self.db, tenant_id=self.tenant_id, store=self.store).restore_revision(
            project_id, revision_id, **kwargs,
        )
