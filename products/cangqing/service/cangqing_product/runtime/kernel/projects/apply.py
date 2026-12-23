"""ApplyEngine：审查动作、用户文件写删、回退/恢复、Apply Journal 与启动恢复。"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from cangqing_product.runtime.kernel.projects import config, idempotency
from cangqing_product.runtime.kernel.projects.blobs import BlobStore, blob_rel, now_iso
from cangqing_product.runtime.kernel.projects.diff import (
    all_changed_line_ids,
    apply_rejection,
    apply_selection,
    compute_diff,
    decode_text,
    list_hunks,
    selection_covers_all,
)
from cangqing_product.runtime.kernel.projects.changes import (
    CHANGE_ITEM_COLUMNS,
    CHANGE_SET_COLUMNS,
    ChangeContext,
    change_item_payload,
    change_set_payload,
    change_service_for,
    insert_review,
    recompute_change_set_status,
    record_audit,
)
from cangqing_product.runtime.kernel.projects.errors import (
    ApplyError,
    ChangeConflict,
    ChangeError,
    ChangeNotFound,
    FenceMismatch,
    IdempotentReplay,
    LockLost,
    ManualRecoveryRequired,
    ProjectLockBusy,
)
from cangqing_product.runtime.kernel.projects.locks import ProjectLock
from cangqing_product.runtime.kernel.projects.revisions import (
    create_project_revision,
    get_revision,
    latest_revision,
    list_revision_items,
    live_file_rows,
    revision_items_all,
)
from cangqing_product.runtime.kernel.projects.store import ProjectError, ProjectStore
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.tenant import resolve_tenant_id

logger = logging.getLogger("cangqing_product.runtime.kernel.projects.apply")

OPEN_STATUSES = ("pending", "conflict")


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _new_id() -> str:
    return uuid.uuid4().hex


class ApplyEngine:
    """统一正式文件应用引擎：写锁 + fencing + Apply Journal + 备份恢复。"""

    def __init__(
        self, db: Database, *, tenant_id: str | None = None,
        store: ProjectStore | None = None,
    ) -> None:
        self.db = db
        self.tenant_id = resolve_tenant_id(tenant_id, db)
        self.store = store or ProjectStore(db, tenant_id=self.tenant_id)
        self.root = self.store.root
        self.blobs = BlobStore(self.root)

    # --------------------------------------------------------------- utils
    def _new_db(self, busy_timeout_ms: int = 5000) -> Database:
        return Database(self.db.url, tenant_id=self.tenant_id, busy_timeout_ms=busy_timeout_ms)

    def _lock(self) -> ProjectLock:
        return ProjectLock(self.db, tenant_id=self.tenant_id)

    def _formal(self, project_id: str, rel: str) -> Path:
        return self.store._formal_path(project_id, rel)

    def _audit(self, action: str, project_id: str, actor: str, detail: dict[str, Any],
               employee_id: str | None = None, session_id: str | None = None) -> None:
        record_audit(
            self.db, action=action, target=project_id, actor=actor,
            detail=detail, employee_id=employee_id, session_id=session_id,
        )

    # ------------------------------------------------------- manual blocking
    def is_manual_blocked(self, project_id: str) -> bool:
        rows = self.db.query(
            "SELECT 1 FROM artifact_apply_log WHERE tenant_id = ? AND project_id = ? "
            "AND recovery_state = 'manual_required' LIMIT 1",
            (self.tenant_id, project_id),
        )
        return bool(rows)

    def ensure_writable(self, project_id: str) -> None:
        if self.is_manual_blocked(project_id):
            raise ManualRecoveryRequired(
                "项目存在需人工处理的文件恢复异常，已阻断写操作，请联系管理员处理",
                details={"project_id": project_id},
            )

    def _acquire_write(self, project_id: str) -> Any:
        lease = self._lock().acquire_write(project_id)
        try:
            self.recover_project(project_id, lease=lease)
            self.ensure_writable(project_id)
            return lease
        except Exception:
            lease.release()
            raise

    # --------------------------------------------------------------- journal
    def _update_apply(self, apply_id: str, **fields: Any) -> None:
        allowed = {
            "apply_status", "cleanup_status", "recovery_state", "plan", "progress",
            "result", "error", "cleanup_error", "cleanup_attempts",
            "finished_at", "cleaned_at",
        }
        parts = []
        params: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key in ("plan", "progress", "result") and not isinstance(value, str):
                value = _dumps(value)
            parts.append(f"{key} = ?")
            params.append(value)
        parts.append("updated_at = ?")
        params.append(now_iso())
        params.extend([self.tenant_id, apply_id])
        db = self._new_db()
        try:
            db.execute(
                f"UPDATE artifact_apply_log SET {', '.join(parts)} "
                "WHERE tenant_id = ? AND id = ?",
                tuple(params),
            )
        finally:
            db.close()

    def _guard_lease(self, lease: Any) -> None:
        if getattr(lease, "lost", False):
            raise LockLost("项目写租约已失效，停止后续文件操作")
        if not lease.renew():
            raise FenceMismatch("项目写租约续期/fence 校验失败，停止后续文件操作")

    def _write_temp(self, apply_id: str, index: int, data: bytes) -> str:
        temp_dir = self.root / ".backups" / "apply" / apply_id / "temps"
        temp_dir.mkdir(parents=True, exist_ok=True)
        target = temp_dir / f"{index:04d}.tmp"
        tmp2 = temp_dir / f".{index:04d}.{uuid.uuid4().hex}"
        with open(tmp2, "wb") as handle:
            handle.write(data)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp2, target)
        try:
            return target.relative_to(self.root).as_posix()
        except ValueError:
            return str(target)

    def _rollback_files(self, project_id: str, plan: dict[str, Any]) -> None:
        entries = plan.get("files") or []
        backup_paths = {
            str(e["old_path"]) for e in entries if e.get("backup_rel") and e.get("old_path")
        }
        # 1) 移除不在旧路径集合中的新目标（新增/重命名目标）
        for entry in entries:
            new_path = entry.get("new_path")
            if not new_path or new_path in backup_paths:
                continue
            target = self._formal(project_id, new_path)
            if not target.is_file():
                continue
            expected = entry.get("new_sha")
            actual = _sha_bytes(target.read_bytes())
            if expected and actual == expected:
                try:
                    target.unlink()
                except OSError as exc:
                    raise ManualRecoveryRequired(f"回滚删除新文件失败: {new_path}: {exc}") from exc
            else:
                raise ManualRecoveryRequired(
                    f"回滚发现目标路径被其他内容占用: {new_path}"
                )
        # 2) 用备份恢复旧路径
        for entry in entries:
            backup_rel = entry.get("backup_rel")
            old_path = entry.get("old_path")
            if not backup_rel or not old_path:
                continue
            backup = self.root / str(backup_rel)
            if not backup.is_file():
                raise ManualRecoveryRequired(f"回滚备份缺失: {backup_rel}")
            payload = backup.read_bytes()
            expected = entry.get("old_sha")
            if expected and _sha_bytes(payload) != expected:
                raise ManualRecoveryRequired(f"回滚备份哈希不符: {backup_rel}")
            target = self._formal(project_id, old_path)
            self.store._atomic_write(target, payload)
            if expected and _sha_bytes(target.read_bytes()) != expected:
                raise ManualRecoveryRequired(f"回滚恢复旧文件校验失败: {old_path}")

    def _correct_committed_files(self, project_id: str, plan: dict[str, Any]) -> None:
        entries = plan.get("files") or []
        final_targets = {
            str(e["new_path"]) for e in entries
            if e.get("new_path") and e.get("op") != "delete" and e.get("new_sha")
        }
        for entry in entries:
            new_path = entry.get("new_path")
            new_sha = entry.get("new_sha")
            if not new_path or not new_sha or entry.get("op") == "delete":
                continue
            target = self._formal(project_id, str(new_path))
            ok = target.is_file() and _sha_bytes(target.read_bytes()) == str(new_sha)
            if ok:
                continue
            blob_rel_path = entry.get("new_blob_rel") or blob_rel(str(new_sha))
            blob_file = self.root / str(blob_rel_path)
            if not blob_file.is_file():
                raise ManualRecoveryRequired(f"已提交文件缺失且 Blob 不可用: {new_path}")
            payload = blob_file.read_bytes()
            if _sha_bytes(payload) != str(new_sha):
                raise ManualRecoveryRequired(f"已提交文件 Blob 哈希不符: {new_path}")
            try:
                self.store._atomic_write(target, payload)
            except OSError as exc:
                raise ManualRecoveryRequired(f"已提交文件向前校正失败: {new_path}: {exc}") from exc
        for entry in entries:
            old_path = entry.get("old_path")
            if not old_path or old_path in final_targets:
                continue
            if entry.get("op") in ("delete", "rename"):
                target = self._formal(project_id, str(old_path))
                if target.is_file():
                    try:
                        target.unlink()
                    except OSError as exc:
                        raise ManualRecoveryRequired(f"已提交旧路径清理失败: {old_path}: {exc}") from exc

    def _mark_manual(self, apply_id: str, project_id: str, error: str) -> None:
        self._update_apply(apply_id, recovery_state="manual_required", error=error)
        self._audit(
            "file_recovery_manual_required", project_id, "system",
            {
                "apply_id": apply_id, "error": error,
                "reason_code": "recovery_anomaly", "actor_type": "system",
            },
        )

    def _cleanup_apply(self, apply_id: str, project_id: str, change_set_id: str | None) -> None:
        self._update_apply(apply_id, cleanup_status="cleaning", cleanup_error="")
        try:
            self.blobs.cleanup_backup(apply_id)
            if change_set_id:
                open_rows = self.db.query(
                    "SELECT 1 FROM artifact_file_change WHERE tenant_id = ? AND change_set_id = ? "
                    "AND status IN ('pending', 'conflict') LIMIT 1",
                    (self.tenant_id, change_set_id),
                )
                if not open_rows:
                    self.blobs.cleanup_staging(change_set_id)
            self._update_apply(
                apply_id, cleanup_status="completed", cleaned_at=now_iso(), cleanup_error="",
            )
        except Exception as exc:  # noqa: BLE001 - 清理失败不改已提交结果
            attempts = 0
            try:
                rows = self.db.query(
                    "SELECT cleanup_attempts FROM artifact_apply_log "
                    "WHERE tenant_id = ? AND id = ?",
                    (self.tenant_id, apply_id),
                )
                attempts = int(rows[0][0] or 0) if rows else 0
            except Exception:
                attempts = 0
            self._update_apply(
                apply_id, cleanup_status="failed", cleanup_error=str(exc),
                cleanup_attempts=attempts + 1,
            )
            logger.warning("Apply 清理失败 apply=%s error=%s", apply_id, exc)

    def _execute_apply(
        self, project_id: str, plan: dict[str, Any], *,
        scope: str, change_set_id: str | None, lease: Any,
        commit_fn: Callable[[Database, str, dict[str, Any], Any], dict[str, Any]],
    ) -> dict[str, Any]:
        apply_id = _new_id()
        entries: list[dict[str, Any]] = plan.setdefault("files", [])
        # 额外历史配额预估（备份 + 新内容临时文件）
        extra = 0
        for entry in entries:
            extra += int(entry.get("new_size") or 0) + int(entry.get("old_size") or 0)
        self.blobs.ensure_history_quota(project_id, self.db, self.tenant_id, extra)

        # 1) 准备备份与临时文件（正式文件未动）
        try:
            for idx, entry in enumerate(entries):
                self._guard_lease(lease)
                op = str(entry.get("op") or "")
                old_path = entry.get("old_path")
                if op != "add" and old_path:
                    formal = self._formal(project_id, str(old_path))
                    if not formal.is_file():
                        raise ChangeConflict(
                            f"正式文件不存在，无法应用: {old_path}",
                            code="base_version_conflict",
                        )
                    payload = formal.read_bytes()
                    actual_sha = _sha_bytes(payload)
                    expected_old = entry.get("old_sha")
                    if expected_old and actual_sha != expected_old:
                        raise ChangeConflict(
                            f"正式文件内容与基础版本不一致: {old_path}",
                            code="base_version_conflict",
                        )
                    entry["old_sha"] = expected_old or actual_sha
                    entry["old_size"] = int(entry.get("old_size") or len(payload))
                    entry.setdefault("old_content_type", "application/octet-stream")
                    old_blob_sha, old_blob_rel = self.blobs.put(payload)
                    entry["old_blob_rel"] = old_blob_rel
                    backup_rel, backup_sha = self.blobs.backup_file(apply_id, idx, formal)
                    if backup_sha != entry["old_sha"]:
                        raise ChangeError(
                            f"备份校验失败: {old_path}", status_code=500, code="backup_failed",
                        )
                    entry["backup_rel"] = backup_rel
                new_sha = entry.get("new_sha")
                if new_sha and op != "delete":
                    blob_rel_path = entry.get("new_blob_rel") or blob_rel(str(new_sha))
                    blob_file = self.root / str(blob_rel_path)
                    if not blob_file.is_file():
                        raise ChangeError(
                            f"变更内容 Blob 缺失: {entry.get('new_path')}",
                            status_code=400, code="blob_missing",
                        )
                    data = blob_file.read_bytes()
                    if _sha_bytes(data) != str(new_sha):
                        raise ChangeError(
                            f"变更内容 Blob 哈希不符: {entry.get('new_path')}",
                            status_code=500, code="blob_corrupt",
                        )
                    entry["new_blob_rel"] = str(blob_rel_path)
                    if entry.get("new_size") is None:
                        entry["new_size"] = len(data)
                    entry["temp_rel"] = self._write_temp(apply_id, idx, data)
        except Exception:
            self.blobs.cleanup_backup(apply_id)
            raise

        # 2) Journal prepared
        now = now_iso()
        journal_db = self._new_db()
        try:
            journal_db.execute(
                "INSERT INTO artifact_apply_log "
                "(id, tenant_id, project_id, change_set_id, scope, apply_status, "
                "cleanup_status, recovery_state, plan, progress, lock_token, fence_token, "
                "result, error, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    apply_id, self.tenant_id, project_id, change_set_id, scope,
                    "prepared", "pending", "none", _dumps(plan), "{}",
                    lease.token, lease.fence_token, "{}", "", now, now,
                ),
            )
        finally:
            journal_db.close()

        # 3) 应用文件（applying -> applied）
        self._update_apply(apply_id, apply_status="applying")
        try:
            final_targets = {
                str(e["new_path"]) for e in entries
                if e.get("new_path") and e.get("op") != "delete" and e.get("new_sha")
            }
            old_remove: list[str] = []
            for entry in entries:
                if entry.get("op") == "delete" and entry.get("old_path"):
                    old_remove.append(str(entry["old_path"]))
                elif entry.get("op") == "rename" and entry.get("old_path"):
                    if str(entry["old_path"]) not in final_targets:
                        old_remove.append(str(entry["old_path"]))
            seen: set[str] = set()
            for old_path in old_remove:
                if old_path in seen or old_path in final_targets:
                    continue
                seen.add(old_path)
                self._guard_lease(lease)
                target = self._formal(project_id, old_path)
                if target.is_file():
                    target.unlink(missing_ok=True)
            for entry in entries:
                temp_rel = entry.get("temp_rel")
                new_path = entry.get("new_path")
                if not temp_rel or not new_path:
                    continue
                self._guard_lease(lease)
                target = self._formal(project_id, str(new_path))
                if target.is_dir():
                    raise ApplyError(f"目标路径是目录: {new_path}")
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(self.root / str(temp_rel), target)
            self._update_apply(apply_id, apply_status="applied")
        except LockLost:
            # 旧租约失效：不执行旧备份回滚，保留非终态日志等待新持有者/恢复扫描
            raise
        except Exception as exc:  # noqa: BLE001
            try:
                self._guard_lease(lease)
                self._rollback_files(project_id, {"files": entries})
                self._update_apply(
                    apply_id, apply_status="aborted", error=str(exc),
                    cleanup_status="pending", finished_at=now_iso(),
                )
                self._cleanup_apply(apply_id, project_id, change_set_id)
            except LockLost:
                raise
            except Exception as rollback_exc:  # noqa: BLE001
                self._update_apply(
                    apply_id, recovery_state="manual_required",
                    error=f"{exc}; rollback: {rollback_exc}",
                )
            raise ApplyError(f"应用变更失败，已回滚: {exc}", code="apply_failed") from exc

        # 4) 提交事务（同一事务内 fence 校验 + 业务表 + journal committed）
        try:
            self._guard_lease(lease)
        except LockLost:
            raise
        commit_db = self._new_db()
        try:
            try:
                with commit_db.transaction():
                    ProjectLock.assert_fence_in_tx(
                        commit_db, tenant_id=self.tenant_id, project_id=project_id,
                        token=lease.token, fence_token=int(lease.fence_token or 0),
                    )
                    result = commit_fn(commit_db, apply_id, plan, lease) or {}
                    commit_db.execute(
                        "UPDATE artifact_apply_log SET apply_status = 'committed', "
                        "recovery_state = 'none', result = ?, finished_at = ?, updated_at = ? "
                        "WHERE tenant_id = ? AND id = ?",
                        (_dumps(result), now_iso(), now_iso(), self.tenant_id, apply_id),
                    )
            except LockLost:
                # 提交被 fence 拒绝：不回滚文件（避免覆盖新持有者），留给恢复扫描
                raise
            except Exception as exc:  # noqa: BLE001
                # 事务已回滚：回滚文件（若仍持锁）
                try:
                    self._guard_lease(lease)
                    self._rollback_files(project_id, {"files": entries})
                    self._update_apply(
                        apply_id, apply_status="aborted", error=str(exc),
                        cleanup_status="pending", finished_at=now_iso(),
                    )
                    self._cleanup_apply(apply_id, project_id, change_set_id)
                except LockLost:
                    raise
                except Exception as rollback_exc:  # noqa: BLE001
                    self._update_apply(
                        apply_id, apply_status="applied", recovery_state="manual_required",
                        error=f"{exc}; rollback: {rollback_exc}",
                    )
                if isinstance(exc, ChangeError):
                    raise
                raise ApplyError(f"提交变更失败，已回滚: {exc}", code="apply_failed") from exc
        finally:
            commit_db.close()

        # 5) 清理（失败不改已提交结果）
        self._cleanup_apply(apply_id, project_id, change_set_id)
        return {"apply_id": apply_id, "result": result, "plan": plan}

    # ----------------------------------------------------------- recovery
    def recover_project(
        self, project_id: str, *, lease: Any | None = None, wait_seconds: float | None = None,
    ) -> dict[str, Any]:
        own_lease = lease is None
        if own_lease:
            try:
                lease = self._lock().acquire_write(
                    project_id, wait_seconds=(
                        config.lock_wait_seconds() if wait_seconds is None else wait_seconds
                    ),
                )
            except ProjectLockBusy:
                return {"project_id": project_id, "skipped": True}
        try:
            return self._recover_with_lease(project_id, lease)
        finally:
            if own_lease and lease is not None:
                lease.release()

    def _recover_with_lease(self, project_id: str, lease: Any) -> dict[str, Any]:
        rows = self.db.query(
            "SELECT id, change_set_id, apply_status, cleanup_status, recovery_state, plan "
            "FROM artifact_apply_log WHERE tenant_id = ? AND project_id = ? "
            "AND (apply_status IN ('prepared','applying','applied') "
            "OR recovery_state IN ('pending','in_progress') "
            "OR (cleanup_status IN ('pending','cleaning','failed') "
            "AND apply_status IN ('committed','aborted','recovered'))) "
            "ORDER BY created_at ASC, id ASC",
            (self.tenant_id, project_id),
        )
        recovered = 0
        cleaned = 0
        manual = 0
        for row in rows:
            apply_id = str(row[0])
            change_set_id = row[1]
            apply_status = str(row[2])
            cleanup_status = str(row[3])
            recovery_state = str(row[4])
            if recovery_state == "manual_required":
                manual += 1
                continue
            try:
                plan = json.loads(row[5] or "{}")
            except (TypeError, ValueError):
                plan = {}
            if apply_status in ("prepared", "applying", "applied") or recovery_state in ("pending", "in_progress"):
                self._update_apply(apply_id, recovery_state="pending")
                self._update_apply(apply_id, recovery_state="in_progress")
                # DB 提交证据交叉校验
                committed_evidence = self.db.query(
                    "SELECT 1 FROM project_revision WHERE tenant_id = ? AND apply_id = ? LIMIT 1",
                    (self.tenant_id, apply_id),
                )
                if committed_evidence and apply_status != "committed":
                    apply_status = "committed"
                    self._update_apply(apply_id, apply_status="committed")
                if apply_status == "committed":
                    try:
                        self._correct_committed_files(project_id, plan)
                        self._update_apply(apply_id, recovery_state="none")
                    except ManualRecoveryRequired as exc:
                        self._mark_manual(apply_id, project_id, str(exc))
                        manual += 1
                        continue
                else:
                    try:
                        self._rollback_files(project_id, plan)
                        self._update_apply(
                            apply_id, apply_status="recovered", recovery_state="none",
                            cleanup_status="pending", finished_at=now_iso(),
                        )
                        recovered += 1
                    except ManualRecoveryRequired as exc:
                        self._mark_manual(apply_id, project_id, str(exc))
                        manual += 1
                        continue
                    except Exception as exc:  # noqa: BLE001
                        self._mark_manual(apply_id, project_id, str(exc))
                        manual += 1
                        continue
            # 仅需补清理
            refreshed = self.db.query(
                "SELECT apply_status, cleanup_status, recovery_state, change_set_id "
                "FROM artifact_apply_log WHERE tenant_id = ? AND id = ?",
                (self.tenant_id, apply_id),
            )
            if refreshed:
                st, cs, rs, cset = str(refreshed[0][0]), str(refreshed[0][1]), str(refreshed[0][2]), refreshed[0][3]
                if st in ("committed", "aborted", "recovered") and cs in ("pending", "cleaning", "failed") and rs != "manual_required":
                    self._cleanup_apply(apply_id, project_id, cset)
                    cleaned += 1
        return {
            "project_id": project_id, "recovered": recovered,
            "cleaned": cleaned, "manual_required": manual,
        }

    # ------------------------------------------------------------ actions
    def _load_cs(self, project_id: str, change_set_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        rows = self.db.query(
            f"SELECT {CHANGE_SET_COLUMNS} FROM artifact_change_set "
            "WHERE tenant_id = ? AND project_id = ? AND id = ?",
            (self.tenant_id, project_id, change_set_id),
        )
        if not rows:
            raise ChangeNotFound("变更提案不存在", code="change_set_not_found")
        cs = change_set_payload(rows[0])
        item_rows = self.db.query(
            f"SELECT {CHANGE_ITEM_COLUMNS} FROM artifact_file_change "
            "WHERE tenant_id = ? AND change_set_id = ? ORDER BY created_at ASC, id ASC",
            (self.tenant_id, change_set_id),
        )
        return cs, [change_item_payload(r) for r in item_rows]

    def _live_maps(self, project_id: str) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        rows = self.db.query(
            "SELECT id, file_id, path, revision_no, size, sha256, content_type "
            "FROM project_file WHERE tenant_id = ? AND project_id = ?",
            (self.tenant_id, project_id),
        )
        by_id: dict[str, dict[str, Any]] = {}
        by_path: dict[str, dict[str, Any]] = {}
        for r in rows:
            live = {
                "id": str(r[0]), "file_id": str(r[1] or r[0]), "path": str(r[2]),
                "revision_no": int(r[3] or 1), "size": int(r[4] or 0),
                "sha256": str(r[5]), "content_type": str(r[6] or "application/octet-stream"),
            }
            by_id[live["file_id"]] = live
            by_path[live["path"]] = live
        return by_id, by_path

    def _select_items(
        self, cs: dict[str, Any], items: list[dict[str, Any]],
        file_ids: list[str] | None,
    ) -> tuple[list[dict[str, Any]], bool]:
        """返回 (选中项列表, 是否单文件操作)。"""
        open_items = [i for i in items if i["status"] in OPEN_STATUSES]
        if file_ids:
            wanted = list(dict.fromkeys(str(x) for x in file_ids))
            selected: list[dict[str, Any]] = []
            for fid in wanted:
                item = next((i for i in items if i["file_id"] == fid), None)
                if item is None:
                    raise ChangeNotFound(f"变更项不存在: {fid}", code="change_item_not_found")
                if item["status"] == "conflict":
                    raise ChangeConflict(
                        "冲突项不可直接接受，请拒绝后重新生成修改",
                        code="change_conflict",
                        details={"conflicts": [{
                            "file_id": item["file_id"], "item_id": item["id"],
                            "path": item.get("new_path") or item.get("old_path"),
                            "reason": item.get("conflict_reason") or "base_version_conflict",
                        }]},
                    )
                if item["status"] != "pending":
                    raise ChangeConflict(
                        f"变更项状态不可接受: {item['status']}",
                        code="invalid_item_status",
                        details={"file_id": fid, "status": item["status"]},
                    )
                selected.append(item)
            single = len(selected) == 1
            return selected, single
        conflicts = [i for i in open_items if i["status"] == "conflict"]
        if conflicts:
            raise ChangeConflict(
                "提案包含冲突项，整体接受失败，未应用任何文件",
                code="change_conflict",
                details={"conflicts": [{
                    "file_id": i["file_id"], "item_id": i["id"],
                    "path": i.get("new_path") or i.get("old_path"),
                    "reason": i.get("conflict_reason") or "base_version_conflict",
                } for i in conflicts]},
            )
        selected = [i for i in items if i["status"] == "pending"]
        if not selected:
            raise ChangeConflict("没有可接受的待审查变更项", code="no_open_items")
        return selected, False

    def _check_rename_dependencies(
        self, change_set_id: str, items: list[dict[str, Any]],
        selected: list[dict[str, Any]],
    ) -> None:
        rename_items = [
            i for i in items
            if i["change_type"] == "renamed" and i["status"] in OPEN_STATUSES
        ]
        selected_ids = {i["id"] for i in selected}
        selected_renames = [i for i in rename_items if i["id"] in selected_ids]
        if not selected_renames:
            return

        def _overlap(a: dict[str, Any], b: dict[str, Any]) -> bool:
            a_paths = {a.get("old_path"), a.get("new_path")} - {None}
            b_paths = {b.get("old_path"), b.get("new_path")} - {None}
            return bool(a_paths & b_paths)

        group_ids = {i["id"] for i in selected_renames}
        changed = True
        while changed:
            changed = False
            for item in rename_items:
                if item["id"] in group_ids:
                    continue
                if any(_overlap(item, g) for g in rename_items if g["id"] in group_ids):
                    group_ids.add(item["id"])
                    changed = True
        missing = [i for i in rename_items if i["id"] in group_ids and i["id"] not in selected_ids]
        if missing:
            required = sorted({i["file_id"] for i in missing})
            raise ChangeConflict(
                "重命名依赖组不完整，需同时选择相关重命名项",
                code="rename_dependency_incomplete",
                details={"required_file_ids": required},
            )

    def _validate_and_plan_accept(
        self, project_id: str, cs: dict[str, Any], items: list[dict[str, Any]],
        selected: list[dict[str, Any]], single: bool,
        actor: str, actor_type: str, comment: str,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """校验基础版本/路径映射/配额；返回 (conflicts, plan)。"""
        by_id, by_path = self._live_maps(project_id)
        conflicts: list[dict[str, Any]] = []
        for item in selected:
            ct = item["change_type"]
            live = by_id.get(item["file_id"])
            reason = None
            if ct == "added":
                if live is not None:
                    reason = "目标文件已存在"
                elif item.get("new_path") in by_path:
                    reason = "目标路径已被占用"
            else:
                if live is None:
                    reason = "文件已被删除"
                elif str(live["sha256"]) != str(item.get("base_sha") or "") or int(live["revision_no"]) != int(item.get("base_revision_no") or 0):
                    reason = "基础版本已变化"
                elif str(live["path"]) != str(item.get("old_path") or ""):
                    reason = "文件路径已变化"
            if reason:
                conflicts.append({
                    "item": item, "item_id": item["id"], "file_id": item["file_id"],
                    "path": item.get("new_path") or item.get("old_path"),
                    "reason": reason,
                })
        if conflicts:
            return conflicts, {}

        # Blob 完整性校验（无副作用错误，不标记 conflict）
        for item in selected:
            if item["change_type"] != "deleted":
                new_sha = str(item.get("new_sha") or "")
                storage = str(item.get("storage_rel") or (blob_rel(new_sha) if new_sha else ""))
                if not new_sha or not storage or not self.blobs.exists(storage):
                    raise ChangeError(
                        f"变更内容 Blob 缺失: {item.get('new_path')}",
                        status_code=400, code="blob_missing",
                    )
                if _sha_bytes(self.blobs.read(storage)) != new_sha:
                    raise ChangeError(
                        f"变更内容 Blob 哈希不符: {item.get('new_path')}",
                        status_code=500, code="blob_corrupt",
                    )

        # 重命名依赖闭包
        self._check_rename_dependencies(cs["id"], items, selected)

        # 路径映射检查
        final_map: dict[str, str] = {path: info["file_id"] for path, info in by_path.items()}
        path_errors: list[str] = []
        targets: dict[str, str] = {}
        # 先统一移除参与本次变更的旧路径（支持重命名交换/循环）
        for item in selected:
            ct = item["change_type"]
            if ct in ("deleted", "renamed") and item.get("old_path"):
                old_path = str(item["old_path"])
                if final_map.get(old_path) == item["file_id"]:
                    final_map.pop(old_path, None)
        for item in selected:
            ct = item["change_type"]
            if ct in ("added", "modified", "renamed"):
                new_path = str(item.get("new_path") or "")
                if not new_path:
                    path_errors.append(f"缺少目标路径: {item['file_id']}")
                    continue
                if new_path in targets and targets[new_path] != item["file_id"]:
                    path_errors.append(f"多个变更指向同一目标路径: {new_path}")
                targets[new_path] = item["file_id"]
                existing_owner = final_map.get(new_path)
                if existing_owner and existing_owner != item["file_id"]:
                    path_errors.append(f"目标路径与现有文件冲突: {new_path}")
                final_map[new_path] = item["file_id"]
            if ct == "renamed" and item.get("old_path") == item.get("new_path"):
                path_errors.append(f"无变化重命名: {item.get('new_path')}")
        # 文件/目录前缀冲突
        for path in final_map:
            parts = path.split("/")
            for idx in range(1, len(parts)):
                prefix = "/".join(parts[:idx])
                if prefix in final_map:
                    path_errors.append(f"文件与目录路径冲突: {prefix} 与 {path}")
                    break
        if path_errors:
            raise ChangeConflict(
                "路径映射校验失败，未应用任何文件",
                code="path_conflict",
                details={"errors": path_errors},
            )

        # 配额/文件数/清单规模
        current_total = sum(int(v["size"]) for v in by_id.values())
        current_count = len(by_id)
        new_total = current_total
        new_count = current_count
        for item in selected:
            ct = item["change_type"]
            live = by_id.get(item["file_id"])
            old_size = int(live["size"]) if live else 0
            if ct == "added":
                new_total += int(item.get("new_size") or 0)
                new_count += 1
            elif ct == "modified":
                new_total = new_total - old_size + int(item.get("new_size") or 0)
            elif ct == "deleted":
                new_total -= old_size
                new_count -= 1
            elif ct == "renamed":
                new_total = new_total - old_size + int(item.get("new_size") or old_size)
        if new_total > config.project_quota_bytes():
            raise ChangeError(
                f"项目工作区将超过 {config.project_quota_bytes() // (1024 * 1024)}MB 配额",
                status_code=400, code="quota_exceeded",
            )
        if new_count > config.max_files():
            raise ChangeError(
                f"项目文件数将超过上限 {config.max_files()}",
                status_code=400, code="max_files_exceeded",
            )
        if new_count > config.manifest_max_files():
            raise ChangeError(
                f"项目修订清单将超过上限 {config.manifest_max_files()}",
                status_code=400, code="manifest_limit_exceeded",
            )

        entries: list[dict[str, Any]] = []
        for item in selected:
            ct = item["change_type"]
            live = by_id.get(item["file_id"])
            base_rev = int(item.get("base_revision_no") or (live["revision_no"] if live else 0))
            entry: dict[str, Any] = {
                "file_id": item["file_id"],
                "item_id": item["id"],
                "change_set_id": cs["id"],
                "old_path": item.get("old_path"),
                "new_path": item.get("new_path"),
                "old_sha": item.get("base_sha"),
                "old_revision_no": base_rev,
                "old_size": int(live["size"]) if live else 0,
                "old_content_type": live["content_type"] if live else "application/octet-stream",
                "new_sha": item.get("new_sha"),
                "new_blob_rel": item.get("storage_rel"),
                "new_size": item.get("new_size"),
                "new_content_type": item.get("new_content_type"),
                "new_revision_no": base_rev + 1,
                "previous_path": None,
                "source": "agent_accept",
            }
            if ct == "added":
                entry["op"] = "add"
                entry["change_type"] = "created"
                entry["new_revision_no"] = 1
            elif ct == "modified":
                entry["op"] = "modify"
                entry["change_type"] = "modified"
            elif ct == "deleted":
                entry["op"] = "delete"
                entry["change_type"] = "deleted"
                entry["new_sha"] = None
                entry["new_blob_rel"] = None
                entry["new_size"] = None
                entry["new_content_type"] = None
                entry["new_revision_no"] = base_rev + 1
            elif ct == "renamed":
                entry["op"] = "rename"
                entry["change_type"] = "renamed"
                entry["previous_path"] = item.get("old_path")
            entries.append(entry)
        plan = {
            "op_scope": "change_set",
            "change_set_id": cs["id"],
            "project_id": project_id,
            "review_mode": "file" if single else "change_set",
            "selected_item_ids": [i["id"] for i in selected],
            "selected_file_ids": [i["file_id"] for i in selected],
            "actor": actor, "actor_type": actor_type, "comment": comment,
            "reset_revision_source": "change_accept",
            "files": entries,
        }
        return [], plan

    def _plan_accept(self, project_id: str, cs: dict[str, Any], items: list[dict[str, Any]],
                     selected: list[dict[str, Any]], single: bool, actor: str,
                     actor_type: str, comment: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return self._validate_and_plan_accept(
            project_id, cs, items, selected, single, actor, actor_type, comment,
        )

    def _mark_item_conflicts(
        self, project_id: str, cs_id: str, conflicts: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        if not conflicts:
            return []
        db = self._new_db()
        marked: list[dict[str, Any]] = []
        try:
            with db.transaction():
                now = now_iso()
                for conflict in conflicts:
                    item_id = conflict["item_id"]
                    reason = conflict["reason"]
                    db.execute(
                        "UPDATE artifact_file_change SET status = 'conflict', conflict_reason = ?, "
                        "updated_at = ? WHERE tenant_id = ? AND id = ? AND status = 'pending'",
                        (reason, now, self.tenant_id, item_id),
                    )
                    insert_review(
                        db, tenant_id=self.tenant_id, project_id=project_id,
                        change_set_id=cs_id, file_change_id=item_id, scope="file",
                        actor_type="system", actor="system", action="mark_conflict",
                        reason_code="base_version_conflict", comment=reason,
                    )
                    marked.append({
                        "file_id": conflict.get("file_id"), "item_id": item_id,
                        "path": conflict.get("path"), "reason": reason,
                    })
                recompute_change_set_status(db, tenant_id=self.tenant_id, change_set_id=cs_id)
        finally:
            db.close()
        self._audit(
            "file_change_conflict_marked", project_id, "system",
            {"change_set_id": cs_id, "conflicts": marked, "actor_type": "system",
             "reason_code": "base_version_conflict"},
        )
        return marked

    def accept(
        self, project_id: str, change_set_id: str, *, file_ids: list[str] | None = None,
        actor: str, actor_type: str = "user", comment: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        scope_digest = "all" if not file_ids else ",".join(sorted(str(x) for x in file_ids))
        fingerprint = None
        record_id = None
        if idempotency_key:
            fingerprint = idempotency.request_fingerprint(
                operation="accept", tenant_id=self.tenant_id, project_id=project_id,
                change_set_id=change_set_id, scope_digest=scope_digest,
                params={"file_ids": sorted(str(x) for x in (file_ids or [])), "comment": comment or ""},
            )
            record_id = idempotency.begin(
                self.db, tenant_id=self.tenant_id, project_id=project_id,
                idempotency_key=idempotency_key, operation="accept",
                fingerprint=fingerprint, change_set_id=change_set_id,
                scope_digest=scope_digest,
            )
        try:
            body = self._accept_impl(
                project_id, change_set_id, file_ids=file_ids, actor=actor,
                actor_type=actor_type, comment=comment,
            )
        except IdempotentReplay:
            raise
        except ChangeError as exc:
            if record_id:
                idempotency.complete(
                    self.db, record_id, status_code=exc.status_code, body=exc.payload(),
                )
            raise
        except Exception:
            if record_id:
                idempotency.abort(self.db, record_id)
            raise
        if record_id:
            idempotency.complete(
                self.db, record_id, status_code=200, body=body,
                apply_id=body.get("apply_id"),
            )
        return body

    def _accept_impl(
        self, project_id: str, change_set_id: str, *, file_ids: list[str] | None,
        actor: str, actor_type: str, comment: str, _lease: Any | None = None,
    ) -> dict[str, Any]:
        project = self.store.get(project_id, include_archived=True)
        if project is None:
            raise ChangeNotFound("项目不存在", code="project_not_found")
        if project.get("status") == "archived":
            raise ChangeError("项目已归档，请先恢复后再执行此操作", status_code=409, code="project_archived")
        self.store._baseline_if_needed(project_id)
        own_lease = _lease is None
        lease = _lease if _lease is not None else self._acquire_write(project_id)
        try:
            cs, items = self._load_cs(project_id, change_set_id)
            selected, single = self._select_items(cs, items, file_ids)
            conflicts, plan = self._plan_accept(
                project_id, cs, items, selected, single, actor, actor_type, comment,
            )
            if conflicts:
                marked = self._mark_item_conflicts(project_id, change_set_id, conflicts)
                raise ChangeConflict(
                    "基础版本冲突，未应用任何文件",
                    code="change_conflict", details={"conflicts": marked},
                )
            entries = plan["files"]
            selected_ids = [i["id"] for i in selected]
            selected_file_ids = [i["file_id"] for i in selected]
            cs_employee = cs.get("employee_id")
            cs_session = cs.get("session_id")

            def commit_fn(tx: Database, apply_id: str, _plan: dict[str, Any], _lease: Any) -> dict[str, Any]:
                now = now_iso()
                # Phase A：先删除目标行，释放路径
                for entry in entries:
                    if entry["op"] != "delete":
                        continue
                    cur = tx.execute(
                        "DELETE FROM project_file WHERE tenant_id = ? AND project_id = ? "
                        "AND file_id = ? AND revision_no = ?",
                        (
                            self.tenant_id, project_id, entry["file_id"],
                            int(entry.get("old_revision_no") or 0),
                        ),
                    )
                    if not cur or not cur.rowcount:
                        raise ChangeConflict("基础版本已变化，提交被拒绝", code="base_version_conflict")
                # Phase B：重命名先移到唯一临时路径，支持循环/交换
                for entry in entries:
                    if entry["op"] != "rename":
                        continue
                    cur = tx.execute(
                        "UPDATE project_file SET path = ?, revision_no = ?, updated_at = ? "
                        "WHERE tenant_id = ? AND project_id = ? AND file_id = ? AND revision_no = ?",
                        (
                            f"__rename_tmp__/{entry['file_id']}/{_new_id()}",
                            int(entry["new_revision_no"]), now, self.tenant_id, project_id,
                            entry["file_id"], int(entry.get("old_revision_no") or 0),
                        ),
                    )
                    if not cur or not cur.rowcount:
                        raise ChangeConflict("基础版本已变化，提交被拒绝", code="base_version_conflict")
                # Phase C：新增行与修改/重命名落盘到最终路径
                for entry in entries:
                    file_id = entry["file_id"]
                    new_rev = int(entry["new_revision_no"])
                    if entry["op"] == "add":
                        tx.execute(
                            "INSERT INTO project_file "
                            "(id, project_id, path, size, sha256, content_type, created_at, "
                            "tenant_id, file_id, revision_no, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                _new_id(), project_id, entry["new_path"],
                                int(entry.get("new_size") or 0), entry["new_sha"],
                                entry.get("new_content_type") or "application/octet-stream",
                                now, self.tenant_id, file_id, new_rev, now,
                            ),
                        )
                    elif entry["op"] == "modify":
                        cur = tx.execute(
                            "UPDATE project_file SET path = ?, size = ?, sha256 = ?, "
                            "content_type = ?, revision_no = ?, updated_at = ? "
                            "WHERE tenant_id = ? AND project_id = ? AND file_id = ? AND revision_no = ?",
                            (
                                entry["new_path"], int(entry.get("new_size") or 0),
                                entry["new_sha"], entry.get("new_content_type") or "application/octet-stream",
                                new_rev, now, self.tenant_id, project_id, file_id,
                                int(entry.get("old_revision_no") or 0),
                            ),
                        )
                        if not cur or not cur.rowcount:
                            raise ChangeConflict("基础版本已变化，提交被拒绝", code="base_version_conflict")
                    elif entry["op"] == "rename":
                        cur = tx.execute(
                            "UPDATE project_file SET path = ?, size = ?, sha256 = ?, "
                            "content_type = ?, updated_at = ? "
                            "WHERE tenant_id = ? AND project_id = ? AND file_id = ? AND revision_no = ?",
                            (
                                entry["new_path"], int(entry.get("new_size") or 0),
                                entry["new_sha"], entry.get("new_content_type") or "application/octet-stream",
                                now, self.tenant_id, project_id, file_id, new_rev,
                            ),
                        )
                        if not cur or not cur.rowcount:
                            raise ChangeConflict("基础版本已变化，提交被拒绝", code="base_version_conflict")
                # Phase D：版本记录与变更项状态
                for entry in entries:
                    file_id = entry["file_id"]
                    ct = entry["change_type"]
                    new_rev = int(entry["new_revision_no"])
                    storage_rel = entry.get("new_blob_rel") or (
                        blob_rel(str(entry["new_sha"])) if entry.get("new_sha") else None
                    )
                    version_rel = storage_rel if ct != "deleted" else (
                        entry.get("old_blob_rel") or blob_rel(str(entry.get("old_sha") or ""))
                    )
                    tx.execute(
                        "INSERT INTO project_file_version "
                        "(id, tenant_id, project_id, file_id, revision_no, path, previous_path, "
                        "size, sha256, content_type, storage_rel, deleted, change_type, source, "
                        "legacy_unlinked, change_set_id, actor, employee_id, session_id, summary, "
                        "created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            _new_id(), self.tenant_id, project_id, file_id, new_rev,
                            entry["old_path"] if ct == "deleted" else entry["new_path"],
                            entry.get("previous_path"),
                            int(entry.get("old_size") or 0) if ct == "deleted" else int(entry.get("new_size") or 0),
                            entry.get("old_sha") if ct == "deleted" else entry.get("new_sha"),
                            entry.get("old_content_type") if ct == "deleted"
                            else (entry.get("new_content_type") or "application/octet-stream"),
                            version_rel, 1 if ct == "deleted" else 0,
                            ct, "agent_accept", 0, change_set_id, actor,
                            cs_employee, cs_session, comment or "",
                            now,
                        ),
                    )
                    cur = tx.execute(
                        "UPDATE artifact_file_change SET status = 'accepted', conflict_reason = NULL, "
                        "updated_at = ? WHERE tenant_id = ? AND id = ? AND status = 'pending'",
                        (now, self.tenant_id, entry["item_id"]),
                    )
                    if not cur or not cur.rowcount:
                        raise ChangeConflict("变更项状态已变化，提交被拒绝", code="invalid_item_status")
                if single:
                    insert_review(
                        tx, tenant_id=self.tenant_id, project_id=project_id,
                        change_set_id=change_set_id, file_change_id=selected[0]["id"],
                        scope="file", actor_type=actor_type, actor=actor, action="accept",
                        reason_code="user_decision", comment=comment or "",
                    )
                else:
                    insert_review(
                        tx, tenant_id=self.tenant_id, project_id=project_id,
                        change_set_id=change_set_id, file_change_id=None,
                        scope="change_set", actor_type=actor_type, actor=actor, action="accept",
                        reason_code="user_decision", comment=comment or "",
                    )
                recompute_change_set_status(tx, tenant_id=self.tenant_id, change_set_id=change_set_id)
                marked = self._mark_invalidated_proposals(
                    tx, project_id, exclude_item_ids=set(selected_ids),
                )
                revision = create_project_revision(
                    tx, tenant_id=self.tenant_id, project_id=project_id,
                    source="change_accept", change_set_id=change_set_id,
                    apply_id=apply_id, actor=actor,
                    summary=comment or cs.get("summary") or cs.get("title") or "",
                )
                self._purge_kb_tx(tx, project_id, entries)
                return {
                    "project_revision_seq": revision["seq"],
                    "project_revision_id": revision["id"],
                    "applied_file_ids": selected_file_ids,
                    "conflicts_marked": marked,
                    "actor_type": actor_type,
                }

            outcome = self._execute_apply(
                project_id, plan, scope="change_set", change_set_id=change_set_id,
                lease=lease, commit_fn=commit_fn,
            )
            result = outcome["result"]
            change_set = change_service_for(self.db, tenant_id=self.tenant_id, store=self.store).get_change_set_detail(
                project_id, change_set_id,
            )
            body = {
                "detail": "ok",
                "change_set": change_set,
                "applied_file_ids": result.get("applied_file_ids") or selected_file_ids,
                "project_revision_seq": result.get("project_revision_seq"),
                "apply_id": outcome["apply_id"],
            }
            self._audit(
                "file_change_accept", project_id, actor,
                {
                    "change_set_id": change_set_id, "file_ids": selected_file_ids,
                    "paths": [e["new_path"] or e["old_path"] for e in entries],
                    "actor_type": actor_type, "reason_code": "user_decision",
                    "apply_id": outcome["apply_id"],
                    "project_revision_seq": result.get("project_revision_seq"),
                    "conflicts_marked": result.get("conflicts_marked") or [],
                },
                employee_id=cs_employee, session_id=cs_session,
            )
            return body
        finally:
            if own_lease:
                lease.release()

    # ------------------------------------------------- P1-1 版本间对比
    def _version_row(self, project_id: str, version_id: str) -> tuple:
        rows = self.db.query(
            "SELECT id, file_id, revision_no, path, size, sha256, content_type, deleted, "
            "change_type, legacy_unlinked, storage_rel FROM project_file_version "
            "WHERE tenant_id = ? AND project_id = ? AND id = ?",
            (self.tenant_id, project_id, version_id),
        )
        if not rows:
            raise ChangeNotFound("版本不存在", code="version_not_found")
        return rows[0]

    def _read_version_bytes(self, storage_rel: Any, sha256: Any) -> bytes:
        rel = str(storage_rel or "")
        candidates: list[Path] = []
        if rel:
            candidates.append(self.root / rel)
            candidates.append(self.root / ".versions" / rel)
        if sha256:
            candidates.append(self.blobs.path_for_sha(str(sha256)))
        root_resolved = self.root.resolve()
        for candidate in candidates:
            try:
                resolved = candidate.resolve()
            except OSError:
                continue
            if root_resolved != resolved and root_resolved not in resolved.parents:
                continue
            if resolved.is_file():
                return resolved.read_bytes()
        raise ChangeError("版本内容不存在", status_code=400, code="version_blob_missing")

    def diff_versions(
        self, project_id: str, *, file_id: str | None, from_id: str | None, to_id: str | None,
    ) -> dict[str, Any]:
        """P1-1：两个历史版本之间的内容对比（校验同 file_id、拒绝 legacy_unlinked）。"""
        if not file_id or not from_id or not to_id:
            raise ChangeError(
                "必须提供 file_id、from、to", status_code=400, code="invalid_args",
            )
        project = self.store.get(project_id, include_archived=True)
        if project is None:
            raise ChangeNotFound("项目不存在", code="project_not_found")
        self.store._baseline_if_needed(project_id)
        old_row = self._version_row(project_id, from_id)
        new_row = self._version_row(project_id, to_id)
        for row in (old_row, new_row):
            if int(row[9] or 0):
                raise ChangeError(
                    "历史遗留快照（未关联文件身份）不支持版本对比",
                    status_code=400, code="legacy_version_unsupported",
                )
            if str(row[1] or "") != file_id:
                raise ChangeNotFound("版本不属于该文件身份", code="version_not_found")
        old_bytes = self._read_version_bytes(old_row[10], old_row[5])
        new_bytes = self._read_version_bytes(new_row[10], new_row[5])
        diff = compute_diff(
            old_bytes, new_bytes, change_type="modified",
            old_path=str(old_row[3]), new_path=str(new_row[3]), file_id=file_id,
        )
        from cangqing_product.runtime.kernel.projects.structured_diff import structured_diff

        structured = structured_diff(
            old_bytes, new_bytes, path=str(new_row[3] or old_row[3]),
        )
        if structured is not None:
            diff["structured"] = structured
        diff["from_version"] = {
            "version_id": str(old_row[0]),
            "revision_no": int(old_row[2]) if old_row[2] is not None else None,
            "path": old_row[3], "sha256": old_row[5],
            "size": int(old_row[4] or 0),
            "change_type": old_row[8], "deleted": bool(old_row[7]),
        }
        diff["to_version"] = {
            "version_id": str(new_row[0]),
            "revision_no": int(new_row[2]) if new_row[2] is not None else None,
            "path": new_row[3], "sha256": new_row[5],
            "size": int(new_row[4] or 0),
            "change_type": new_row[8], "deleted": bool(new_row[7]),
        }
        return diff

    # ------------------------------------------- P1-2 Hunk / 行级部分接受
    def hunk_accept(
        self, project_id: str, change_set_id: str, *, file_id: str,
        hunk_ids: list[str] | None = None, hunk_indexes: list[int] | None = None,
        line_ids: list[str] | None = None,
        structured_ids: list[str] | None = None,
        expected_base_sha: str | None = None, actor: str, actor_type: str = "user",
        comment: str = "", idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        ids = sorted({str(x) for x in (hunk_ids or [])})
        indexes = sorted({int(x) for x in (hunk_indexes or [])})
        lines = sorted({str(x) for x in (line_ids or [])})
        structs = sorted({str(x) for x in (structured_ids or [])})
        scope_digest = (
            f"file:{file_id}:structured:{','.join(structs)}"
            if structs else
            f"file:{file_id}:hunks:{','.join(ids) or ','.join(f'h{i}' for i in indexes)}"
            + (f":lines:{','.join(lines)}" if lines else "")
        )
        record_id = None
        if idempotency_key:
            fingerprint = idempotency.request_fingerprint(
                operation="accept_hunks", tenant_id=self.tenant_id, project_id=project_id,
                change_set_id=change_set_id, scope_digest=scope_digest,
                params={
                    "file_id": file_id, "hunk_ids": ids, "hunk_indexes": indexes,
                    "line_ids": lines, "structured_ids": structs,
                    "expected_base_sha": expected_base_sha or "", "comment": comment or "",
                },
            )
            record_id = idempotency.begin(
                self.db, tenant_id=self.tenant_id, project_id=project_id,
                idempotency_key=idempotency_key, operation="accept_hunks",
                fingerprint=fingerprint, change_set_id=change_set_id,
                scope_digest=scope_digest,
            )
        try:
            body = self._hunk_accept_impl(
                project_id, change_set_id, file_id=file_id,
                hunk_ids=hunk_ids, hunk_indexes=hunk_indexes, line_ids=line_ids,
                structured_ids=structured_ids,
                expected_base_sha=expected_base_sha, actor=actor,
                actor_type=actor_type, comment=comment,
            )
        except IdempotentReplay:
            raise
        except ChangeError as exc:
            if record_id:
                idempotency.complete(
                    self.db, record_id, status_code=exc.status_code, body=exc.payload(),
                )
            raise
        except Exception:
            if record_id:
                idempotency.abort(self.db, record_id)
            raise
        if record_id:
            idempotency.complete(
                self.db, record_id, status_code=200, body=body,
                apply_id=body.get("apply_id"),
            )
        return body

    def _hunk_accept_impl(
        self, project_id: str, change_set_id: str, *, file_id: str,
        hunk_ids: list[str] | None, hunk_indexes: list[int] | None,
        line_ids: list[str] | None, structured_ids: list[str] | None,
        expected_base_sha: str | None, actor: str, actor_type: str, comment: str,
    ) -> dict[str, Any]:
        if not file_id:
            raise ChangeError("必须提供 file_id", status_code=400, code="invalid_args")
        if structured_ids and (hunk_ids or hunk_indexes or line_ids):
            raise ChangeError(
                "结构化块标识与行块/行标识不能混合提交", status_code=400, code="invalid_args",
            )
        if not hunk_ids and not hunk_indexes and not line_ids and not structured_ids:
            raise ChangeError("必须选择至少一个行块或变更行", status_code=400, code="no_hunks_selected")
        project = self.store.get(project_id, include_archived=True)
        if project is None:
            raise ChangeNotFound("项目不存在", code="project_not_found")
        if project.get("status") == "archived":
            raise ChangeError(
                "项目已归档，请先恢复后再执行此操作", status_code=409, code="project_archived",
            )
        self.store._baseline_if_needed(project_id)
        lease = self._acquire_write(project_id)
        try:
            cs, items = self._load_cs(project_id, change_set_id)
            item = next((i for i in items if i["file_id"] == file_id), None)
            if item is None:
                raise ChangeNotFound("变更项不存在", code="change_item_not_found")
            if item["status"] == "conflict":
                raise ChangeConflict(
                    "冲突项不可直接接受，请拒绝后重新生成修改",
                    code="change_conflict",
                    details={"conflicts": [{
                        "file_id": item["file_id"], "item_id": item["id"],
                        "path": item.get("new_path") or item.get("old_path"),
                        "reason": item.get("conflict_reason") or "base_version_conflict",
                    }]},
                )
            if item["status"] != "pending":
                raise ChangeConflict(
                    f"变更项状态不可接受: {item['status']}", code="invalid_item_status",
                    details={"file_id": file_id, "status": item["status"]},
                )
            if item["change_type"] not in ("modified", "added"):
                raise ChangeError(
                    "仅支持文本类新增/修改变更项的 Hunk 级接受（删除/重命名请整文件处理）",
                    status_code=400, code="hunk_unsupported",
                )
            if expected_base_sha and str(item.get("base_sha") or "") != str(expected_base_sha):
                raise ChangeConflict(
                    "基础版本已变化，请重新加载 Diff 后再选择行块",
                    code="base_version_conflict",
                    details={
                        "expected_base_sha": expected_base_sha,
                        "current_base_sha": item.get("base_sha"),
                    },
                )
            by_id, by_path = self._live_maps(project_id)
            live = by_id.get(file_id)
            conflict_reason = None
            if item["change_type"] == "added":
                if live is not None:
                    conflict_reason = "目标文件已存在"
                elif item.get("new_path") in by_path:
                    conflict_reason = "目标路径已被占用"
            else:
                if live is None:
                    conflict_reason = "文件已被删除"
                elif (
                    str(live["sha256"]) != str(item.get("base_sha") or "")
                    or int(live["revision_no"]) != int(item.get("base_revision_no") or 0)
                ):
                    conflict_reason = "基础版本已变化"
                elif str(live["path"]) != str(item.get("old_path") or ""):
                    conflict_reason = "文件路径已变化"
            if conflict_reason:
                marked = self._mark_item_conflicts(project_id, change_set_id, [{
                    "item": item, "item_id": item["id"], "file_id": file_id,
                    "path": item.get("new_path") or item.get("old_path"),
                    "reason": conflict_reason,
                }])
                raise ChangeConflict(
                    "基础版本冲突，未应用任何行块",
                    code="change_conflict", details={"conflicts": marked},
                )
            # 读取基础内容与提案最终目标内容（新增文件部分接受后 base_sha 指向已落盘版本）
            base_sha = str(item.get("base_sha") or "")
            if base_sha:
                base_rel = blob_rel(base_sha)
                if self.blobs.exists(base_rel):
                    old_bytes = self.blobs.read(base_rel)
                elif live is not None:
                    old_bytes = self._formal(project_id, str(live["path"])).read_bytes()
                elif item["change_type"] == "added":
                    old_bytes = b""
                else:
                    raise ChangeError(
                        "基础版本内容不存在", status_code=400, code="base_blob_missing",
                    )
            elif item["change_type"] == "added":
                old_bytes = b""
            elif live is not None:
                old_bytes = self._formal(project_id, str(live["path"])).read_bytes()
            else:
                raise ChangeError(
                    "基础版本内容不存在", status_code=400, code="base_blob_missing",
                )
            target_sha = str(item.get("new_sha") or "")
            target_rel = str(item.get("storage_rel") or (blob_rel(target_sha) if target_sha else ""))
            if not target_sha or not target_rel or not self.blobs.exists(target_rel):
                raise ChangeError("变更内容 Blob 缺失", status_code=400, code="blob_missing")
            new_bytes = self.blobs.read(target_rel)
            if _sha_bytes(new_bytes) != target_sha:
                raise ChangeError("变更内容 Blob 哈希不符", status_code=500, code="blob_corrupt")
            selected: set[str] = set()
            valid_line_ids: list[str] = []
            remaining_count = 0
            structured_mode = bool(structured_ids)

            def _full_accept() -> dict[str, Any]:
                body = self._accept_impl(
                    project_id, change_set_id, file_ids=[file_id], actor=actor,
                    actor_type=actor_type, comment=comment, _lease=lease,
                )
                body.setdefault("file_id", file_id)
                live_after = self._live_maps(project_id)[0].get(file_id)
                body.setdefault("revision_no", live_after["revision_no"] if live_after else None)
                if structured_mode:
                    body.setdefault("accepted_structured_ids", sorted(selected))
                else:
                    body.setdefault("accepted_hunks", sorted(selected))
                body.setdefault("remaining_hunks", 0)
                return body

            if structured_mode:
                from cangqing_product.runtime.kernel.projects.structured_diff import (
                    detect_format,
                    merge_docx_selection,
                    structured_diff,
                )

                item_path = str(item.get("new_path") or item.get("old_path") or "")
                if detect_format(item_path) != "docx":
                    raise ChangeError(
                        "目前仅 Word（.docx）支持结构化块级接受，其他格式请整文件处理",
                        status_code=400, code="hunk_unsupported",
                    )
                structured = structured_diff(old_bytes, new_bytes, path=item_path)
                if not structured or structured.get("fallback"):
                    raise ChangeError(
                        "Word 文档解析失败，无法逐块接受", status_code=400, code="hunk_unsupported",
                    )
                valid_ids = [
                    str(c.get("id")) for c in (structured.get("changes") or [])
                    if c.get("id")
                ]
                if not valid_ids:
                    raise ChangeError("当前没有可接受的差异块", status_code=400, code="no_diff_hunks")
                for sid in structured_ids or []:
                    sid_s = str(sid)
                    if sid_s not in valid_ids:
                        raise ChangeError(
                            f"未知的结构化变更标识: {sid_s}", status_code=400,
                            code="invalid_structured_id",
                        )
                    selected.add(sid_s)
                if not selected:
                    raise ChangeError("必须选择至少一个差异块", status_code=400, code="no_hunks_selected")
                if set(valid_ids).issubset(selected):
                    return _full_accept()
                merged_bytes = merge_docx_selection(old_bytes, new_bytes, keep_ids=selected)
                remaining_struct = structured_diff(merged_bytes, new_bytes, path=item_path)
                remaining_changes = list((remaining_struct or {}).get("changes") or [])
                if not remaining_changes:
                    return _full_accept()
                produced = structured_diff(old_bytes, merged_bytes, path=item_path)
                if not list((produced or {}).get("changes") or []):
                    raise ChangeError(
                        "所选内容未产生实际变化，请重新勾选", status_code=400,
                        code="no_effective_change",
                    )
                remaining_count = len(remaining_changes)
                base_rev = int(item.get("base_revision_no") or 0)
                ctype = str(
                    item.get("new_content_type")
                    or "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                )
            else:
                old_text = decode_text(old_bytes)
                new_text = decode_text(new_bytes)
                if old_text is None or new_text is None:
                    raise ChangeError(
                        "仅支持文本文件的 Hunk 级接受", status_code=400, code="hunk_unsupported",
                    )
                hunks = list_hunks(old_text, new_text)
                if not hunks:
                    raise ChangeError("当前没有可接受的差异行块", status_code=400, code="no_diff_hunks")
                valid_ids = [str(h["id"]) for h in hunks]
                valid_line_ids = all_changed_line_ids(old_text, new_text)
                for hid in hunk_ids or []:
                    hid_s = str(hid)
                    if hid_s not in valid_ids:
                        raise ChangeError(
                            f"未知的行块标识: {hid_s}", status_code=400, code="invalid_hunk_id",
                        )
                    selected.add(hid_s)
                for idx in hunk_indexes or []:
                    try:
                        hid_s = f"h{int(idx)}"
                    except (TypeError, ValueError) as exc:
                        raise ChangeError(
                            "行块序号无效", status_code=400, code="invalid_hunk_id",
                        ) from exc
                    if hid_s not in valid_ids:
                        raise ChangeError(
                            f"未知的行块序号: {idx}", status_code=400, code="invalid_hunk_id",
                        )
                    selected.add(hid_s)
                for lid in line_ids or []:
                    lid_s = str(lid)
                    if lid_s not in valid_line_ids:
                        raise ChangeError(
                            f"未知的变更行标识: {lid_s}", status_code=400, code="invalid_line_id",
                        )
                    selected.add(lid_s)
                if not selected:
                    raise ChangeError("必须选择至少一个行块或变更行", status_code=400, code="no_hunks_selected")
                if selection_covers_all(old_text, new_text, selected):
                    return _full_accept()
                merged_text = apply_selection(old_text, new_text, selected)
                merged_bytes = merged_text.encode("utf-8")
                if merged_bytes == old_bytes:
                    raise ChangeError(
                        "所选内容未产生实际变化，请重新勾选", status_code=400,
                        code="no_effective_change",
                    )
                remaining_count = len(valid_ids) - len(selected)
                base_rev = int(item.get("base_revision_no") or 0)
                ctype = str(item.get("new_content_type") or "text/plain; charset=utf-8")
            merged_sha, merged_rel = self.blobs.put(merged_bytes)
            if merged_sha == target_sha:
                return _full_accept()
            if item["change_type"] == "added":
                entry: dict[str, Any] = {
                    "op": "add", "file_id": file_id, "old_path": None,
                    "new_path": item.get("new_path"), "old_sha": None,
                    "old_revision_no": 0, "old_size": 0,
                    "old_content_type": "application/octet-stream",
                    "new_sha": merged_sha, "new_blob_rel": merged_rel,
                    "new_size": len(merged_bytes), "new_content_type": ctype,
                    "new_revision_no": 1, "change_type": "created",
                    "source": "hunk_accept", "previous_path": None,
                }
            else:
                assert live is not None
                entry = {
                    "op": "modify", "file_id": file_id,
                    "old_path": live["path"], "new_path": item.get("new_path") or live["path"],
                    "old_sha": item.get("base_sha"), "old_revision_no": base_rev,
                    "old_size": live["size"], "old_content_type": live["content_type"],
                    "new_sha": merged_sha, "new_blob_rel": merged_rel,
                    "new_size": len(merged_bytes), "new_content_type": ctype,
                    "new_revision_no": base_rev + 1, "change_type": "modified",
                    "source": "hunk_accept", "previous_path": None,
                }
            plan = {
                "op_scope": "change_set", "change_set_id": change_set_id,
                "project_id": project_id, "review_mode": "file",
                "selected_item_ids": [item["id"]], "selected_file_ids": [file_id],
                "actor": actor, "actor_type": actor_type, "comment": comment,
                ("accepted_structured_ids" if structured_mode else "accepted_hunks"): sorted(selected),
                "reset_revision_source": "change_accept",
                "files": [entry],
            }
            cs_employee = cs.get("employee_id")
            cs_session = cs.get("session_id")
            item_lock_version = int(item.get("lock_version") or 1)
            summary_text = comment or f"部分接受（选中 {len(selected)} 项）"

            def commit_fn(tx: Database, apply_id: str, _plan: dict[str, Any], _lease: Any) -> dict[str, Any]:
                now = now_iso()
                if entry["op"] == "modify":
                    cur = tx.execute(
                        "UPDATE project_file SET path = ?, size = ?, sha256 = ?, content_type = ?, "
                        "revision_no = ?, updated_at = ? WHERE tenant_id = ? AND project_id = ? "
                        "AND file_id = ? AND revision_no = ?",
                        (
                            entry["new_path"], len(merged_bytes), merged_sha, ctype,
                            entry["new_revision_no"], now, self.tenant_id, project_id,
                            file_id, base_rev,
                        ),
                    )
                    if not cur or not cur.rowcount:
                        raise ChangeConflict("基础版本已变化，提交被拒绝", code="base_version_conflict")
                else:
                    tx.execute(
                        "INSERT INTO project_file "
                        "(id, project_id, path, size, sha256, content_type, created_at, "
                        "tenant_id, file_id, revision_no, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            _new_id(), project_id, entry["new_path"], len(merged_bytes),
                            merged_sha, ctype, now, self.tenant_id, file_id,
                            entry["new_revision_no"], now,
                        ),
                    )
                tx.execute(
                    "INSERT INTO project_file_version "
                    "(id, tenant_id, project_id, file_id, revision_no, path, previous_path, "
                    "size, sha256, content_type, storage_rel, deleted, change_type, source, "
                    "legacy_unlinked, change_set_id, actor, employee_id, session_id, summary, "
                    "created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        _new_id(), self.tenant_id, project_id, file_id,
                        entry["new_revision_no"], entry["new_path"], None,
                        len(merged_bytes), merged_sha, ctype, merged_rel, 0,
                        entry["change_type"], "hunk_accept", 0, change_set_id, actor,
                        cs_employee, cs_session, summary_text, now,
                    ),
                )
                cur = tx.execute(
                    "UPDATE artifact_file_change SET "
                    "old_path = CASE WHEN change_type = 'added' THEN new_path ELSE old_path END, "
                    "change_type = CASE WHEN change_type = 'added' THEN 'modified' ELSE change_type END, "
                    "base_sha = ?, base_revision_no = ?, "
                    "lock_version = lock_version + 1, updated_at = ? "
                    "WHERE tenant_id = ? AND id = ? AND status = 'pending' AND lock_version = ?",
                    (
                        merged_sha, entry["new_revision_no"], now,
                        self.tenant_id, item["id"], item_lock_version,
                    ),
                )
                if not cur or not cur.rowcount:
                    raise ChangeConflict("变更项状态已变化，提交被拒绝", code="invalid_item_status")
                insert_review(
                    tx, tenant_id=self.tenant_id, project_id=project_id,
                    change_set_id=change_set_id, file_change_id=item["id"],
                    scope="file", actor_type=actor_type, actor=actor,
                    action="accept_hunks", reason_code="user_decision",
                    comment=summary_text,
                )
                recompute_change_set_status(tx, tenant_id=self.tenant_id, change_set_id=change_set_id)
                marked = self._mark_invalidated_proposals(
                    tx, project_id, exclude_item_ids={item["id"]},
                )
                revision = create_project_revision(
                    tx, tenant_id=self.tenant_id, project_id=project_id,
                    source="change_accept", change_set_id=change_set_id,
                    apply_id=apply_id, actor=actor,
                    summary=summary_text or cs.get("summary") or cs.get("title") or "",
                )
                self._purge_kb_tx(tx, project_id, [entry])
                result_payload = {
                    "project_revision_seq": revision["seq"],
                    "project_revision_id": revision["id"],
                    "applied_file_ids": [file_id],
                    "conflicts_marked": marked,
                    "actor_type": actor_type,
                    ("accepted_structured_ids" if structured_mode else "accepted_hunks"): sorted(selected),
                    "remaining_hunks": remaining_count,
                    "revision_no": entry["new_revision_no"],
                }
                return result_payload

            outcome = self._execute_apply(
                project_id, plan, scope="change_set", change_set_id=change_set_id,
                lease=lease, commit_fn=commit_fn,
            )
            result = outcome["result"]
            change_set = change_service_for(
                self.db, tenant_id=self.tenant_id, store=self.store,
            ).get_change_set_detail(project_id, change_set_id)
            body = {
                "detail": "ok",
                "change_set": change_set,
                "applied_file_ids": [file_id],
                "project_revision_seq": result.get("project_revision_seq"),
                "apply_id": outcome["apply_id"],
                "file_id": file_id,
                "revision_no": result.get("revision_no"),
                "accepted_hunks": result.get("accepted_hunks"),
                "accepted_structured_ids": result.get("accepted_structured_ids"),
                "remaining_hunks": result.get("remaining_hunks"),
            }
            audit_detail = {
                "change_set_id": change_set_id, "file_id": file_id,
                "hunk_ids": sorted(selected),
                "line_ids": sorted(x for x in selected if x in set(valid_line_ids)),
                "path": entry.get("new_path"),
                "actor_type": actor_type, "reason_code": "user_decision",
                "apply_id": outcome["apply_id"],
                "project_revision_seq": result.get("project_revision_seq"),
                "revision_no": result.get("revision_no"),
                "conflicts_marked": result.get("conflicts_marked") or [],
            }
            if structured_mode:
                audit_detail["structured_ids"] = sorted(selected)
            self._audit("file_change_accept_hunks", project_id, actor, audit_detail,
                        employee_id=cs_employee, session_id=cs_session)
            return body
        finally:
            lease.release()

    # ------------------------------------------- P1-2 Hunk / 行级拒绝
    def hunk_reject(
        self, project_id: str, change_set_id: str, *, file_id: str,
        hunk_ids: list[str] | None = None, hunk_indexes: list[int] | None = None,
        line_ids: list[str] | None = None,
        structured_ids: list[str] | None = None,
        expected_base_sha: str | None = None, actor: str, actor_type: str = "user",
        comment: str = "", idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        ids = sorted({str(x) for x in (hunk_ids or [])})
        indexes = sorted({int(x) for x in (hunk_indexes or [])})
        lines = sorted({str(x) for x in (line_ids or [])})
        structs = sorted({str(x) for x in (structured_ids or [])})
        scope_digest = (
            f"file:{file_id}:structured:{','.join(structs)}"
            if structs else
            f"file:{file_id}:hunks:{','.join(ids) or ','.join(f'h{i}' for i in indexes)}"
            + (f":lines:{','.join(lines)}" if lines else "")
        )
        record_id = None
        if idempotency_key:
            fingerprint = idempotency.request_fingerprint(
                operation="reject_hunks", tenant_id=self.tenant_id, project_id=project_id,
                change_set_id=change_set_id, scope_digest=scope_digest,
                params={
                    "file_id": file_id, "hunk_ids": ids, "hunk_indexes": indexes,
                    "line_ids": lines, "structured_ids": structs,
                    "expected_base_sha": expected_base_sha or "", "comment": comment or "",
                },
            )
            record_id = idempotency.begin(
                self.db, tenant_id=self.tenant_id, project_id=project_id,
                idempotency_key=idempotency_key, operation="reject_hunks",
                fingerprint=fingerprint, change_set_id=change_set_id,
                scope_digest=scope_digest,
            )
        try:
            body = self._hunk_reject_impl(
                project_id, change_set_id, file_id=file_id,
                hunk_ids=hunk_ids, hunk_indexes=hunk_indexes, line_ids=line_ids,
                structured_ids=structured_ids,
                expected_base_sha=expected_base_sha, actor=actor,
                actor_type=actor_type, comment=comment,
            )
        except IdempotentReplay:
            raise
        except ChangeError as exc:
            if record_id:
                idempotency.complete(
                    self.db, record_id, status_code=exc.status_code, body=exc.payload(),
                )
            raise
        except Exception:
            if record_id:
                idempotency.abort(self.db, record_id)
            raise
        if record_id:
            idempotency.complete(
                self.db, record_id, status_code=200, body=body,
                apply_id=body.get("apply_id"),
            )
        return body

    def _hunk_reject_impl(
        self, project_id: str, change_set_id: str, *, file_id: str,
        hunk_ids: list[str] | None, hunk_indexes: list[int] | None,
        line_ids: list[str] | None, structured_ids: list[str] | None,
        expected_base_sha: str | None, actor: str, actor_type: str, comment: str,
    ) -> dict[str, Any]:
        if not file_id:
            raise ChangeError("必须提供 file_id", status_code=400, code="invalid_args")
        if structured_ids and (hunk_ids or hunk_indexes or line_ids):
            raise ChangeError(
                "结构化块标识与行块/行标识不能混合提交", status_code=400, code="invalid_args",
            )
        if not hunk_ids and not hunk_indexes and not line_ids and not structured_ids:
            raise ChangeError("必须选择至少一个行块或变更行", status_code=400, code="no_hunks_selected")
        project = self.store.get(project_id, include_archived=True)
        if project is None:
            raise ChangeNotFound("项目不存在", code="project_not_found")
        if project.get("status") == "archived":
            raise ChangeError(
                "项目已归档，请先恢复后再执行此操作", status_code=409, code="project_archived",
            )
        self.store._baseline_if_needed(project_id)
        lease = self._acquire_write(project_id)
        try:
            cs, items = self._load_cs(project_id, change_set_id)
            item = next((i for i in items if i["file_id"] == file_id), None)
            if item is None:
                raise ChangeNotFound("变更项不存在", code="change_item_not_found")
            if item["status"] == "conflict":
                raise ChangeConflict(
                    "冲突项不可直接拒绝部分内容，请整项拒绝后重新生成",
                    code="change_conflict",
                    details={"conflicts": [{
                        "file_id": item["file_id"], "item_id": item["id"],
                        "path": item.get("new_path") or item.get("old_path"),
                        "reason": item.get("conflict_reason") or "base_version_conflict",
                    }]},
                )
            if item["status"] != "pending":
                raise ChangeConflict(
                    f"变更项状态不可拒绝: {item['status']}", code="invalid_item_status",
                    details={"file_id": file_id, "status": item["status"]},
                )
            if item["change_type"] not in ("modified", "added"):
                raise ChangeError(
                    "仅支持文本类新增/修改变更项的 Hunk 级拒绝（删除/重命名请整文件处理）",
                    status_code=400, code="hunk_unsupported",
                )
            if expected_base_sha and str(item.get("base_sha") or "") != str(expected_base_sha):
                raise ChangeConflict(
                    "基础版本已变化，请重新加载 Diff 后再选择内容",
                    code="base_version_conflict",
                    details={
                        "expected_base_sha": expected_base_sha,
                        "current_base_sha": item.get("base_sha"),
                    },
                )
            by_id, by_path = self._live_maps(project_id)
            live = by_id.get(file_id)
            conflict_reason = None
            if item["change_type"] == "added":
                if live is not None:
                    conflict_reason = "目标文件已存在"
                elif item.get("new_path") in by_path:
                    conflict_reason = "目标路径已被占用"
            else:
                if live is None:
                    conflict_reason = "文件已被删除"
                elif (
                    str(live["sha256"]) != str(item.get("base_sha") or "")
                    or int(live["revision_no"]) != int(item.get("base_revision_no") or 0)
                ):
                    conflict_reason = "基础版本已变化"
                elif str(live["path"]) != str(item.get("old_path") or ""):
                    conflict_reason = "文件路径已变化"
            if conflict_reason:
                marked = self._mark_item_conflicts(project_id, change_set_id, [{
                    "item": item, "item_id": item["id"], "file_id": file_id,
                    "path": item.get("new_path") or item.get("old_path"),
                    "reason": conflict_reason,
                }])
                raise ChangeConflict(
                    "基础版本冲突，未应用任何拒绝操作",
                    code="change_conflict", details={"conflicts": marked},
                )
            base_sha = str(item.get("base_sha") or "")
            if base_sha:
                base_rel = blob_rel(base_sha)
                if self.blobs.exists(base_rel):
                    old_bytes = self.blobs.read(base_rel)
                elif live is not None:
                    old_bytes = self._formal(project_id, str(live["path"])).read_bytes()
                elif item["change_type"] == "added":
                    old_bytes = b""
                else:
                    raise ChangeError(
                        "基础版本内容不存在", status_code=400, code="base_blob_missing",
                    )
            elif item["change_type"] == "added":
                old_bytes = b""
            elif live is not None:
                old_bytes = self._formal(project_id, str(live["path"])).read_bytes()
            else:
                raise ChangeError(
                    "基础版本内容不存在", status_code=400, code="base_blob_missing",
                )
            target_sha = str(item.get("new_sha") or "")
            target_rel = str(item.get("storage_rel") or (blob_rel(target_sha) if target_sha else ""))
            if not target_sha or not target_rel or not self.blobs.exists(target_rel):
                raise ChangeError("变更内容 Blob 缺失", status_code=400, code="blob_missing")
            new_bytes = self.blobs.read(target_rel)
            if _sha_bytes(new_bytes) != target_sha:
                raise ChangeError("变更内容 Blob 哈希不符", status_code=500, code="blob_corrupt")
            structured_mode = bool(structured_ids)
            selected: set[str] = set()
            valid_line_ids: list[str] = []
            remaining_lines = 0
            remaining_hunks = 0

            def _full_reject() -> dict[str, Any]:
                body = self._reject_impl(
                    project_id, change_set_id, file_ids=[file_id],
                    actor=actor, actor_type=actor_type, comment=comment,
                )
                body.setdefault("file_id", file_id)
                body.setdefault("rejected_all", True)
                if structured_mode:
                    body.setdefault("rejected_structured_ids", sorted(selected))
                body.setdefault("remaining_hunks", 0)
                return body

            if structured_mode:
                from cangqing_product.runtime.kernel.projects.structured_diff import (
                    detect_format,
                    merge_docx_selection,
                    structured_diff,
                )

                item_path = str(item.get("new_path") or item.get("old_path") or "")
                if detect_format(item_path) != "docx":
                    raise ChangeError(
                        "目前仅 Word（.docx）支持结构化块级拒绝，其他格式请整文件处理",
                        status_code=400, code="hunk_unsupported",
                    )
                structured = structured_diff(old_bytes, new_bytes, path=item_path)
                if not structured or structured.get("fallback"):
                    raise ChangeError(
                        "Word 文档解析失败，无法逐块拒绝", status_code=400, code="hunk_unsupported",
                    )
                valid_ids = [
                    str(c.get("id")) for c in (structured.get("changes") or [])
                    if c.get("id")
                ]
                if not valid_ids:
                    raise ChangeError("当前没有可拒绝的差异块", status_code=400, code="no_diff_hunks")
                for sid in structured_ids or []:
                    sid_s = str(sid)
                    if sid_s not in valid_ids:
                        raise ChangeError(
                            f"未知的结构化变更标识: {sid_s}", status_code=400,
                            code="invalid_structured_id",
                        )
                    selected.add(sid_s)
                if not selected:
                    raise ChangeError("必须选择至少一个差异块", status_code=400, code="no_hunks_selected")
                if set(valid_ids).issubset(selected):
                    return _full_reject()
                keep_ids = set(valid_ids) - selected
                narrowed_bytes = merge_docx_selection(old_bytes, new_bytes, keep_ids=keep_ids)
                narrowed_struct = structured_diff(old_bytes, narrowed_bytes, path=item_path)
                narrowed_changes = list((narrowed_struct or {}).get("changes") or [])
                if not narrowed_changes:
                    return _full_reject()
                if len(narrowed_changes) >= len(valid_ids):
                    raise ChangeError(
                        "所选内容未产生实际变化，请重新选择", status_code=400,
                        code="no_effective_change",
                    )
                remaining_hunks = len(narrowed_changes)
                remaining_lines = 0
            else:
                old_text = decode_text(old_bytes)
                new_text = decode_text(new_bytes)
                if old_text is None or new_text is None:
                    raise ChangeError(
                        "仅支持文本文件的 Hunk 级拒绝", status_code=400, code="hunk_unsupported",
                    )
                hunks = list_hunks(old_text, new_text)
                if not hunks:
                    raise ChangeError("当前没有可拒绝的差异内容", status_code=400, code="no_diff_hunks")
                valid_ids = [str(h["id"]) for h in hunks]
                valid_line_ids = all_changed_line_ids(old_text, new_text)
                for hid in hunk_ids or []:
                    hid_s = str(hid)
                    if hid_s not in valid_ids:
                        raise ChangeError(
                            f"未知的行块标识: {hid_s}", status_code=400, code="invalid_hunk_id",
                        )
                    selected.add(hid_s)
                for idx in hunk_indexes or []:
                    try:
                        hid_s = f"h{int(idx)}"
                    except (TypeError, ValueError) as exc:
                        raise ChangeError(
                            "行块序号无效", status_code=400, code="invalid_hunk_id",
                        ) from exc
                    if hid_s not in valid_ids:
                        raise ChangeError(
                            f"未知的行块序号: {idx}", status_code=400, code="invalid_hunk_id",
                        )
                    selected.add(hid_s)
                for lid in line_ids or []:
                    lid_s = str(lid)
                    if lid_s not in valid_line_ids:
                        raise ChangeError(
                            f"未知的变更行标识: {lid_s}", status_code=400, code="invalid_line_id",
                        )
                    selected.add(lid_s)
                if not selected:
                    raise ChangeError("必须选择至少一个行块或变更行", status_code=400, code="no_hunks_selected")
                if selection_covers_all(old_text, new_text, selected):
                    return _full_reject()
                narrowed_text = apply_rejection(old_text, new_text, selected)
                narrowed_bytes = narrowed_text.encode("utf-8")
                if narrowed_bytes == old_bytes:
                    return _full_reject()
                if narrowed_bytes == new_bytes:
                    raise ChangeError(
                        "所选内容未产生实际变化，请重新选择", status_code=400,
                        code="no_effective_change",
                    )
                remaining_lines = len(all_changed_line_ids(old_text, narrowed_text))
                remaining_hunks = len(list_hunks(old_text, narrowed_text))
            narrowed_sha, narrowed_rel = self.blobs.put(narrowed_bytes)
            item_lock_version = int(item.get("lock_version") or 1)
            summary_text = comment or f"部分拒绝（选中 {len(selected)} 项）"
            db = self._new_db()
            try:
                with db.transaction():
                    now = now_iso()
                    cur = db.execute(
                        "UPDATE artifact_file_change SET new_sha = ?, storage_rel = ?, "
                        "new_size = ?, lock_version = lock_version + 1, updated_at = ? "
                        "WHERE tenant_id = ? AND id = ? AND status = 'pending' AND lock_version = ?",
                        (
                            narrowed_sha, narrowed_rel, len(narrowed_bytes), now,
                            self.tenant_id, item["id"], item_lock_version,
                        ),
                    )
                    if not cur or not cur.rowcount:
                        raise ChangeConflict("变更项状态已变化，拒绝失败", code="invalid_item_status")
                    insert_review(
                        db, tenant_id=self.tenant_id, project_id=project_id,
                        change_set_id=change_set_id, file_change_id=item["id"],
                        scope="file", actor_type=actor_type, actor=actor,
                        action="reject_hunks", reason_code="user_decision",
                        comment=summary_text,
                    )
                    recompute_change_set_status(
                        db, tenant_id=self.tenant_id, change_set_id=change_set_id,
                    )
            finally:
                db.close()
            service = change_service_for(self.db, tenant_id=self.tenant_id, store=self.store)
            change_set = service.get_change_set_detail(project_id, change_set_id)
            body = {
                "detail": "ok",
                "change_set": change_set,
                "file_id": file_id,
                "rejected_all": False,
                "new_sha": narrowed_sha,
                "remaining_hunks": remaining_hunks,
                "remaining_lines": remaining_lines,
            }
            audit_detail = {
                "change_set_id": change_set_id, "file_id": file_id,
                "hunk_ids": sorted(selected),
                "line_ids": sorted(x for x in selected if x in set(valid_line_ids)),
                "path": item.get("new_path") or item.get("old_path"),
                "actor_type": actor_type, "reason_code": "user_decision",
                "new_sha": narrowed_sha, "remaining_lines": remaining_lines,
            }
            if structured_mode:
                body["rejected_structured_ids"] = sorted(selected)
                audit_detail["structured_ids"] = sorted(selected)
            self._audit("file_change_reject_hunks", project_id, actor, audit_detail,
                        employee_id=cs.get("employee_id"), session_id=cs.get("session_id"))
            return body
        finally:
            lease.release()

    def _mark_invalidated_proposals(
        self, tx: Database, project_id: str, *, exclude_item_ids: set[str],
    ) -> list[dict[str, Any]]:
        """接受/上传/删除/回退/恢复后，联动把失效的其它 pending 项标冲突（系统审查记录）。"""
        rows = tx.query(
            f"SELECT {CHANGE_ITEM_COLUMNS} FROM artifact_file_change "
            "WHERE tenant_id = ? AND project_id = ? AND status = 'pending'",
            (self.tenant_id, project_id),
        )
        pending = [change_item_payload(r) for r in rows]
        if not pending:
            return []
        live_rows = tx.query(
            "SELECT file_id, path, sha256, revision_no FROM project_file "
            "WHERE tenant_id = ? AND project_id = ?",
            (self.tenant_id, project_id),
        )
        by_id = {
            str(r[0]): {
                "file_id": str(r[0]), "path": str(r[1]), "sha256": str(r[2]),
                "revision_no": int(r[3] or 1),
            }
            for r in live_rows if r[0]
        }
        by_path = {str(r[1]): str(r[0]) for r in live_rows}
        marked: list[dict[str, Any]] = []
        affected_cs: set[str] = set()
        now = now_iso()
        for item in pending:
            if item["id"] in exclude_item_ids:
                continue
            ct = item["change_type"]
            reason = None
            live = by_id.get(item["file_id"])
            if ct == "added":
                if live is not None:
                    reason = "目标文件已存在"
                elif item.get("new_path") in by_path:
                    reason = "目标路径已被占用"
            else:
                if live is None:
                    reason = "文件已被删除"
                elif str(live["sha256"]) != str(item.get("base_sha") or "") or int(live["revision_no"]) != int(item.get("base_revision_no") or 0):
                    reason = "基础版本已变化"
                elif str(live["path"]) != str(item.get("old_path") or ""):
                    reason = "文件路径已变化"
                elif ct in ("modified", "renamed") and item.get("new_path") in by_path and by_path[item["new_path"]] != item["file_id"]:
                    reason = "目标路径已被占用"
            if not reason:
                continue
            cur = tx.execute(
                "UPDATE artifact_file_change SET status = 'conflict', conflict_reason = ?, "
                "updated_at = ? WHERE tenant_id = ? AND id = ? AND status = 'pending'",
                (reason, now, self.tenant_id, item["id"]),
            )
            if not cur or not cur.rowcount:
                continue
            insert_review(
                tx, tenant_id=self.tenant_id, project_id=project_id,
                change_set_id=item["change_set_id"], file_change_id=item["id"],
                scope="file", actor_type="system", actor="system", action="mark_conflict",
                reason_code="base_version_conflict", comment=reason,
            )
            affected_cs.add(item["change_set_id"])
            marked.append({
                "change_set_id": item["change_set_id"], "item_id": item["id"],
                "file_id": item["file_id"], "path": item.get("new_path") or item.get("old_path"),
                "reason": reason,
            })
        for cs_id in affected_cs:
            recompute_change_set_status(tx, tenant_id=self.tenant_id, change_set_id=cs_id)
        return marked

    def _purge_kb_tx(self, tx: Database, project_id: str, entries: list[dict[str, Any]]) -> None:
        try:
            from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

            kb = KnowledgeStore(tx, tenant_id=self.tenant_id)
            paths = set()
            for entry in entries:
                for key in ("old_path", "new_path"):
                    value = entry.get(key)
                    if value:
                        paths.add(str(value))
            for path in paths:
                try:
                    kb.delete_project_documents(project_id, path)
                except Exception:  # noqa: BLE001
                    logger.exception("清理知识库切片失败: project=%s path=%s", project_id, path)
        except Exception:  # noqa: BLE001
            logger.exception("初始化知识库清理失败: project=%s", project_id)

    # ------------------------------------------------------------- reject
    def reject(
        self, project_id: str, change_set_id: str, *, file_ids: list[str] | None = None,
        actor: str, actor_type: str = "user", comment: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        scope_digest = "all" if not file_ids else ",".join(sorted(str(x) for x in file_ids))
        record_id = None
        if idempotency_key:
            fp = idempotency.request_fingerprint(
                operation="reject", tenant_id=self.tenant_id, project_id=project_id,
                change_set_id=change_set_id, scope_digest=scope_digest,
                params={"file_ids": sorted(str(x) for x in (file_ids or [])), "comment": comment or ""},
            )
            record_id = idempotency.begin(
                self.db, tenant_id=self.tenant_id, project_id=project_id,
                idempotency_key=idempotency_key, operation="reject", fingerprint=fp,
                change_set_id=change_set_id, scope_digest=scope_digest,
            )
        try:
            body = self._reject_impl(
                project_id, change_set_id, file_ids=file_ids, actor=actor,
                actor_type=actor_type, comment=comment,
            )
        except IdempotentReplay:
            raise
        except ChangeError as exc:
            if record_id:
                idempotency.complete(self.db, record_id, status_code=exc.status_code, body=exc.payload())
            raise
        except Exception:
            if record_id:
                idempotency.abort(self.db, record_id)
            raise
        if record_id:
            idempotency.complete(self.db, record_id, status_code=200, body=body)
        return body

    def _reject_impl(
        self, project_id: str, change_set_id: str, *, file_ids: list[str] | None,
        actor: str, actor_type: str, comment: str,
    ) -> dict[str, Any]:
        db = self._new_db()
        marked: list[str] = []
        try:
            with db.transaction():
                rows = db.query(
                    f"SELECT {CHANGE_SET_COLUMNS} FROM artifact_change_set "
                    "WHERE tenant_id = ? AND project_id = ? AND id = ?",
                    (self.tenant_id, project_id, change_set_id),
                )
                if not rows:
                    raise ChangeNotFound("变更提案不存在", code="change_set_not_found")
                cs = change_set_payload(rows[0])
                item_rows = db.query(
                    f"SELECT {CHANGE_ITEM_COLUMNS} FROM artifact_file_change "
                    "WHERE tenant_id = ? AND change_set_id = ? ORDER BY created_at ASC",
                    (self.tenant_id, change_set_id),
                )
                items = [change_item_payload(r) for r in item_rows]
                if file_ids:
                    wanted = list(dict.fromkeys(str(x) for x in file_ids))
                    selected = []
                    for fid in wanted:
                        item = next((i for i in items if i["file_id"] == fid), None)
                        if item is None:
                            raise ChangeNotFound(f"变更项不存在: {fid}", code="change_item_not_found")
                        if item["status"] not in OPEN_STATUSES:
                            raise ChangeConflict(
                                f"变更项状态不可拒绝: {item['status']}",
                                code="invalid_item_status", details={"file_id": fid},
                            )
                        selected.append(item)
                    single = len(selected) == 1
                else:
                    selected = [i for i in items if i["status"] in OPEN_STATUSES]
                    if not selected:
                        raise ChangeConflict("没有可拒绝的待审查变更项", code="no_open_items")
                    single = False
                now = now_iso()
                for item in selected:
                    cur = db.execute(
                        "UPDATE artifact_file_change SET status = 'rejected', updated_at = ? "
                        "WHERE tenant_id = ? AND id = ? AND status IN ('pending', 'conflict')",
                        (now, self.tenant_id, item["id"]),
                    )
                    if not cur or not cur.rowcount:
                        raise ChangeConflict("变更项状态已变化，拒绝失败", code="invalid_item_status")
                    marked.append(item["file_id"])
                if single:
                    insert_review(
                        db, tenant_id=self.tenant_id, project_id=project_id,
                        change_set_id=change_set_id, file_change_id=selected[0]["id"],
                        scope="file", actor_type=actor_type, actor=actor, action="reject",
                        reason_code="user_decision", comment=comment or "",
                    )
                else:
                    insert_review(
                        db, tenant_id=self.tenant_id, project_id=project_id,
                        change_set_id=change_set_id, file_change_id=None,
                        scope="change_set", actor_type=actor_type, actor=actor, action="reject",
                        reason_code="user_decision", comment=comment or "",
                    )
                recompute_change_set_status(db, tenant_id=self.tenant_id, change_set_id=change_set_id)
            service = change_service_for(self.db, tenant_id=self.tenant_id, store=self.store)
            change_set = service.get_change_set_detail(project_id, change_set_id)
            self._audit(
                "file_change_reject", project_id, actor,
                {
                    "change_set_id": change_set_id, "file_ids": marked,
                    "actor_type": actor_type, "reason_code": "user_decision",
                },
                employee_id=cs.get("employee_id"), session_id=cs.get("session_id"),
            )
            return {"detail": "ok", "change_set": change_set}
        finally:
            db.close()

    def hold(
        self, project_id: str, change_set_id: str, *, actor: str,
        actor_type: str = "user", comment: str = "",
        file_change_id: str | None = None,
    ) -> dict[str, Any]:
        db = self._new_db()
        try:
            with db.transaction():
                cs = self._load_cs(project_id, change_set_id)
                if file_change_id:
                    items = cs[1]
                    if not any(i["id"] == file_change_id or i["file_id"] == file_change_id for i in items):
                        raise ChangeNotFound("变更项不存在", code="change_item_not_found")
                insert_review(
                    db, tenant_id=self.tenant_id, project_id=project_id,
                    change_set_id=change_set_id,
                    file_change_id=file_change_id, scope=("file" if file_change_id else "change_set"),
                    actor_type=actor_type, actor=actor, action="hold",
                    reason_code="user_decision", comment=comment or "",
                )
            self._audit(
                "file_change_hold", project_id, actor,
                {"change_set_id": change_set_id, "file_change_id": file_change_id,
                 "actor_type": actor_type, "comment": comment or ""},
            )
            service = change_service_for(self.db, tenant_id=self.tenant_id, store=self.store)
            return {"detail": "ok", "change_set": service.get_change_set_detail(project_id, change_set_id)}
        finally:
            db.close()

    def supersede(
        self, project_id: str, change_set_id: str, *, actor: str,
        actor_type: str = "user", comment: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        record_id = None
        if idempotency_key:
            fp = idempotency.request_fingerprint(
                operation="supersede", tenant_id=self.tenant_id, project_id=project_id,
                change_set_id=change_set_id, params={"comment": comment or ""},
            )
            record_id = idempotency.begin(
                self.db, tenant_id=self.tenant_id, project_id=project_id,
                idempotency_key=idempotency_key, operation="supersede", fingerprint=fp,
                change_set_id=change_set_id,
            )
        try:
            db = self._new_db()
            try:
                with db.transaction():
                    cs, items = self._load_cs(project_id, change_set_id)
                    open_items = [i for i in items if i["status"] in OPEN_STATUSES]
                    now = now_iso()
                    for item in open_items:
                        db.execute(
                            "UPDATE artifact_file_change SET status = 'superseded', updated_at = ? "
                            "WHERE tenant_id = ? AND id = ? AND status IN ('pending', 'conflict')",
                            (now, self.tenant_id, item["id"]),
                        )
                    insert_review(
                        db, tenant_id=self.tenant_id, project_id=project_id,
                        change_set_id=change_set_id, file_change_id=None, scope="change_set",
                        actor_type=actor_type, actor=actor, action="supersede",
                        reason_code="user_decision", comment=comment or "",
                    )
                    recompute_change_set_status(db, tenant_id=self.tenant_id, change_set_id=change_set_id)
            except IdempotentReplay:
                raise
            except ChangeError as exc:
                if record_id:
                    idempotency.complete(self.db, record_id, status_code=exc.status_code, body=exc.payload())
                raise
            except Exception:
                if record_id:
                    idempotency.abort(self.db, record_id)
                raise
            finally:
                db.close()
            service = change_service_for(self.db, tenant_id=self.tenant_id, store=self.store)
            body = {"detail": "ok", "change_set": service.get_change_set_detail(project_id, change_set_id)}
            self._audit(
                "file_change_supersede", project_id, actor,
                {"change_set_id": change_set_id, "actor_type": actor_type, "comment": comment or ""},
            )
            if record_id:
                idempotency.complete(self.db, record_id, status_code=200, body=body)
            return body
        except IdempotentReplay:
            raise

    # ------------------------------------------------- user upload / delete
    def user_upload(
        self, project_id: str, rel_path: str, content: bytes, content_type: str,
        *, actor: str, actor_type: str = "user", comment: str = "",
    ) -> dict[str, Any]:
        if len(content) > 20 * 1024 * 1024:
            raise ChangeError("单个文件不能超过 20MB", status_code=400, code="file_too_large")
        project = self.store.get(project_id)
        if project is None:
            raise ChangeNotFound("项目不存在", code="project_not_found")
        self.store._baseline_if_needed(project_id)
        try:
            rel = self.store._safe_rel(rel_path)
        except ProjectError as exc:
            raise ChangeError(str(exc), status_code=400, code="invalid_path") from exc
        lease = self._acquire_write(project_id)
        try:
            by_id, by_path = self._live_maps(project_id)
            live = by_path.get(rel)
            total = sum(int(v["size"]) for v in by_id.values())
            old_size = int(live["size"]) if live else 0
            if total - old_size + len(content) > config.project_quota_bytes():
                raise ChangeError(
                    f"项目工作区已超过 {config.project_quota_bytes() // (1024 * 1024)}MB 配额",
                    status_code=400, code="quota_exceeded",
                )
            if not live and len(by_id) >= config.max_files():
                raise ChangeError(f"项目文件数超过上限 {config.max_files()}", status_code=400, code="max_files_exceeded")
            if live is None and len(by_id) + 1 > config.manifest_max_files():
                raise ChangeError(
                    f"项目修订清单将超过上限 {config.manifest_max_files()}",
                    status_code=400, code="manifest_limit_exceeded",
                )
            self.blobs.ensure_history_quota(project_id, self.db, self.tenant_id, len(content))
            digest, storage_rel = self.blobs.put(content)
            now = now_iso()
            if live:
                entry = {
                    "op": "modify", "file_id": live["file_id"], "old_path": rel,
                    "new_path": rel, "old_sha": live["sha256"],
                    "old_revision_no": live["revision_no"], "old_size": live["size"],
                    "old_content_type": live["content_type"], "new_sha": digest,
                    "new_blob_rel": storage_rel, "new_size": len(content),
                    "new_content_type": content_type, "new_revision_no": live["revision_no"] + 1,
                    "change_type": "modified", "source": "upload", "previous_path": None,
                }
            else:
                entry = {
                    "op": "add", "file_id": _new_id(), "old_path": None, "new_path": rel,
                    "old_sha": None, "old_revision_no": 0, "old_size": 0,
                    "old_content_type": "application/octet-stream", "new_sha": digest,
                    "new_blob_rel": storage_rel, "new_size": len(content),
                    "new_content_type": content_type, "new_revision_no": 1,
                    "change_type": "created", "source": "upload", "previous_path": None,
                }
            plan = {
                "op_scope": "upload", "project_id": project_id, "change_set_id": None,
                "actor": actor, "actor_type": actor_type, "comment": comment,
                "files": [entry],
            }

            def commit_fn(tx: Database, apply_id: str, _plan: dict[str, Any], _lease: Any) -> dict[str, Any]:
                if entry["op"] == "modify":
                    tx.execute(
                        "UPDATE project_file SET size = ?, sha256 = ?, content_type = ?, "
                        "revision_no = ?, updated_at = ? WHERE tenant_id = ? AND project_id = ? "
                        "AND file_id = ?",
                        (
                            len(content), digest, content_type, entry["new_revision_no"],
                            now, self.tenant_id, project_id, entry["file_id"],
                        ),
                    )
                else:
                    tx.execute(
                        "INSERT INTO project_file "
                        "(id, project_id, path, size, sha256, content_type, created_at, "
                        "tenant_id, file_id, revision_no, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            _new_id(), project_id, rel, len(content), digest, content_type,
                            now, self.tenant_id, entry["file_id"], 1, now,
                        ),
                    )
                tx.execute(
                    "INSERT INTO project_file_version "
                    "(id, tenant_id, project_id, file_id, revision_no, path, previous_path, "
                    "size, sha256, content_type, storage_rel, deleted, change_type, source, "
                    "legacy_unlinked, actor, summary, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        _new_id(), self.tenant_id, project_id, entry["file_id"],
                        entry["new_revision_no"], rel, None, len(content), digest,
                        content_type, storage_rel, 0, entry["change_type"], "upload",
                        0, actor, comment or "", now,
                    ),
                )
                marked = self._mark_invalidated_proposals(tx, project_id, exclude_item_ids=set())
                revision = create_project_revision(
                    tx, tenant_id=self.tenant_id, project_id=project_id,
                    source="upload", apply_id=apply_id, actor=actor,
                    summary=comment or f"上传 {rel}",
                )
                self._purge_kb_tx(tx, project_id, [{"old_path": rel, "new_path": rel}])
                return {
                    "project_revision_seq": revision["seq"],
                    "project_revision_id": revision["id"],
                    "file_id": entry["file_id"], "revision_no": entry["new_revision_no"],
                    "conflicts_marked": marked,
                }

            outcome = self._execute_apply(
                project_id, plan, scope="upload", change_set_id=None,
                lease=lease, commit_fn=commit_fn,
            )
            result = outcome["result"]
            return {
                "path": rel, "size": len(content), "sha256": digest,
                "content_type": content_type, "file_id": result.get("file_id"),
                "revision_no": result.get("revision_no"),
                "project_revision_seq": result.get("project_revision_seq"),
                "apply_id": outcome["apply_id"],
                "conflicts_marked": result.get("conflicts_marked") or [],
            }
        finally:
            lease.release()

    def user_delete(
        self, project_id: str, *, path: str | None = None, file_id: str | None = None,
        actor: str, actor_type: str = "user", comment: str = "",
    ) -> dict[str, Any]:
        project = self.store.get(project_id, include_archived=True)
        if project is None:
            raise ChangeNotFound("项目不存在", code="project_not_found")
        self.store._baseline_if_needed(project_id)
        lease = self._acquire_write(project_id)
        try:
            by_id, by_path = self._live_maps(project_id)
            live = None
            if file_id:
                live = by_id.get(file_id)
                if live is None:
                    raise ChangeNotFound("文件不存在", code="file_not_found")
                if path:
                    try:
                        rel_input = self.store._safe_rel(path)
                    except ProjectError as exc:
                        raise ChangeError(str(exc), status_code=400, code="invalid_path") from exc
                    if rel_input != live["path"]:
                        raise ChangeConflict("file_id 与路径不匹配", code="path_mismatch")
            elif path:
                try:
                    rel_input = self.store._safe_rel(path)
                except ProjectError as exc:
                    raise ChangeError(str(exc), status_code=400, code="invalid_path") from exc
                live = by_path.get(rel_input)
                if live is None:
                    raise ChangeNotFound("文件不存在", code="file_not_found")
            else:
                raise ChangeError("必须提供 path 或 file_id", status_code=400, code="invalid_args")
            rel = live["path"]
            entry = {
                "op": "delete", "file_id": live["file_id"], "old_path": rel,
                "new_path": None, "old_sha": live["sha256"],
                "old_revision_no": live["revision_no"], "old_size": live["size"],
                "old_content_type": live["content_type"], "new_sha": None,
                "new_blob_rel": None, "new_size": None, "new_content_type": None,
                "new_revision_no": live["revision_no"] + 1,
                "change_type": "deleted", "source": "upload", "previous_path": None,
            }
            plan = {
                "op_scope": "delete", "project_id": project_id, "change_set_id": None,
                "actor": actor, "actor_type": actor_type, "comment": comment,
                "files": [entry],
            }
            now = now_iso()

            def commit_fn(tx: Database, apply_id: str, _plan: dict[str, Any], _lease: Any) -> dict[str, Any]:
                cur = tx.execute(
                    "DELETE FROM project_file WHERE tenant_id = ? AND project_id = ? AND file_id = ?",
                    (self.tenant_id, project_id, entry["file_id"]),
                )
                if not cur or not cur.rowcount:
                    raise ChangeConflict("基础版本已变化，删除被拒绝", code="base_version_conflict")
                old_blob_rel = entry.get("old_blob_rel") or blob_rel(str(entry["old_sha"]))
                tx.execute(
                    "INSERT INTO project_file_version "
                    "(id, tenant_id, project_id, file_id, revision_no, path, previous_path, "
                    "size, sha256, content_type, storage_rel, deleted, change_type, source, "
                    "legacy_unlinked, actor, summary, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        _new_id(), self.tenant_id, project_id, entry["file_id"],
                        entry["new_revision_no"], rel, None, int(entry.get("old_size") or 0),
                        entry["old_sha"], entry.get("old_content_type") or "application/octet-stream",
                        old_blob_rel, 1, "deleted", "upload", 0, actor, comment or "", now,
                    ),
                )
                marked = self._mark_invalidated_proposals(tx, project_id, exclude_item_ids=set())
                revision = create_project_revision(
                    tx, tenant_id=self.tenant_id, project_id=project_id,
                    source="delete", apply_id=apply_id, actor=actor,
                    summary=comment or f"删除 {rel}",
                )
                self._purge_kb_tx(tx, project_id, [{"old_path": rel}])
                return {
                    "project_revision_seq": revision["seq"],
                    "project_revision_id": revision["id"],
                    "file_id": entry["file_id"], "revision_no": entry["new_revision_no"],
                    "conflicts_marked": marked,
                }

            outcome = self._execute_apply(
                project_id, plan, scope="delete", change_set_id=None,
                lease=lease, commit_fn=commit_fn,
            )
            result = outcome["result"]
            return {
                "path": rel, "file_id": entry["file_id"],
                "revision_no": entry["new_revision_no"],
                "project_revision_seq": result.get("project_revision_seq"),
                "apply_id": outcome["apply_id"],
                "conflicts_marked": result.get("conflicts_marked") or [],
            }
        finally:
            lease.release()

    # ------------------------------------------------------- rollback/restore
    def rollback_preview(
        self, project_id: str, *, file_id: str | None = None, version_id: str | None = None,
    ) -> dict[str, Any]:
        if not file_id or not version_id:
            raise ChangeError("必须提供 file_id 与 version_id", status_code=400, code="invalid_args")
        self.store._baseline_if_needed(project_id)
        rows = self.db.query(
            "SELECT id, file_id, revision_no, path, size, sha256, content_type, deleted, "
            "change_type, legacy_unlinked, storage_rel FROM project_file_version "
            "WHERE tenant_id = ? AND project_id = ? AND id = ?",
            (self.tenant_id, project_id, version_id),
        )
        if not rows:
            raise ChangeNotFound("版本不存在", code="version_not_found")
        r = rows[0]
        if str(r[1] or "") != file_id or int(r[9] or 0):
            raise ChangeNotFound("版本不属于该文件身份", code="version_not_found")
        target = {
            "version_id": str(r[0]), "revision_no": int(r[2]) if r[2] is not None else None,
            "path": r[3], "size": int(r[4] or 0), "sha256": r[5],
            "content_type": r[6], "deleted": bool(r[7]), "change_type": r[8],
        }
        by_id, _ = self._live_maps(project_id)
        live = by_id.get(file_id)
        max_rows = self.db.query(
            "SELECT COALESCE(MAX(revision_no), 0) FROM project_file_version "
            "WHERE tenant_id = ? AND project_id = ? AND file_id = ?",
            (self.tenant_id, project_id, file_id),
        )
        max_rev = int(max_rows[0][0] or 0) if max_rows else 0
        return {
            "file_id": file_id,
            "is_deleted": live is None,
            "current": {
                "path": live["path"], "revision_no": live["revision_no"],
                "sha256": live["sha256"], "size": live["size"],
            } if live else {
                "path": None, "revision_no": max_rev, "sha256": None, "size": 0,
            },
            "target": target,
            "action": "restore_deleted" if live is None else "overwrite",
            "expected_revision_no": live["revision_no"] if live else max_rev,
            "summary": (
                f"将把 {live['path'] if live else target['path']} 恢复为 V{target['revision_no']}"
                f"（{target['sha256'][:12]}…）"
            ),
        }

    def rollback_file(
        self, project_id: str, *, file_id: str, version_id: str, confirm: bool,
        expected_revision_no: int, actor: str, actor_type: str = "user",
        comment: str = "", idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        if not confirm:
            raise ChangeError("回退需要 confirm=true 二次确认", status_code=400, code="confirm_required")
        record_id = None
        if idempotency_key:
            fp = idempotency.request_fingerprint(
                operation="rollback", tenant_id=self.tenant_id, project_id=project_id,
                params={
                    "file_id": file_id, "version_id": version_id,
                    "expected_revision_no": int(expected_revision_no),
                    "comment": comment or "",
                },
            )
            record_id = idempotency.begin(
                self.db, tenant_id=self.tenant_id, project_id=project_id,
                idempotency_key=idempotency_key, operation="rollback", fingerprint=fp,
            )
        try:
            body = self._rollback_impl(
                project_id, file_id=file_id, version_id=version_id,
                expected_revision_no=int(expected_revision_no), actor=actor,
                actor_type=actor_type, comment=comment,
            )
        except IdempotentReplay:
            raise
        except ChangeError as exc:
            if record_id:
                idempotency.complete(self.db, record_id, status_code=exc.status_code, body=exc.payload())
            raise
        except Exception:
            if record_id:
                idempotency.abort(self.db, record_id)
            raise
        if record_id:
            idempotency.complete(self.db, record_id, status_code=200, body=body, apply_id=body.get("apply_id"))
        return body

    def _rollback_impl(
        self, project_id: str, *, file_id: str, version_id: str,
        expected_revision_no: int, actor: str, actor_type: str, comment: str,
    ) -> dict[str, Any]:
        project = self.store.get(project_id, include_archived=True)
        if project is None:
            raise ChangeNotFound("项目不存在", code="project_not_found")
        self.store._baseline_if_needed(project_id)
        lease = self._acquire_write(project_id)
        try:
            rows = self.db.query(
                "SELECT id, file_id, revision_no, path, size, sha256, content_type, deleted, "
                "change_type, legacy_unlinked, storage_rel FROM project_file_version "
                "WHERE tenant_id = ? AND project_id = ? AND id = ?",
                (self.tenant_id, project_id, version_id),
            )
            if not rows:
                raise ChangeNotFound("版本不存在", code="version_not_found")
            r = rows[0]
            if str(r[1] or "") != file_id or int(r[9] or 0):
                raise ChangeNotFound("版本不属于该文件身份", code="version_not_found")
            target_path = str(r[3])
            target_sha = str(r[5])
            target_size = int(r[4] or 0)
            target_ctype = str(r[6] or "application/octet-stream")
            target_rel = str(r[10] or blob_rel(target_sha))
            if not self.blobs.exists(target_rel):
                raise ChangeError("目标版本内容不存在", status_code=400, code="version_blob_missing")
            target_bytes = self.blobs.read(target_rel)
            if _sha_bytes(target_bytes) != target_sha:
                raise ChangeError("目标版本内容哈希不符", status_code=500, code="version_blob_corrupt")
            by_id, by_path = self._live_maps(project_id)
            live = by_id.get(file_id)
            max_rows = self.db.query(
                "SELECT COALESCE(MAX(revision_no), 0) FROM project_file_version "
                "WHERE tenant_id = ? AND project_id = ? AND file_id = ?",
                (self.tenant_id, project_id, file_id),
            )
            max_rev = int(max_rows[0][0] or 0) if max_rows else 0
            current_rev = live["revision_no"] if live else max_rev
            if current_rev != expected_revision_no:
                raise ChangeConflict(
                    "文件版本已变化，请重新预览后再回退",
                    code="stale_revision",
                    details={
                        "current_revision_no": current_rev,
                        "expected_revision_no": expected_revision_no,
                    },
                )
            if live:
                path = live["path"]
                entry = {
                    "op": "modify", "file_id": file_id, "old_path": path, "new_path": path,
                    "old_sha": live["sha256"], "old_revision_no": live["revision_no"],
                    "old_size": live["size"], "old_content_type": live["content_type"],
                    "new_sha": target_sha, "new_blob_rel": target_rel,
                    "new_size": target_size, "new_content_type": target_ctype,
                    "new_revision_no": live["revision_no"] + 1,
                    "change_type": "restored", "source": "file_rollback", "previous_path": None,
                }
            else:
                if target_path in by_path and by_path[target_path]["file_id"] != file_id:
                    raise ChangeConflict(
                        "目标路径已被其他文件占用，无法恢复已删除文件",
                        code="path_conflict", details={"path": target_path},
                    )
                entry = {
                    "op": "add", "file_id": file_id, "old_path": None, "new_path": target_path,
                    "old_sha": None, "old_revision_no": 0, "old_size": 0,
                    "old_content_type": "application/octet-stream", "new_sha": target_sha,
                    "new_blob_rel": target_rel, "new_size": target_size,
                    "new_content_type": target_ctype, "new_revision_no": max_rev + 1,
                    "change_type": "restored", "source": "file_rollback", "previous_path": None,
                }
            plan = {
                "op_scope": "file_rollback", "project_id": project_id, "change_set_id": None,
                "actor": actor, "actor_type": actor_type, "comment": comment,
                "files": [entry],
            }
            now = now_iso()

            def commit_fn(tx: Database, apply_id: str, _plan: dict[str, Any], _lease: Any) -> dict[str, Any]:
                if entry["op"] == "modify":
                    tx.execute(
                        "UPDATE project_file SET size = ?, sha256 = ?, content_type = ?, "
                        "revision_no = ?, updated_at = ? WHERE tenant_id = ? AND project_id = ? "
                        "AND file_id = ?",
                        (
                            target_size, target_sha, target_ctype, entry["new_revision_no"],
                            now, self.tenant_id, project_id, file_id,
                        ),
                    )
                else:
                    tx.execute(
                        "INSERT INTO project_file "
                        "(id, project_id, path, size, sha256, content_type, created_at, "
                        "tenant_id, file_id, revision_no, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            _new_id(), project_id, target_path, target_size, target_sha,
                            target_ctype, now, self.tenant_id, file_id,
                            entry["new_revision_no"], now,
                        ),
                    )
                tx.execute(
                    "INSERT INTO project_file_version "
                    "(id, tenant_id, project_id, file_id, revision_no, path, previous_path, "
                    "size, sha256, content_type, storage_rel, deleted, change_type, source, "
                    "legacy_unlinked, actor, summary, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        _new_id(), self.tenant_id, project_id, file_id,
                        entry["new_revision_no"], entry["new_path"], None,
                        target_size, target_sha, target_ctype, target_rel, 0,
                        "restored", "file_rollback", 0, actor, comment or "", now,
                    ),
                )
                insert_review(
                    tx, tenant_id=self.tenant_id, project_id=project_id,
                    change_set_id="", file_change_id=None, scope="project",
                    actor_type=actor_type, actor=actor, action="restore",
                    reason_code="version_rollback", comment=comment or "",
                )
                marked = self._mark_invalidated_proposals(tx, project_id, exclude_item_ids=set())
                revision = create_project_revision(
                    tx, tenant_id=self.tenant_id, project_id=project_id,
                    source="file_rollback", apply_id=apply_id, actor=actor,
                    summary=comment or f"回退 {entry['new_path']} 到 V{r[2]}",
                )
                self._purge_kb_tx(tx, project_id, [{"old_path": entry.get("old_path"), "new_path": entry["new_path"]}])
                return {
                    "project_revision_seq": revision["seq"],
                    "project_revision_id": revision["id"],
                    "applied_file_ids": [file_id],
                    "conflicts_marked": marked,
                    "actor_type": actor_type,
                }

            outcome = self._execute_apply(
                project_id, plan, scope="file_rollback", change_set_id=None,
                lease=lease, commit_fn=commit_fn,
            )
            result = outcome["result"]
            body = {
                "detail": "ok",
                "file_id": file_id,
                "revision_no": entry["new_revision_no"],
                "project_revision_seq": result.get("project_revision_seq"),
                "apply_id": outcome["apply_id"],
                "applied_file_ids": [file_id],
            }
            self._audit(
                "file_version_rollback", project_id, actor,
                {
                    "file_id": file_id, "version_id": version_id,
                    "path": entry["new_path"], "actor_type": actor_type,
                    "reason_code": "version_rollback", "apply_id": outcome["apply_id"],
                    "project_revision_seq": result.get("project_revision_seq"),
                },
            )
            return body
        finally:
            lease.release()

    def _restore_actions(
        self, project_id: str, target_items: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        by_id, by_path = self._live_maps(project_id)
        actions: list[dict[str, Any]] = []
        target_by_path = {item["path"]: item for item in target_items}
        target_file_ids = {item["file_id"] for item in target_items}
        for path in sorted(target_by_path):
            target = target_by_path[path]
            live_path = by_path.get(path)
            live_same = by_id.get(target["file_id"])
            if live_path is None:
                action = "add"
            elif (
                live_path["file_id"] == target["file_id"]
                and live_path["sha256"] == target["sha256"]
                and live_path["path"] == path
            ):
                action = "unchanged"
            else:
                action = "overwrite"
            actions.append({
                "action": action, "path": path,
                "file_id": target["file_id"], "sha256": target["sha256"],
                "size": int(target.get("size") or 0),
                "file_revision_no": int(target.get("file_revision_no") or 0),
                "current_file_id": live_path["file_id"] if live_path else None,
                "current_sha256": live_path["sha256"] if live_path else None,
                "_live_same": bool(live_same),
            })
        for path in sorted(by_path):
            if path not in target_by_path:
                live = by_path[path]
                actions.append({
                    "action": "delete", "path": path, "file_id": live["file_id"],
                    "sha256": live["sha256"], "size": int(live["size"]),
                    "file_revision_no": int(live["revision_no"]),
                    "current_file_id": live["file_id"],
                    "current_sha256": live["sha256"],
                })
        actions.sort(key=lambda x: (x["path"], x["action"]))
        return actions

    def _restore_blockers(
        self, project_id: str, target_items: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """校验目标修订引用的文件版本是否仍可用（已手动删除或到期清理的版本不可恢复）。"""
        blockers: list[dict[str, Any]] = []
        for item in target_items:
            file_id = str(item.get("file_id") or "")
            rev_no = item.get("file_revision_no")
            if not file_id or not rev_no:
                continue
            if item.get("cleaned"):
                blockers.append({
                    "path": item.get("path"), "file_id": file_id,
                    "file_revision_no": int(rev_no),
                    "reason": "cleaned", "message": "版本文件已被清理",
                })
                continue
            if item.get("version_id"):
                continue
            # version_id 为空：确认该文件存在版本链（说明对应修订号版本已被删除），
            # 若文件完全没有版本记录（兼容早期无版本元数据资料）则不阻断。
            rows = self.db.query(
                "SELECT 1 FROM project_file_version "
                "WHERE tenant_id = ? AND project_id = ? AND file_id = ? LIMIT 1",
                (self.tenant_id, project_id, file_id),
            )
            if rows:
                blockers.append({
                    "path": item.get("path"), "file_id": file_id,
                    "file_revision_no": int(rev_no),
                    "reason": "deleted", "message": "版本已删除",
                })
        return blockers

    def _restore_actions_with_blockers(
        self, project_id: str, target_items: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        blockers = self._restore_blockers(project_id, target_items)
        blocked_ids = {str(b.get("file_id") or "") for b in blockers}
        blocked_paths = {str(b.get("path") or "") for b in blockers}
        usable_items = [
            item for item in target_items
            if str(item.get("file_id") or "") not in blocked_ids
        ]
        actions = self._restore_actions(project_id, usable_items)
        if blockers:
            # 跳过不可用版本的文件：不能因为它不在可用清单里就生成删除动作
            actions = [
                action for action in actions
                if not (
                    action.get("action") == "delete"
                    and (
                        str(action.get("file_id") or "") in blocked_ids
                        or str(action.get("path") or "") in blocked_paths
                    )
                )
            ]
        return actions, blockers, usable_items

    def restore_preview(
        self, project_id: str, revision_id: str, *,
        sample: int = 5,
    ) -> dict[str, Any]:
        project = self.store.get(project_id, include_archived=True)
        if project is None:
            raise ChangeNotFound("项目不存在", code="project_not_found")
        self.store._baseline_if_needed(project_id)
        target = get_revision(self.db, self.tenant_id, project_id, revision_id)
        if target is None:
            raise ChangeNotFound("修订不存在", code="revision_not_found")
        current = latest_revision(self.db, self.tenant_id, project_id)
        target_items = revision_items_all(self.db, self.tenant_id, project_id, revision_id)
        actions, blockers, usable_items = self._restore_actions_with_blockers(
            project_id, target_items,
        )
        counts = {"add": 0, "overwrite": 0, "delete": 0, "unchanged": 0}
        samples: dict[str, list[dict[str, Any]]] = {}
        for action in actions:
            key = action["action"]
            counts[key] = counts.get(key, 0) + 1
            bucket = samples.setdefault(key, [])
            if len(bucket) < sample:
                bucket.append({k: v for k, v in action.items() if not k.startswith("_")})
        return {
            "project_id": project_id,
            "current_project_revision_seq": int(current["seq"]) if current else None,
            "current_revision": current,
            "target_revision": target,
            "counts": counts,
            "samples": samples,
            "blocked": blockers,
            "can_restore": len(blockers) == 0,
            "usable_files": len(usable_items),
            "expected_project_revision_seq": int(current["seq"]) if current else 0,
        }

    def restore_preview_items(
        self, project_id: str, revision_id: str, *, action: str | None = None,
        limit: int = 50, cursor: str | None = None,
    ) -> dict[str, Any]:
        target = get_revision(self.db, self.tenant_id, project_id, revision_id)
        if target is None:
            raise ChangeNotFound("修订不存在", code="revision_not_found")
        target_items = revision_items_all(self.db, self.tenant_id, project_id, revision_id)
        actions, _blockers, _usable = self._restore_actions_with_blockers(
            project_id, target_items,
        )
        if action:
            actions = [a for a in actions if a["action"] == action]
        actions.sort(key=lambda x: x["path"])
        if cursor:
            actions = [a for a in actions if a["path"] > cursor]
        limit = max(1, min(int(limit), 200))
        page = actions[:limit]
        has_more = len(actions) > limit
        items = [{k: v for k, v in a.items() if not k.startswith("_")} for a in page]
        return {
            "items": items,
            "total": len(actions),
            "next_cursor": items[-1]["path"] if has_more and items else None,
            "has_more": has_more,
        }

    def restore_revision(
        self, project_id: str, revision_id: str, *, confirm: bool,
        expected_project_revision_seq: int, actor: str, actor_type: str = "user",
        comment: str = "", idempotency_key: str | None = None,
        allow_partial: bool = False,
    ) -> dict[str, Any]:
        if not confirm:
            raise ChangeError("恢复修订需要 confirm=true 二次确认", status_code=400, code="confirm_required")
        record_id = None
        if idempotency_key:
            fp = idempotency.request_fingerprint(
                operation="restore", tenant_id=self.tenant_id, project_id=project_id,
                params={
                    "revision_id": revision_id,
                    "expected_project_revision_seq": int(expected_project_revision_seq),
                    "comment": comment or "",
                },
            )
            record_id = idempotency.begin(
                self.db, tenant_id=self.tenant_id, project_id=project_id,
                idempotency_key=idempotency_key, operation="restore", fingerprint=fp,
            )
        try:
            body = self._restore_impl(
                project_id, revision_id, expected_project_revision_seq=int(expected_project_revision_seq),
                actor=actor, actor_type=actor_type, comment=comment,
                allow_partial=allow_partial,
            )
        except IdempotentReplay:
            raise
        except ChangeError as exc:
            if record_id:
                idempotency.complete(self.db, record_id, status_code=exc.status_code, body=exc.payload())
            raise
        except Exception:
            if record_id:
                idempotency.abort(self.db, record_id)
            raise
        if record_id:
            idempotency.complete(self.db, record_id, status_code=200, body=body, apply_id=body.get("apply_id"))
        return body

    def _restore_impl(
        self, project_id: str, revision_id: str, *, expected_project_revision_seq: int,
        actor: str, actor_type: str, comment: str, allow_partial: bool = False,
    ) -> dict[str, Any]:
        project = self.store.get(project_id, include_archived=True)
        if project is None:
            raise ChangeNotFound("项目不存在", code="project_not_found")
        self.store._baseline_if_needed(project_id)
        lease = self._acquire_write(project_id)
        try:
            target = get_revision(self.db, self.tenant_id, project_id, revision_id)
            if target is None:
                raise ChangeNotFound("修订不存在", code="revision_not_found")
            current = latest_revision(self.db, self.tenant_id, project_id)
            current_seq = int(current["seq"]) if current else 0
            if current_seq != expected_project_revision_seq:
                raise ChangeConflict(
                    "项目修订已变化，请重新预览后再恢复",
                    code="stale_revision",
                    details={
                        "current_project_revision_seq": current_seq,
                        "expected_project_revision_seq": expected_project_revision_seq,
                    },
                )
            target_items = revision_items_all(self.db, self.tenant_id, project_id, revision_id)
            if len(target_items) > config.manifest_max_files():
                raise ChangeError("目标修订清单超过上限", status_code=400, code="manifest_limit_exceeded")
            blockers = self._restore_blockers(project_id, target_items)
            blocked_ids = {str(b.get("file_id") or "") for b in blockers}
            blocked_paths = {str(b.get("path") or "") for b in blockers}
            usable_items = [
                item for item in target_items
                if str(item.get("file_id") or "") not in blocked_ids
            ]
            if blockers and not allow_partial:
                summary = "；".join(
                    f"{b['path']} V{b['file_revision_no']}（{b['message']}）" for b in blockers[:5]
                )
                if len(blockers) > 5:
                    summary += f" 等 {len(blockers)} 项"
                raise ChangeError(
                    f"目标修订引用的版本已不可用，无法恢复：{summary}",
                    status_code=409,
                    code="revision_version_unavailable",
                    details={"blocked": blockers},
                )
            if blockers and not usable_items:
                summary = "；".join(
                    f"{b['path']} V{b['file_revision_no']}（{b['message']}）" for b in blockers[:5]
                )
                raise ChangeError(
                    f"目标修订引用的版本全部不可用，无法恢复：{summary}",
                    status_code=409,
                    code="revision_version_unavailable",
                    details={"blocked": blockers},
                )
            by_id, by_path = self._live_maps(project_id)
            entries: list[dict[str, Any]] = []
            matched_live_ids: set[str] = set()
            final_paths: set[str] = set()
            for item in usable_items:
                final_paths.add(item["path"])
                live_same = by_id.get(item["file_id"])
                if live_same:
                    matched_live_ids.add(live_same["file_id"])
                    if live_same["path"] == item["path"] and live_same["sha256"] == item["sha256"]:
                        continue
                    storage_rel = item.get("storage_rel") or blob_rel(item["sha256"])
                    if not self.blobs.exists(storage_rel):
                        raise ChangeError(
                            f"目标修订内容 Blob 缺失: {item['path']}",
                            status_code=400, code="blob_missing",
                        )
                    op = "rename" if live_same["path"] != item["path"] else "modify"
                    entries.append({
                        "op": op, "file_id": item["file_id"],
                        "old_path": live_same["path"], "new_path": item["path"],
                        "old_sha": live_same["sha256"],
                        "old_revision_no": live_same["revision_no"],
                        "old_size": live_same["size"], "old_content_type": live_same["content_type"],
                        "new_sha": item["sha256"], "new_blob_rel": storage_rel,
                        "new_size": int(item.get("size") or 0),
                        "new_content_type": item.get("content_type") or "application/octet-stream",
                        "new_revision_no": live_same["revision_no"] + 1,
                        "change_type": "restored", "source": "project_restore",
                        "previous_path": live_same["path"] if op == "rename" else None,
                    })
                else:
                    storage_rel = item.get("storage_rel") or blob_rel(item["sha256"])
                    if not self.blobs.exists(storage_rel):
                        raise ChangeError(
                            f"目标修订内容 Blob 缺失: {item['path']}",
                            status_code=400, code="blob_missing",
                        )
                    max_rows = self.db.query(
                        "SELECT COALESCE(MAX(revision_no), 0) FROM project_file_version "
                        "WHERE tenant_id = ? AND project_id = ? AND file_id = ?",
                        (self.tenant_id, project_id, item["file_id"]),
                    )
                    max_rev = int(max_rows[0][0] or 0) if max_rows else 0
                    entries.append({
                        "op": "add", "file_id": item["file_id"],
                        "old_path": None, "new_path": item["path"],
                        "old_sha": None, "old_revision_no": 0, "old_size": 0,
                        "old_content_type": "application/octet-stream",
                        "new_sha": item["sha256"], "new_blob_rel": storage_rel,
                        "new_size": int(item.get("size") or 0),
                        "new_content_type": item.get("content_type") or "application/octet-stream",
                        "new_revision_no": max_rev + 1,
                        "change_type": "restored", "source": "project_restore",
                        "previous_path": None,
                    })
            # 当前存在但目标清单没有的存活文件：删除墓碑
            for live in by_id.values():
                if live["file_id"] in matched_live_ids:
                    # 同 file_id 已由 modify/rename 或 unchanged 覆盖（unchanged 已在 by_path）
                    continue
                if blockers and (
                    str(live.get("file_id") or "") in blocked_ids
                    or str(live.get("path") or "") in blocked_paths
                ):
                    # 部分恢复：目标修订中版本不可用的文件保持当前内容，不删除
                    continue
                if live["path"] in final_paths and live["file_id"] not in {
                    e["file_id"] for e in entries
                } and live["path"] in {
                    p for p in final_paths
                }:
                    # 目标路径被另一个 file_id 占用：删除当前占用者
                    pass
                entries.append({
                    "op": "delete", "file_id": live["file_id"],
                    "old_path": live["path"], "new_path": None,
                    "old_sha": live["sha256"], "old_revision_no": live["revision_no"],
                    "old_size": live["size"], "old_content_type": live["content_type"],
                    "new_sha": None, "new_blob_rel": None, "new_size": None,
                    "new_content_type": None, "new_revision_no": live["revision_no"] + 1,
                    "change_type": "deleted", "source": "project_restore",
                    "previous_path": None,
                })
            if not entries:
                skipped_note = f"（跳过 {len(blockers)} 个不可用版本的文件）" if blockers else ""
                return {
                    "detail": f"当前项目内容已与目标修订一致，无需恢复{skipped_note}",
                    "noop": True,
                    "parent_revision_id": revision_id,
                    "project_revision_seq": current_seq,
                    "apply_id": None,
                    "applied_file_ids": [],
                    "conflicts_marked": [],
                    "partial": bool(blockers),
                    "skipped": blockers,
                }
            # 校验配额/文件数
            final_total = sum(
                int(item.get("size") or 0) for item in target_items
            )
            if final_total > config.project_quota_bytes():
                raise ChangeError("目标修订超出项目配额", status_code=400, code="quota_exceeded")
            if len(target_items) > config.max_files():
                raise ChangeError("目标修订文件数超过上限", status_code=400, code="max_files_exceeded")
            plan = {
                "op_scope": "project_restore", "project_id": project_id,
                "change_set_id": None, "parent_revision_id": revision_id,
                "actor": actor, "actor_type": actor_type, "comment": comment,
                "files": entries,
            }
            now = now_iso()

            def commit_fn(tx: Database, apply_id: str, _plan: dict[str, Any], _lease: Any) -> dict[str, Any]:
                applied_ids: list[str] = []
                for entry in entries:
                    if entry["op"] == "delete":
                        tx.execute(
                            "DELETE FROM project_file WHERE tenant_id = ? AND project_id = ? AND file_id = ?",
                            (self.tenant_id, project_id, entry["file_id"]),
                        )
                for entry in entries:
                    if entry["op"] != "rename":
                        continue
                    tx.execute(
                        "UPDATE project_file SET path = ?, revision_no = ?, updated_at = ? "
                        "WHERE tenant_id = ? AND project_id = ? AND file_id = ?",
                        (
                            f"__rename_tmp__/{entry['file_id']}/{_new_id()}",
                            int(entry["new_revision_no"]), now, self.tenant_id,
                            project_id, entry["file_id"],
                        ),
                    )
                for entry in entries:
                    file_id = entry["file_id"]
                    new_rev = int(entry["new_revision_no"])
                    if entry["op"] == "add":
                        tx.execute(
                            "INSERT INTO project_file "
                            "(id, project_id, path, size, sha256, content_type, created_at, "
                            "tenant_id, file_id, revision_no, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                _new_id(), project_id, entry["new_path"],
                                int(entry.get("new_size") or 0), entry["new_sha"],
                                entry.get("new_content_type") or "application/octet-stream",
                                now, self.tenant_id, file_id, new_rev, now,
                            ),
                        )
                    elif entry["op"] == "modify":
                        tx.execute(
                            "UPDATE project_file SET path = ?, size = ?, sha256 = ?, "
                            "content_type = ?, revision_no = ?, updated_at = ? "
                            "WHERE tenant_id = ? AND project_id = ? AND file_id = ?",
                            (
                                entry["new_path"], int(entry.get("new_size") or 0),
                                entry["new_sha"], entry.get("new_content_type") or "application/octet-stream",
                                new_rev, now, self.tenant_id, project_id, file_id,
                            ),
                        )
                    elif entry["op"] == "rename":
                        tx.execute(
                            "UPDATE project_file SET path = ?, size = ?, sha256 = ?, "
                            "content_type = ?, updated_at = ? "
                            "WHERE tenant_id = ? AND project_id = ? AND file_id = ?",
                            (
                                entry["new_path"], int(entry.get("new_size") or 0),
                                entry["new_sha"], entry.get("new_content_type") or "application/octet-stream",
                                now, self.tenant_id, project_id, file_id,
                            ),
                        )
                for entry in entries:
                    file_id = entry["file_id"]
                    ct = entry["change_type"]
                    new_rev = int(entry["new_revision_no"])
                    storage_rel = (
                        entry.get("new_blob_rel") if ct != "deleted"
                        else (entry.get("old_blob_rel") or blob_rel(str(entry.get("old_sha") or "")))
                    )
                    tx.execute(
                        "INSERT INTO project_file_version "
                        "(id, tenant_id, project_id, file_id, revision_no, path, previous_path, "
                        "size, sha256, content_type, storage_rel, deleted, change_type, source, "
                        "legacy_unlinked, actor, summary, created_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            _new_id(), self.tenant_id, project_id, file_id, new_rev,
                            entry["old_path"] if ct == "deleted" else entry["new_path"],
                            entry.get("previous_path"),
                            int(entry.get("old_size") or 0) if ct == "deleted"
                            else int(entry.get("new_size") or 0),
                            entry.get("old_sha") if ct == "deleted" else entry.get("new_sha"),
                            entry.get("old_content_type") if ct == "deleted"
                            else entry.get("new_content_type") or "application/octet-stream",
                            storage_rel, 1 if ct == "deleted" else 0,
                            "restored" if ct != "deleted" else "deleted",
                            "project_restore", 0, actor, comment or "", now,
                        ),
                    )
                    applied_ids.append(file_id)
                insert_review(
                    tx, tenant_id=self.tenant_id, project_id=project_id,
                    change_set_id="", file_change_id=None, scope="project",
                    actor_type=actor_type, actor=actor, action="restore",
                    reason_code="project_restore", comment=comment or "",
                )
                marked = self._mark_invalidated_proposals(tx, project_id, exclude_item_ids=set())
                revision = create_project_revision(
                    tx, tenant_id=self.tenant_id, project_id=project_id,
                    source="project_restore", apply_id=apply_id, actor=actor,
                    summary=comment or f"恢复修订 #{target['seq']}",
                    parent_revision_id=revision_id,
                )
                self._purge_kb_tx(tx, project_id, entries)
                return {
                    "project_revision_seq": revision["seq"],
                    "project_revision_id": revision["id"],
                    "applied_file_ids": applied_ids,
                    "conflicts_marked": marked,
                    "actor_type": actor_type,
                }

            outcome = self._execute_apply(
                project_id, plan, scope="project_restore", change_set_id=None,
                lease=lease, commit_fn=commit_fn,
            )
            result = outcome["result"]
            body = {
                "detail": "ok",
                "parent_revision_id": revision_id,
                "project_revision_seq": result.get("project_revision_seq"),
                "apply_id": outcome["apply_id"],
                "applied_file_ids": result.get("applied_file_ids") or [],
                "conflicts_marked": result.get("conflicts_marked") or [],
                "partial": bool(blockers),
                "skipped": blockers,
            }
            self._audit(
                "project_revision_restore", project_id, actor,
                {
                    "target_revision_id": revision_id, "target_seq": target["seq"],
                    "project_revision_seq": result.get("project_revision_seq"),
                    "actor_type": actor_type, "reason_code": "project_restore",
                    "apply_id": outcome["apply_id"],
                    "partial": bool(blockers), "skipped": blockers,
                },
            )
            return body
        finally:
            lease.release()


# --------------------------------------------------------------- 模块入口
def ensure_file_service_ready(db: Database, project_id: str, *, tenant_id: str | None = None) -> None:
    """读入口前置保障：存在未终结 Apply 且当前无有效租约时先恢复，避免读到半新半旧状态。"""
    tenant = resolve_tenant_id(tenant_id, db)
    try:
        rows = db.query(
            "SELECT 1 FROM artifact_apply_log WHERE tenant_id = ? AND project_id = ? "
            "AND (apply_status IN ('prepared', 'applying', 'applied') "
            "OR recovery_state IN ('pending', 'in_progress')) LIMIT 1",
            (tenant, project_id),
        )
    except Exception:  # noqa: BLE001 - 旧库未迁移
        return
    if not rows:
        return
    lock = ProjectLock(db, tenant_id=tenant)
    # 有活跃租约（其它实例正在应用/恢复）时由读锁等待机制处理，不并发恢复
    if lock.has_active_lease(project_id):
        return
    engine = ApplyEngine(db, tenant_id=tenant)
    result = engine.recover_project(project_id, wait_seconds=0.0)
    if result.get("skipped"):
        raise ProjectLockBusy("项目文件正在应用/恢复变更，请稍后重试")


def recover_all_pending(tenant_id: str | None = None) -> dict[str, Any]:
    """启动/维护扫描：恢复所有未终结 Apply 并重试清理（可安全重复执行）。"""
    probe_tenant = tenant_id or "default"
    probe = Database(tenant_id=probe_tenant)
    try:
        rows = probe.query(
            "SELECT DISTINCT tenant_id, project_id FROM artifact_apply_log "
            "WHERE apply_status IN ('prepared','applying','applied') "
            "OR recovery_state IN ('pending','in_progress') "
            "OR (cleanup_status IN ('pending','cleaning','failed') "
            "AND apply_status IN ('committed','aborted','recovered'))"
        )
    except Exception:  # noqa: BLE001 - 旧库未迁移
        return {"projects": 0, "recovered": 0, "cleaned": 0, "manual_required": 0}
    finally:
        probe.close()
    seen: set[tuple[str, str]] = set()
    summary = {"projects": 0, "recovered": 0, "cleaned": 0, "manual_required": 0, "details": []}
    for tenant, project_id in rows:
        tenant_value = str(tenant or "default")
        if tenant_id and tenant_value != tenant_id:
            continue
        key = (tenant_value, str(project_id))
        if key in seen:
            continue
        seen.add(key)
        try:
            db = Database(tenant_id=tenant_value)
            try:
                engine = ApplyEngine(db, tenant_id=tenant_value)
                result = engine.recover_project(str(project_id), wait_seconds=0.2)
            finally:
                db.close()
            summary["projects"] += 1
            summary["recovered"] += int(result.get("recovered") or 0)
            summary["cleaned"] += int(result.get("cleaned") or 0)
            summary["manual_required"] += int(result.get("manual_required") or 0)
            summary["details"].append(result)
        except Exception:  # noqa: BLE001 - 单项目恢复失败不阻断其它项目
            logger.exception("启动恢复项目失败: tenant=%s project=%s", tenant_value, project_id)
    try:
        idem_db = Database(tenant_id=probe_tenant)
        try:
            idempotency.cleanup_expired(idem_db, tenant_id=None)
        finally:
            idem_db.close()
    except Exception:  # noqa: BLE001
        pass
    return summary


def gc_all_tenants(tenant_id: str | None = None) -> dict[str, Any]:
    """维护任务：清理过期 staging / 残留候选文件，并按引用保护 + grace 清理孤儿 Blob。"""
    probe_tenant = tenant_id or "default"
    probe = Database(tenant_id=probe_tenant)
    tenants: set[str] = set()
    try:
        for table in ("project", "artifact_change_set", "artifact_apply_log"):
            try:
                for row in probe.query(f"SELECT DISTINCT tenant_id FROM {table}"):
                    if row and row[0]:
                        tenants.add(str(row[0]))
            except Exception:  # noqa: BLE001 - 旧库或表不存在
                continue
    finally:
        probe.close()
    if tenant_id:
        tenants = {tenant_id}
    if not tenants:
        tenants = {"default"}
    summary: dict[str, Any] = {
        "tenants": 0,
        "removed_staging": 0,
        "removed_candidates": 0,
        "removed_versions": 0,
        "removed_blobs": 0,
        "removed_bytes": 0,
        "failed": [],
    }
    for tenant in sorted(tenants):
        try:
            db = Database(tenant_id=tenant)
            try:
                store = ProjectStore(db, tenant_id=tenant)
                blobs = BlobStore(store.root)
                staging = blobs.cleanup_expired_staging(db, tenant)
                versions = blobs.cleanup_expired_versions(db, tenant)
                orphan = blobs.gc_orphan_blobs(db, tenant)
            finally:
                db.close()
            summary["tenants"] += 1
            summary["removed_staging"] += int(staging.get("removed_staging") or 0)
            summary["removed_candidates"] += int(staging.get("removed_candidates") or 0)
            summary["removed_versions"] += int(versions.get("removed_versions") or 0)
            summary["removed_blobs"] += int(orphan.get("removed_blobs") or 0)
            summary["removed_bytes"] += int(orphan.get("removed_bytes") or 0)
            failures = (
                list(staging.get("failed") or [])
                + list(versions.get("failed") or [])
                + list(orphan.get("failed") or [])
            )
            for failure in failures:
                summary["failed"].append({"tenant_id": tenant, **failure})
        except Exception as exc:  # noqa: BLE001 - 单租户 GC 失败不阻断其它租户
            logger.exception("项目文件 GC 失败: tenant=%s", tenant)
            summary["failed"].append({"tenant_id": tenant, "error": str(exc)})
    return summary
