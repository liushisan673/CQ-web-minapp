"""内容寻址 Blob / Staging / 备份目录读写（挂在租户 ProjectStore.root 下）。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from cangqing_product.runtime.kernel.projects import config
from cangqing_product.runtime.kernel.projects.errors import ChangeError


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def blob_rel(sha256: str) -> str:
    return f".blobs/{sha256[:2]}/{sha256}"


def _dir_size(path: Path) -> int:
    if not path.exists() or not path.is_dir():
        return 0
    total = 0
    try:
        for item in path.rglob("*"):
            if item.is_file() and not item.is_symlink():
                try:
                    total += item.stat().st_size
                except OSError:
                    continue
    except OSError:
        return total
    return total


def _safe_join(base: Path, rel: str) -> Path:
    base_resolved = base.resolve()
    target = (base_resolved / rel).resolve()
    if base_resolved != target and base_resolved not in target.parents:
        raise ChangeError("文件路径越界")
    return target


class BlobStore:
    """租户项目根目录下的 Blob、Staging 与 Apply 备份管理。"""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------------- blobs
    def blob_path(self, rel: str) -> Path:
        return _safe_join(self.root, rel)

    def path_for_sha(self, sha256: str) -> Path:
        return self.root / ".blobs" / sha256[:2] / sha256

    def exists(self, rel: str | None) -> bool:
        if not rel:
            return False
        try:
            return self.blob_path(rel).is_file()
        except ChangeError:
            return False

    def read(self, rel: str) -> bytes:
        return self.blob_path(rel).read_bytes()

    def read_sha(self, sha256: str, storage_rel: str | None = None) -> bytes:
        if storage_rel:
            return self.read(storage_rel)
        rel = blob_rel(sha256)
        return self.read(rel)

    def put(self, data: bytes) -> tuple[str, str]:
        """写入不可变 Blob（临时文件 + 原子改名），返回 (sha256, storage_rel)。"""
        digest = hashlib.sha256(data).hexdigest()
        rel = blob_rel(digest)
        target = self.path_for_sha(digest)
        if target.is_file():
            # 复用前校验已有内容（损坏则覆盖修复）
            try:
                if hashlib.sha256(target.read_bytes()).hexdigest() == digest:
                    return digest, rel
            except OSError:
                pass
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.parent / f".tmp-{uuid.uuid4().hex}"
        try:
            with open(tmp, "wb") as handle:
                handle.write(data)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        return digest, rel

    def verify(self, storage_rel: str, sha256: str) -> bool:
        try:
            payload = self.read(storage_rel)
        except (OSError, ChangeError):
            return False
        return hashlib.sha256(payload).hexdigest() == sha256

    # -------------------------------------------------------------- staging
    def staging_dir(self, change_set_id: str) -> Path:
        return self.root / ".staging" / change_set_id

    def candidates_dir(self, change_set_id: str) -> Path:
        path = self.staging_dir(change_set_id) / "candidates"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def staging_files_dir(self, change_set_id: str) -> Path:
        path = self.staging_dir(change_set_id) / "files"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def write_candidate(self, change_set_id: str, content: bytes) -> Path:
        path = self.candidates_dir(change_set_id) / uuid.uuid4().hex
        with open(path, "wb") as handle:
            handle.write(content)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        return path

    def materialize(self, change_set_id: str, rel: str, content: bytes | None) -> None:
        """把 CAS 确认后的有效版本原子物化到 staging/files/<虚拟路径>。"""
        files_dir = self.staging_files_dir(change_set_id)
        target = _safe_join(files_dir, rel)
        if content is None:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.parent / f".tmp-{uuid.uuid4().hex}"
        try:
            with open(tmp, "wb") as handle:
                handle.write(content)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def remove_staged_path(self, change_set_id: str, rel: str) -> None:
        try:
            target = _safe_join(self.staging_files_dir(change_set_id), rel)
        except ChangeError:
            return
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass

    def cleanup_staging(self, change_set_id: str) -> None:
        shutil.rmtree(self.staging_dir(change_set_id), ignore_errors=True)

    # -------------------------------------------------------------- backups
    def backup_dir(self, apply_id: str) -> Path:
        path = self.root / ".backups" / "apply" / apply_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def cleanup_backup(self, apply_id: str) -> None:
        shutil.rmtree(self.root / ".backups" / "apply" / apply_id, ignore_errors=True)

    def backup_file(self, apply_id: str, index: int, source: Path) -> tuple[str, str]:
        """复制正式文件到备份目录并校验 sha；返回 (backup_rel, sha256)。"""
        target = self.backup_dir(apply_id) / f"{index:04d}.bak"
        shutil.copy2(source, target)
        payload = target.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        # 备份 rel 相对于 tenant root
        try:
            rel = target.relative_to(self.root).as_posix()
        except ValueError:
            rel = str(target)
        return rel, digest

    # --------------------------------------------------------------- quotas
    def history_usage_bytes(self, project_id: str, db: Any, tenant_id: str) -> int:
        """统计项目历史存储占用：.versions/<project_id> + 本项目 staging/backups + 引用 Blob。"""
        total = _dir_size(self.root / ".versions" / project_id)
        try:
            cs_rows = db.query(
                "SELECT id FROM artifact_change_set WHERE tenant_id = ? AND project_id = ?",
                (tenant_id, project_id),
            )
            for row in cs_rows:
                total += _dir_size(self.staging_dir(str(row[0])))
        except Exception:
            pass
        try:
            apply_rows = db.query(
                "SELECT id FROM artifact_apply_log WHERE tenant_id = ? AND project_id = ?",
                (tenant_id, project_id),
            )
            for row in apply_rows:
                total += _dir_size(self.root / ".backups" / "apply" / str(row[0]))
        except Exception:
            pass
        # 内容寻址 Blob 只按项目引用集合去重统计
        rels: set[str] = set()
        queries = (
            "SELECT sha256 FROM project_file WHERE tenant_id = ? AND project_id = ?",
            "SELECT storage_rel FROM project_file_version WHERE tenant_id = ? AND project_id = ? "
            "AND storage_rel IS NOT NULL AND storage_rel <> ''",
            "SELECT storage_rel FROM artifact_file_change WHERE tenant_id = ? AND project_id = ? "
            "AND storage_rel IS NOT NULL AND storage_rel <> ''",
            "SELECT storage_rel FROM project_revision_item WHERE tenant_id = ? AND project_id = ?",
        )
        for sql in queries:
            try:
                for row in db.query(sql, (tenant_id, project_id)):
                    value = str(row[0] or "")
                    if not value:
                        continue
                    if value.startswith(".blobs/"):
                        rels.add(value)
                    else:
                        rels.add(blob_rel(value))
            except Exception:
                continue
        for rel in rels:
            try:
                path = self.blob_path(rel)
                if path.is_file():
                    total += path.stat().st_size
            except (OSError, ChangeError):
                continue
        return total

    def ensure_history_quota(self, project_id: str, db: Any, tenant_id: str, extra_bytes: int) -> None:
        limit = config.history_quota_bytes()
        used = self.history_usage_bytes(project_id, db, tenant_id)
        if used + max(0, int(extra_bytes)) > limit:
            raise ChangeError(
                f"项目历史存储已超过 {limit // (1024 * 1024)}MB 配额",
                code="history_quota_exceeded",
                details={"used": used, "limit": limit, "extra": int(extra_bytes)},
            )

    # ----------------------------------------------------------- orphan scan
    def referenced_rels(self, db: Any, tenant_id: str, project_id: str | None = None) -> set[str]:
        rels: set[str] = set()
        project_filter = " AND project_id = ?" if project_id else ""
        params_base: tuple = (tenant_id, project_id) if project_id else (tenant_id,)

        def _add(rows: Any, *, sha_column: bool = False) -> None:
            for row in rows:
                value = str(row[0] or "").strip()
                if not value:
                    continue
                if sha_column:
                    rels.add(blob_rel(value))
                else:
                    rels.add(value if value.startswith(".blobs/") else blob_rel(value)
                              if len(value) == 64 and "/" not in value else value)

        try:
            _add(db.query(
                f"SELECT sha256 FROM project_file WHERE tenant_id = ?{project_filter}",
                params_base,
            ), sha_column=True)
            for sql in (
                f"SELECT storage_rel FROM project_file_version WHERE tenant_id = ?{project_filter} "
                "AND COALESCE(cleaned, 0) = 0 "
                "AND storage_rel IS NOT NULL AND storage_rel <> ''",
                f"SELECT storage_rel FROM artifact_file_change WHERE tenant_id = ?{project_filter} "
                "AND storage_rel IS NOT NULL AND storage_rel <> ''",
                f"SELECT storage_rel FROM project_revision_item WHERE tenant_id = ?{project_filter} "
                "AND storage_rel IS NOT NULL AND storage_rel <> ''",
            ):
                _add(db.query(sql, params_base))
        except Exception:
            pass
        # 未终结/清理未完成的 Apply 计划与备份
        try:
            rows = db.query(
                f"SELECT plan FROM artifact_apply_log WHERE tenant_id = ?{project_filter} "
                "AND (apply_status IN ('prepared','applying','applied') "
                "OR recovery_state IN ('pending','in_progress','manual_required') "
                "OR cleanup_status IN ('pending','cleaning','failed'))",
                params_base,
            )
            for (plan_text,) in rows:
                try:
                    plan = json.loads(plan_text or "{}")
                except (TypeError, ValueError):
                    continue
                for entry in plan.get("files") or []:
                    for key in ("new_blob_rel", "backup_rel"):
                        value = str(entry.get(key) or "").strip()
                        if value:
                            rels.add(value if value.startswith(".blobs/") else blob_rel(value)
                                      if len(value) == 64 and "/" not in value else value)
        except Exception:
            pass
        return rels

    # --------------------------------------------------------- P1 GC / TTL
    @staticmethod
    def _newest_mtime(path: Path) -> float:
        newest = 0.0
        try:
            newest = path.stat().st_mtime
        except OSError:
            return 0.0
        if path.is_dir():
            try:
                for item in path.rglob("*"):
                    try:
                        if item.is_file() and not item.is_symlink():
                            newest = max(newest, item.stat().st_mtime)
                    except OSError:
                        continue
            except OSError:
                pass
        return newest

    def cleanup_expired_staging(
        self, db: Any, tenant_id: str, *, ttl_hours: float | None = None,
        grace_minutes: float | None = None,
    ) -> dict[str, Any]:
        """清理过期/无 pending 提案的 staging 目录与残留候选文件（staging 非权威，可重建）。"""
        ttl = config.staging_ttl_hours() if ttl_hours is None else float(ttl_hours)
        grace = (
            config.orphan_blob_grace_minutes() if grace_minutes is None else float(grace_minutes)
        )
        now = time.time()
        ttl_seconds = ttl * 3600.0
        grace_seconds = grace * 60.0
        staging_root = self.root / ".staging"
        report: dict[str, Any] = {
            "removed_staging": 0, "removed_candidates": 0, "failed": [],
        }
        if not staging_root.is_dir():
            return report
        try:
            dirs = sorted(p for p in staging_root.iterdir() if p.is_dir())
        except OSError as exc:
            report["failed"].append({"path": str(staging_root), "error": str(exc)})
            return report
        for cs_dir in dirs:
            cs_id = cs_dir.name
            # 1) 残留候选文件：过期（grace）即清理（活跃写入的候选文件 mtime 新，受 grace 保护）
            cand_dir = cs_dir / "candidates"
            if cand_dir.is_dir():
                try:
                    for cand in list(cand_dir.iterdir()):
                        if not cand.is_file():
                            continue
                        try:
                            if now - cand.stat().st_mtime < grace_seconds:
                                continue
                            cand.unlink()
                            report["removed_candidates"] += 1
                        except OSError as exc:
                            report["failed"].append({
                                "path": cand.relative_to(self.root).as_posix(), "error": str(exc),
                            })
                except OSError as exc:
                    report["failed"].append({
                        "path": cand_dir.relative_to(self.root).as_posix(), "error": str(exc),
                    })
            # 2) 已闭合提案 / 无对应 pending 写入：超过 TTL 清理整个 staging 目录
            try:
                open_rows = db.query(
                    "SELECT 1 FROM artifact_file_change WHERE tenant_id = ? AND change_set_id = ? "
                    "AND status IN ('pending', 'conflict') LIMIT 1",
                    (tenant_id, cs_id),
                )
            except Exception:  # noqa: BLE001 - 查询失败保守跳过
                continue
            if open_rows:
                continue
            if now - self._newest_mtime(cs_dir) < ttl_seconds:
                continue
            try:
                shutil.rmtree(cs_dir, ignore_errors=False)
                report["removed_staging"] += 1
            except OSError as exc:
                report["failed"].append({
                    "path": cs_dir.relative_to(self.root).as_posix(), "error": str(exc),
                })
        return report

    def gc_orphan_blobs(
        self, db: Any, tenant_id: str, *, project_id: str | None = None,
        grace_minutes: float | None = None,
    ) -> dict[str, Any]:
        """自动清理孤儿 Blob：五类引用均不命中且 mtime 超过 grace 期才删除。"""
        if not config.orphan_blob_gc_enabled():
            return {"skipped": True, "removed_blobs": 0, "removed_bytes": 0, "failed": []}
        grace = (
            config.orphan_blob_grace_minutes() if grace_minutes is None else float(grace_minutes)
        )
        now = time.time()
        grace_seconds = grace * 60.0
        report: dict[str, Any] = {
            "skipped": False, "removed_blobs": 0, "removed_bytes": 0, "failed": [],
        }
        blobs_root = self.root / ".blobs"
        if not blobs_root.is_dir():
            return report
        referenced = self.referenced_rels(db, tenant_id, project_id)
        candidates: list[tuple[Path, str, float]] = []
        try:
            entries = sorted(blobs_root.rglob("*"))
        except OSError as exc:
            report["failed"].append({"path": str(blobs_root), "error": str(exc)})
            return report
        for path in entries:
            if not path.is_file() or path.is_symlink():
                continue
            name = path.name
            # 只处理内容寻址 Blob（64 位 sha 文件名），跳过 .tmp-* 等临时文件
            if len(name) != 64 or any(ch not in "0123456789abcdef" for ch in name.lower()):
                continue
            try:
                rel = path.relative_to(self.root).as_posix()
            except ValueError:
                continue
            if rel in referenced:
                continue
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if now - mtime < grace_seconds:
                continue
            candidates.append((path, rel, mtime))
        if not candidates:
            return report
        # 删除前二次引用检查，避免与正在 CAS/提交的写入竞争
        fresh = self.referenced_rels(db, tenant_id, project_id)
        for path, rel, _mtime in candidates:
            if rel in fresh:
                continue
            try:
                size = path.stat().st_size
                path.unlink()
                report["removed_blobs"] += 1
                report["removed_bytes"] += size
            except OSError as exc:
                report["failed"].append({"storage_rel": rel, "error": str(exc)})
        return report

    def cleanup_expired_versions(
        self, db: Any, tenant_id: str, *, retention_days: float | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """清理超过保留期的历史版本（每个文件/路径至少保留最新一版，不删当前版本）。"""
        retention = config.version_retention_days() if retention_days is None else float(retention_days)
        report: dict[str, Any] = {
            "skipped": False, "removed_versions": 0, "failed": [],
        }
        if retention <= 0:
            report["skipped"] = True
            return report
        current = now or datetime.now(timezone.utc)
        cutoff = current - timedelta(days=retention)
        try:
            rows = db.query(
                "SELECT id, project_id, file_id, path, revision_no, created_at, "
                "COALESCE(cleaned, 0) FROM project_file_version WHERE tenant_id = ?",
                (tenant_id,),
            )
        except Exception as exc:  # noqa: BLE001 - 旧库/表缺失保守跳过
            report["failed"].append({"error": str(exc)})
            return report
        groups: dict[tuple[str, str], list[tuple[Any, str]]] = {}
        for row in rows:
            version_id = str(row[0])
            project_id = str(row[1])
            file_id = str(row[2] or "")
            path = str(row[3] or "")
            if file_id:
                key = (project_id, f"file:{file_id}")
            else:
                key = (project_id, f"path:{path}")
            sort_key = (int(row[4] or 0), str(row[5] or ""), version_id)
            groups.setdefault(key, []).append((sort_key, version_id))
        protected: set[str] = set()
        for entries in groups.values():
            entries.sort(key=lambda entry: entry[0])
            protected.add(entries[-1][1])
        # 当前生效文件版本同样受保护（防止 revision_no 异常时误删）
        try:
            for (file_id,) in db.query(
                "SELECT file_id FROM project_file WHERE tenant_id = ?",
                (tenant_id,),
            ):
                if not file_id:
                    continue
                live = db.query(
                    "SELECT v.id FROM project_file_version v JOIN project_file f "
                    "ON v.tenant_id = f.tenant_id AND v.project_id = f.project_id "
                    "AND v.file_id = f.file_id AND v.revision_no = f.revision_no "
                    "WHERE v.tenant_id = ? AND v.file_id = ? LIMIT 1",
                    (tenant_id, str(file_id)),
                )
                for (version_id,) in live:
                    if version_id:
                        protected.add(str(version_id))
        except Exception:  # noqa: BLE001
            pass
        for row in rows:
            version_id = str(row[0])
            if version_id in protected:
                continue
            if int(row[6] or 0):
                continue
            created_raw = str(row[5] or "")
            try:
                created = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
            except ValueError:
                continue
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            if created >= cutoff:
                continue
            try:
                # 保留版本行（前端仍展示，点击时提示“版本文件已被清理”并移除）；
                # 标记 cleaned 后不再计入 Blob 引用，由孤儿 GC 按引用与 grace 回收内容。
                cur = db.execute(
                    "UPDATE project_file_version SET cleaned = 1 "
                    "WHERE tenant_id = ? AND id = ?",
                    (tenant_id, version_id),
                )
                if cur is not None and int(cur.rowcount or 0) > 0:
                    report["removed_versions"] += 1
            except Exception as exc:  # noqa: BLE001
                report["failed"].append({"version_id": version_id, "error": str(exc)})
        return report

    def orphan_report(self, db: Any, tenant_id: str, project_id: str | None = None) -> dict[str, Any]:
        """P0 只报告未引用 Blob / 残留候选文件，不自动删除。"""
        referenced = self.referenced_rels(db, tenant_id, project_id)
        blobs_root = self.root / ".blobs"
        orphan_blobs: list[dict[str, Any]] = []
        if blobs_root.is_dir():
            for path in sorted(blobs_root.rglob("*")):
                if not path.is_file():
                    continue
                try:
                    rel = path.relative_to(self.root).as_posix()
                except ValueError:
                    continue
                if rel in referenced:
                    continue
                orphan_blobs.append({
                    "storage_rel": rel,
                    "size": path.stat().st_size,
                })
        candidates: list[str] = []
        staging_root = self.root / ".staging"
        if staging_root.is_dir():
            for path in sorted(staging_root.glob("*/candidates/*")):
                if path.is_file():
                    candidates.append(path.relative_to(self.root).as_posix())
        return {
            "orphan_blobs": orphan_blobs,
            "orphan_candidates": candidates,
            "orphan_count": len(orphan_blobs),
            "referenced_count": len(referenced),
        }
