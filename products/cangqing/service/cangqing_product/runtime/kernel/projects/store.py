"""项目制与服务器工作区（M2/M3 产品能力）。

- 项目 = 文件 + 会话 + 员工 + 权限；
- 每个项目在服务器 `CQ_DATA_DIR/projects/<project_id>` 下有独立目录；
- 目录上传是“浏览器选目录 → 逐文件上传 → 服务端保留相对路径”；
- 手动下载为 zip，不做自动同步/桌面客户端。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from cangqing_product.runtime.kernel.projects import config
from cangqing_product.runtime.kernel.projects.blobs import BlobStore, blob_rel, now_iso
from cangqing_product.runtime.kernel.projects.revisions import (
    create_empty_project_revision,
    create_project_revision,
    ensure_baseline as _ensure_baseline,
    live_file_rows,
)
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.paths import repo_root
from cangqing_product.runtime.storage.tenant import (
    resolve_tenant_id,
    tenant_object_key,
    tenant_projects_root,
)

logger = logging.getLogger("cangqing_product.runtime.kernel.projects.store")

SESSION_TITLE_MAX_CHARS = 30


def summarize_session_title(text: str, limit: int = SESSION_TITLE_MAX_CHARS) -> str:
    """按首条用户消息生成会话标题（清理 Markdown 标记并截断为单行摘要）。"""
    raw = str(text or "")
    if not raw.strip():
        return ""
    cleaned = re.sub(r"```[\s\S]*?```", " ", raw)
    cleaned = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", cleaned)
    cleaned = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", cleaned)
    cleaned = cleaned.replace("`", " ").replace("**", " ").replace("__", " ")
    cleaned = " ".join(cleaned.split()).lstrip("#>-*•· \t")
    if not cleaned:
        return ""
    if len(cleaned) > limit:
        cleaned = cleaned[:limit].rstrip() + "…"
    return cleaned[:60]


class ProjectError(Exception):
    pass


#: 项目未显式选择默认智能体时使用的内置通用助手（员工管理「导入内置演示包」导入）。
DEFAULT_EMPLOYEE_ID = "general-assistant"

#: 可直接按纯文本解码的文件后缀（文档/配置/常见代码与矢量文本）。
#: 与 project.write_file 支持写入的文本类型对齐，避免写入后的脚本/矢量图无法回读。
TEXT_CONTENT_SUFFIXES = (
    ".txt", ".md", ".markdown", ".csv", ".json", ".jsonl", ".yaml", ".yml",
    ".log", ".ini", ".toml", ".cfg", ".conf", ".env",
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".css", ".scss", ".less",
    ".html", ".htm", ".xml", ".svg", ".sql", ".sh", ".bash", ".zsh",
    ".ps1", ".bat", ".cmd", ".java", ".go", ".rs", ".c", ".h", ".cpp",
    ".hpp", ".cs", ".php", ".rb", ".kt", ".swift", ".vue", ".svelte",
)


def _data_root() -> Path:
    raw = os.environ.get("CQ_DATA_DIR", "").strip()
    return Path(raw) if raw else repo_root() / "runtime" / "data"


class ProjectStore:
    def __init__(
        self, db: Database, data_root: Path | None = None,
        tenant_id: str | None = None,
    ) -> None:
        self.db = db
        self.tenant_id = resolve_tenant_id(tenant_id, db)
        self.root = tenant_projects_root(data_root or _data_root(), self.tenant_id)
        self.root.mkdir(parents=True, exist_ok=True)
        self.blobs = BlobStore(self.root)

    @property
    def _t(self) -> str:
        return self.tenant_id

    def ensure_baseline(self, project_id: str) -> dict[str, Any]:
        """存量项目基线初始化（幂等）；新项目创建时已有 project_init 修订则直接跳过。"""
        return _ensure_baseline(self, project_id)

    def _baseline_if_needed(self, project_id: str) -> None:
        if self.get(project_id, include_archived=True) is None:
            return
        rows = self.db.query(
            "SELECT 1 FROM project_revision WHERE tenant_id = ? AND project_id = ? LIMIT 1",
            (self._t, project_id),
        )
        if not rows:
            self.ensure_baseline(project_id)

    def _session_owned(self, session_id: str) -> tuple[str, str] | None:
        rows = self.db.query(
            "SELECT project_id, employee_id FROM session "
            "WHERE id = ? AND tenant_id = ?",
            (session_id, self._t),
        )
        if not rows:
            return None
        return str(rows[0][0] or ""), str(rows[0][1] or "")

    # ------------------------------------------------------------- projects
    def create(
        self, *, name: str, employee_id: str, owner_id: str, description: str = ""
    ) -> dict[str, Any]:
        name = name.strip()
        if not name:
            raise ProjectError("项目名称不能为空")
        rows = self.db.query(
            "SELECT 1 FROM employee WHERE id = ? AND tenant_id = ?",
            (employee_id, self._t),
        )
        if not rows:
            raise ProjectError(f"员工不存在: {employee_id}")
        project_id = uuid.uuid4().hex
        rel_dir = tenant_object_key(self._t, "projects", project_id)
        (self.root / project_id).mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            "INSERT INTO project (id, name, description, employee_id, owner_id, workspace_dir, "
            "status, created_at, updated_at, tenant_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (project_id, name, description.strip(), employee_id, owner_id, rel_dir, "active", now, now, self._t),
        )
        self.db.execute(
            "INSERT INTO project_member (project_id, user_id, role, created_at, tenant_id) "
            "VALUES (?,?,?,?,?)",
            (project_id, owner_id, "owner", now, self._t),
        )
        with self.db.transaction():
            create_empty_project_revision(self.db, tenant_id=self._t, project_id=project_id)
        try:
            from cangqing_product.runtime.kernel.projects.locks import ProjectLock

            ProjectLock(self.db, tenant_id=self._t).ensure_project_row(project_id)
        except Exception:  # noqa: BLE001 - 锁门户行缺失时首次加锁会补建
            pass
        return self.get(project_id) or {}

    def list(self, *, include_archived: bool = False) -> list[dict[str, Any]]:
        status_filter = "" if include_archived else "status = 'active' AND "
        rows = self.db.query(
            "SELECT id, name, description, employee_id, owner_id, workspace_dir, status, "
            f"created_at, updated_at, pinned_at FROM project WHERE {status_filter}"
            "tenant_id = ? ORDER BY (pinned_at IS NULL) ASC, pinned_at DESC, updated_at DESC",
            (self._t,),
        )
        # 聚合计数，避免按项目逐条 COUNT（N+1）
        file_counts = {
            str(r[0]): int(r[1])
            for r in self.db.query(
                "SELECT project_id, COUNT(*) FROM project_file WHERE tenant_id = ? "
                "GROUP BY project_id",
                (self._t,),
            )
        }
        session_counts = {
            str(r[0]): int(r[1])
            for r in self.db.query(
                "SELECT project_id, COUNT(*) FROM session WHERE tenant_id = ? "
                "GROUP BY project_id",
                (self._t,),
            )
        }
        return [
            self._item(r, file_counts.get(str(r[0]), 0), session_counts.get(str(r[0]), 0))
            for r in rows
        ]

    @staticmethod
    def _item(r: tuple, files: int, sessions: int) -> dict[str, Any]:
        return {
            "id": str(r[0]),
            "name": r[1],
            "description": r[2] or "",
            "employee_id": r[3],
            "owner_id": r[4],
            "workspace_dir": r[5],
            "status": r[6],
            "created_at": str(r[7]),
            "updated_at": str(r[8]),
            "pinned_at": str(r[9]) if len(r) > 9 and r[9] else "",
            "file_count": int(files),
            "session_count": int(sessions),
        }

    def get(self, project_id: str, *, include_archived: bool = False) -> dict[str, Any] | None:
        status_filter = "" if include_archived else "status = 'active' AND "
        rows = self.db.query(
            "SELECT id, name, description, employee_id, owner_id, workspace_dir, status, "
            f"created_at, updated_at, pinned_at FROM project "
            f"WHERE id = ? AND {status_filter}tenant_id = ?",
            (project_id, self._t),
        )
        if not rows:
            return None
        r = rows[0]
        files = self.db.query(
            "SELECT COUNT(*) FROM project_file WHERE project_id = ? AND tenant_id = ?",
            (project_id, self._t),
        )[0][0]
        sessions = self.db.query(
            "SELECT COUNT(*) FROM session WHERE project_id = ? AND tenant_id = ?",
            (project_id, self._t),
        )[0][0]
        return self._item(r, files, sessions)

    def touch(self, project_id: str) -> None:
        self.db.execute(
            "UPDATE project SET updated_at = ? WHERE id = ? AND tenant_id = ?",
            (datetime.now(timezone.utc).isoformat(), project_id, self._t),
        )

    # -------------------------------------------------------------- members
    def _user_refs(self, user_id: str) -> list[str]:
        try:
            from cangqing_product.runtime.auth.user_ref import user_ref_set

            refs = sorted(user_ref_set(self._t, user_id, db=self.db))
            if refs:
                return refs
        except Exception:  # noqa: BLE001
            pass
        return [str(user_id)] if user_id else [""]

    def role(self, project_id: str, user_id: str) -> str | None:
        project = self.get(project_id, include_archived=True)
        if project is None:
            return None
        refs = self._user_refs(user_id)
        if str(project.get("owner_id") or "") in set(refs):
            return "owner"
        placeholders = ",".join("?" * len(refs))
        rows = self.db.query(
            "SELECT role FROM project_member "
            f"WHERE project_id = ? AND user_id IN ({placeholders}) AND tenant_id = ? "
            "ORDER BY CASE role WHEN 'owner' THEN 0 WHEN 'member' THEN 1 ELSE 2 END, user_id "
            "LIMIT 1",
            (project_id, *refs, self._t),
        )
        return str(rows[0][0]) if rows else None

    def can_read(self, project_id: str, user_id: str) -> bool:
        return self.role(project_id, user_id) is not None

    def can_write(self, project_id: str, user_id: str) -> bool:
        return self.role(project_id, user_id) in ("owner", "member")

    def can_manage(self, project_id: str, user_id: str) -> bool:
        return self.role(project_id, user_id) == "owner"

    def members(self, project_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT user_id, role, created_at FROM project_member "
            "WHERE project_id = ? AND tenant_id = ? "
            "ORDER BY CASE role WHEN 'owner' THEN 0 WHEN 'member' THEN 1 ELSE 2 END, user_id",
            (project_id, self._t),
        )
        return [{"user_id": r[0], "role": r[1], "created_at": str(r[2])} for r in rows]

    def add_member(self, project_id: str, user_id: str, role: str = "member") -> dict[str, Any]:
        if self.get(project_id, include_archived=True) is None:
            raise ProjectError("项目不存在")
        if role not in ("member", "viewer"):
            raise ProjectError("新增成员只能是 member/viewer；负责人请通过项目转让变更")
        user_id = user_id.strip()
        if not user_id:
            raise ProjectError("用户名不能为空")
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            "INSERT INTO project_member (project_id, user_id, role, created_at, tenant_id) "
            "VALUES (?,?,?,?,?) "
            "ON CONFLICT(tenant_id, project_id, user_id) DO UPDATE SET role = excluded.role",
            (project_id, user_id, role, now, self._t),
        )
        self.touch(project_id)
        return {"user_id": user_id, "role": role}

    def update_member_role(self, project_id: str, user_id: str, role: str) -> dict[str, Any]:
        project = self.get(project_id, include_archived=True)
        if project is None:
            raise ProjectError("项目不存在")
        if role not in ("member", "viewer"):
            raise ProjectError("项目成员角色只能是 member/viewer；负责人通过项目转让变更")
        refs = self._user_refs(user_id)
        if str(project.get("owner_id") or "") in set(refs):
            raise ProjectError("不能修改项目负责人角色")
        placeholders = ",".join("?" * len(refs))
        rows = self.db.query(
            "SELECT role, user_id FROM project_member "
            f"WHERE project_id = ? AND user_id IN ({placeholders}) AND tenant_id = ? "
            "ORDER BY CASE role WHEN 'owner' THEN 0 WHEN 'member' THEN 1 ELSE 2 END LIMIT 1",
            (project_id, *refs, self._t),
        )
        if not rows:
            raise ProjectError("成员不存在")
        if str(rows[0][0]) == "owner":
            raise ProjectError("不能修改其他负责人角色")
        stored_user_id = str(rows[0][1])
        self.db.execute(
            "UPDATE project_member SET role = ? WHERE project_id = ? AND user_id = ? AND tenant_id = ?",
            (role, project_id, stored_user_id, self._t),
        )
        self.touch(project_id)
        return {"user_id": stored_user_id, "role": role}

    def transfer_ownership(self, project_id: str, target_user_id: str) -> dict[str, Any]:
        """原子转让项目负责人；目标必须已是普通成员/只读成员。"""
        project = self.get(project_id, include_archived=True)
        if project is None:
            raise ProjectError("项目不存在")
        target = target_user_id.strip()
        if not target:
            raise ProjectError("目标用户不能为空")
        if target == project["owner_id"]:
            raise ProjectError("目标用户已经是项目负责人")
        rows = self.db.query(
            "SELECT role FROM project_member WHERE project_id = ? AND user_id = ? AND tenant_id = ?",
            (project_id, target, self._t),
        )
        if not rows:
            raise ProjectError("目标用户必须先是项目成员")
        if str(rows[0][0]) == "owner":
            raise ProjectError("目标用户已经是负责人")
        now = datetime.now(timezone.utc).isoformat()
        with self.db.transaction():
            self.db.execute(
                "UPDATE project_member SET role = 'member' "
                "WHERE project_id = ? AND user_id = ? AND tenant_id = ? AND role = 'owner'",
                (project_id, project["owner_id"], self._t),
            )
            self.db.execute(
                "UPDATE project_member SET role = 'owner' "
                "WHERE project_id = ? AND user_id = ? AND tenant_id = ?",
                (project_id, target, self._t),
            )
            self.db.execute(
                "UPDATE project SET owner_id = ?, updated_at = ? WHERE id = ? AND tenant_id = ?",
                (target, now, project_id, self._t),
            )
        return {"project_id": project_id, "previous_owner_id": project["owner_id"], "owner_id": target}

    def remove_member(self, project_id: str, user_id: str) -> bool:
        project = self.get(project_id, include_archived=True)
        if project is None:
            raise ProjectError("项目不存在")
        refs = self._user_refs(user_id)
        if str(project.get("owner_id") or "") in set(refs):
            raise ProjectError("不能移除项目负责人")
        placeholders = ",".join("?" * len(refs))
        result = self.db.execute(
            "DELETE FROM project_member "
            f"WHERE project_id = ? AND user_id IN ({placeholders}) AND tenant_id = ?",
            (project_id, *refs, self._t),
        )
        self.touch(project_id)
        return bool(result and result.rowcount)

    # ----------------------------------------------------------- lifecycle
    def update(
        self, project_id: str, *, name: str | None = None,
        description: str | None = None, status: str | None = None,
        pinned: bool | None = None,
    ) -> dict[str, Any]:
        project = self.get(project_id, include_archived=True)
        if project is None:
            raise ProjectError("项目不存在")
        next_name = name.strip() if name is not None else project["name"]
        if not next_name:
            raise ProjectError("项目名称不能为空")
        next_description = description if description is not None else project["description"]
        next_status = status or project["status"]
        if next_status not in ("active", "archived"):
            raise ProjectError("状态只能是 active/archived")
        now = datetime.now(timezone.utc).isoformat()
        if pinned is None:
            next_pinned = project.get("pinned_at") or None
        elif pinned:
            # 已置顶时保留原置顶时间，避免每次编辑项目都改变排序。
            next_pinned = project.get("pinned_at") or now
        else:
            next_pinned = None
        self.db.execute(
            "UPDATE project SET name = ?, description = ?, status = ?, pinned_at = ?, "
            "updated_at = ? WHERE id = ? AND tenant_id = ?",
            (next_name, next_description, next_status, next_pinned, now, project_id, self._t),
        )
        if next_status == "archived" and project["status"] != "archived":
            # 归档后不再产生新的定时执行；恢复项目不会自动启用调度，需人工确认。
            self.db.execute(
                "UPDATE schedule SET enabled = 0 WHERE project_id = ? AND tenant_id = ?",
                (project_id, self._t),
            )
        return self.get(project_id, include_archived=True) or {}

    def delete(self, project_id: str) -> bool:
        project = self.get(project_id, include_archived=True)
        if project is None:
            return False
        schedules = self.db.query(
            "SELECT COUNT(*) FROM schedule WHERE project_id = ? AND tenant_id = ?",
            (project_id, self._t),
        )
        if schedules and int(schedules[0][0]) > 0:
            raise ProjectError("项目仍有定时任务，请先删除任务后再删除项目")
        # 项目删除保护：存在未终结 Apply / 有效锁租约 / 人工恢复阻塞时拒绝
        try:
            from cangqing_product.runtime.kernel.projects.locks import ProjectLock

            lock = ProjectLock(self.db, tenant_id=self._t)
            if lock.has_active_lease(project_id):
                raise ProjectError("项目存在有效文件锁租约（正在应用/恢复变更），请稍后再删除")
        except ProjectError:
            raise
        except Exception:  # noqa: BLE001 - 锁表异常按未就绪处理
            pass
        try:
            unsettled = self.db.query(
                "SELECT 1 FROM artifact_apply_log WHERE tenant_id = ? AND project_id = ? "
                "AND (apply_status IN ('prepared','applying','applied') "
                "OR recovery_state IN ('pending','in_progress','manual_required') "
                "OR cleanup_status IN ('pending','cleaning','failed')) LIMIT 1",
                (self._t, project_id),
            )
        except Exception:  # noqa: BLE001 - 旧库未迁移时跳过
            unsettled = []
        if unsettled:
            raise ProjectError("项目存在未完成的变更应用或待清理日志，请等待恢复完成后再删除")
        cs_rows = self.db.query(
            "SELECT id FROM artifact_change_set WHERE tenant_id = ? AND project_id = ?",
            (self._t, project_id),
        ) if self._has_table("artifact_change_set") else []
        apply_rows = self.db.query(
            "SELECT id FROM artifact_apply_log WHERE tenant_id = ? AND project_id = ?",
            (self._t, project_id),
        ) if self._has_table("artifact_apply_log") else []
        sessions = self.db.query(
            "SELECT id FROM session WHERE project_id = ? AND tenant_id = ?",
            (project_id, self._t),
        )
        for session in sessions:
            self.db.execute(
                "DELETE FROM session_message WHERE session_id = ? AND tenant_id = ?",
                (session[0], self._t),
            )
        self.db.execute(
            "DELETE FROM session WHERE project_id = ? AND tenant_id = ?",
            (project_id, self._t),
        )
        self.db.execute(
            "DELETE FROM team_handoff WHERE tenant_id = ? AND run_id IN "
            "(SELECT id FROM team_run WHERE project_id = ? AND tenant_id = ?)",
            (self._t, project_id, self._t),
        )
        self.db.execute(
            "DELETE FROM team_task WHERE tenant_id = ? AND run_id IN "
            "(SELECT id FROM team_run WHERE project_id = ? AND tenant_id = ?)",
            (self._t, project_id, self._t),
        )
        self.db.execute(
            "DELETE FROM team_run WHERE project_id = ? AND tenant_id = ?",
            (project_id, self._t),
        )
        for table in (
            "artifact_review", "artifact_file_change", "artifact_change_set",
            "project_revision_item", "project_revision", "artifact_apply_log",
            "api_idempotency", "project_lock_lease", "project_lock",
        ):
            if self._has_table(table):
                self.db.execute(
                    f"DELETE FROM {table} WHERE project_id = ? AND tenant_id = ?",
                    (project_id, self._t),
                )
        self.db.execute(
            "DELETE FROM project_file WHERE project_id = ? AND tenant_id = ?",
            (project_id, self._t),
        )
        self.db.execute(
            "DELETE FROM project_file_version WHERE project_id = ? AND tenant_id = ?",
            (project_id, self._t),
        )
        self.db.execute(
            "DELETE FROM project_member WHERE project_id = ? AND tenant_id = ?",
            (project_id, self._t),
        )
        self.db.execute(
            "DELETE FROM project WHERE id = ? AND tenant_id = ?",
            (project_id, self._t),
        )
        self._purge_knowledge_documents(project_id)
        for (cs_id,) in cs_rows:
            self.blobs.cleanup_staging(str(cs_id))
        for (apply_id,) in apply_rows:
            self.blobs.cleanup_backup(str(apply_id))
        self.delete_project_dir(project_id)
        self._cleanup_orphan_blobs()
        return True

    def _has_table(self, name: str) -> bool:
        try:
            return name in self.db.table_names()
        except Exception:  # noqa: BLE001
            return False

    def _cleanup_orphan_blobs(self) -> None:
        """项目删除后清理本租户根下不再被任何项目引用的 Blob（不触碰其它租户目录）。"""
        try:
            referenced = self.blobs.referenced_rels(self.db, self._t, None)
        except Exception:  # noqa: BLE001
            return
        blobs_root = self.root / ".blobs"
        if not blobs_root.is_dir():
            return
        for path in list(blobs_root.rglob("*")):
            if not path.is_file():
                continue
            try:
                rel = path.relative_to(self.root).as_posix()
            except ValueError:
                continue
            if rel in referenced:
                continue
            try:
                path.unlink()
            except OSError:
                pass

    # ------------------------------------------------------------- sessions
    def create_session(self, project_id: str, user_id: str) -> dict[str, Any]:
        project = self.get(project_id)
        if project is None:
            raise ProjectError("项目不存在")
        session_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            "INSERT INTO session (id, employee_id, channel, chat_id, user_id, project_id, "
            "created_at, updated_at, tenant_id) VALUES (?,?,?,?,?,?,?,?,?)",
            (session_id, project["employee_id"], "web", f"project:{project_id}:{session_id}",
             user_id, project_id, now, now, self._t),
        )
        self.touch(project_id)
        return {"session_id": session_id, "project_id": project_id, "title": "新会话"}

    def list_sessions(self, project_id: str) -> list[dict[str, Any]]:
        # 项目会话列表统一包含绑定到本工作区的所有会话（苍擎创建 + 外部渠道），
        # 渠道来源只是会话标签；team/subagent 等内部会话不进入用户会话列表，
        # 否则团队任务一跑，团队会话因 updated_at 更新会跳到列表顶部，导致用户
        # 每次进来都"像是新建了会话"。
        rows = self.db.query(
            "SELECT id, employee_id, created_at, updated_at, title, pinned_at, "
            "channel, chat_id, account_id, chat_type, user_id, project_id FROM session "
            "WHERE project_id = ? AND tenant_id = ? "
            "AND COALESCE(channel, '') NOT IN ('subagent', 'team') "
            "ORDER BY (pinned_at IS NULL) ASC, pinned_at DESC, updated_at DESC",
            (project_id, self._t),
        )
        # 一次取回每个会话的首条用户消息，避免逐会话查询（N+1）
        ids = [str(r[0]) for r in rows]
        titles: dict[str, str] = {}
        if ids:
            placeholders = ",".join("?" for _ in ids)
            title_rows = self.db.query(
                "SELECT session_id, content FROM ("
                "SELECT session_id, content, ROW_NUMBER() OVER ("
                "PARTITION BY session_id ORDER BY created_at ASC) AS rn "
                "FROM session_message WHERE role = 'user' AND tenant_id = ? "
                f"AND session_id IN ({placeholders})"
                ") t WHERE rn = 1",
                (self._t, *ids),
            )
            titles = {str(r[0]): str(r[1]) for r in title_rows}
        return [
            {
                "session_id": str(r[0]),
                "employee_id": r[1],
                # 用户重命名优先，否则回退首条用户消息（原有行为）。
                "title": str(r[4] or titles.get(str(r[0]), "新会话"))[:40],
                "created_at": str(r[2]),
                "updated_at": str(r[3]),
                "pinned_at": str(r[5]) if r[5] else "",
                "channel": str(r[6] or "web"),
                "chat_id": str(r[7] or ""),
                "account_id": str(r[8] or ""),
                "chat_type": str(r[9] or ""),
                "user_id": str(r[10] or ""),
                "project_id": str(r[11] or ""),
            }
            for r in rows
        ]

    def update_session(
        self, session_id: str, *, title: str | None = None,
        pinned: bool | None = None,
    ) -> dict[str, Any] | None:
        """重命名/置顶项目会话；绑定到工作区的会话（含外部渠道来源）同等可改。"""
        rows = self.db.query(
            "SELECT project_id, title, pinned_at FROM session "
            "WHERE id = ? AND tenant_id = ? "
            "AND COALESCE(channel, '') NOT IN ('subagent', 'team') "
            "AND COALESCE(project_id, '') <> ''",
            (session_id, self._t),
        )
        if not rows:
            return None
        project_id, current_title, current_pinned = rows[0]
        now = datetime.now(timezone.utc).isoformat()
        if title is not None:
            value = title.strip()[:60]
            if not value:
                raise ProjectError("会话名称不能为空")
            self.db.execute(
                "UPDATE session SET title = ? WHERE id = ? AND tenant_id = ?",
                (value, session_id, self._t),
            )
            current_title = value
        if pinned is not None:
            next_pinned = (current_pinned or now) if pinned else None
            self.db.execute(
                "UPDATE session SET pinned_at = ? WHERE id = ? AND tenant_id = ?",
                (next_pinned, session_id, self._t),
            )
        return {
            "session_id": session_id,
            "project_id": str(project_id or ""),
            "title": str(current_title or ""),
        }

    @staticmethod
    def _message_meta(raw: Any) -> dict[str, Any]:
        if isinstance(raw, dict):
            return raw
        try:
            value = json.loads(str(raw or "{}"))
        except (TypeError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def append_message(
        self, session_id: str, role: str, content: str,
        meta: dict[str, Any] | None = None,
    ) -> str:
        if self._session_owned(session_id) is None:
            raise ProjectError(f"会话不存在: {session_id}")
        now = datetime.now(timezone.utc).isoformat()
        message_id = uuid.uuid4().hex
        meta_text = json.dumps(meta or {}, ensure_ascii=False)
        self.db.execute(
            "INSERT INTO session_message "
            "(id, session_id, role, content, created_at, tenant_id, meta) "
            "VALUES (?,?,?,?,?,?,?)",
            (message_id, session_id, role, content, now, self._t, meta_text),
        )
        self.db.execute(
            "UPDATE session SET updated_at = ? WHERE id = ? AND tenant_id = ?",
            (now, session_id, self._t),
        )
        return message_id

    def update_message(
        self, session_id: str, message_id: str, content: str,
        meta: dict[str, Any] | None = None,
    ) -> None:
        """更新已落库消息的正文（流式增量刷新）；不改变 created_at 与排序。"""
        if self._session_owned(session_id) is None:
            return
        if meta is None:
            self.db.execute(
                "UPDATE session_message SET content = ? "
                "WHERE id = ? AND session_id = ? AND tenant_id = ?",
                (content, message_id, session_id, self._t),
            )
            return
        self.db.execute(
            "UPDATE session_message SET content = ?, meta = ? "
            "WHERE id = ? AND session_id = ? AND tenant_id = ?",
            (
                content,
                json.dumps(meta, ensure_ascii=False),
                message_id, session_id, self._t,
            ),
        )

    def ensure_session_title(self, session_id: str, title: str) -> None:
        """会话无标题时补写（渠道联系人名/群名）；已有标题不覆盖。"""
        if self._session_owned(session_id) is None:
            return
        value = str(title or "").strip()[:60]
        if not value:
            return
        self.db.execute(
            "UPDATE session SET title = ? WHERE id = ? AND tenant_id = ? "
            "AND (title IS NULL OR title = '')",
            (value, session_id, self._t),
        )

    def messages(
        self, session_id: str, *, limit: int | None = None,
    ) -> list[dict[str, Any]]:
        if self._session_owned(session_id) is None:
            return []
        if limit is not None and int(limit) > 0:
            # 历史加载上限：仅取最近 N 条，再按时间正序返回，避免无上限加载
            rows = self.db.query(
                "SELECT id, role, content, created_at, COALESCE(meta, '{}') FROM session_message "
                "WHERE session_id = ? AND tenant_id = ? "
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                (session_id, self._t, int(limit)),
            )
            rows = list(reversed(rows))
        else:
            rows = self.db.query(
                "SELECT id, role, content, created_at, COALESCE(meta, '{}') FROM session_message "
                "WHERE session_id = ? AND tenant_id = ? ORDER BY created_at ASC",
                (session_id, self._t),
            )
        return [
            {
                "id": str(r[0]),
                "role": r[1],
                "content": r[2],
                "created_at": str(r[3]),
                "meta": self._message_meta(r[4]),
            }
            for r in rows
        ]

    def truncate_messages(self, session_id: str, keep_count: int) -> dict[str, Any]:
        """保留前 ``keep_count`` 条落库消息，删除其后的消息（编辑/回退/重新输出）。"""
        if self._session_owned(session_id) is None:
            raise ProjectError(f"会话不存在: {session_id}")
        if keep_count < 0:
            raise ProjectError("保留消息条数不能为负数")
        rows = self.db.query(
            "SELECT id FROM session_message WHERE session_id = ? AND tenant_id = ? "
            "ORDER BY created_at ASC, id ASC",
            (session_id, self._t),
        )
        ids = [str(r[0]) for r in rows]
        if keep_count >= len(ids):
            return {"removed": 0, "kept": len(ids)}
        removed_ids = ids[keep_count:]
        placeholders = ",".join("?" for _ in removed_ids)
        self.db.execute(
            f"DELETE FROM session_message WHERE session_id = ? AND tenant_id = ? "
            f"AND id IN ({placeholders})",
            (session_id, self._t, *removed_ids),
        )
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            "UPDATE session SET updated_at = ? WHERE id = ? AND tenant_id = ?",
            (now, session_id, self._t),
        )
        return {"removed": len(removed_ids), "kept": keep_count}

    def branch_session(
        self, session_id: str, user_id: str, up_to_index: int | None = None
    ) -> dict[str, Any]:
        """以既有项目会话为蓝本创建分支会话（docs/41）。

        同项目、同员工，按时间顺序复制已落库的 ``session_message``
        （即分支点之前的上下文）；团队任务/中断/待发送队列不在此复制。

        ``up_to_index`` 为消息在会话内的 0 基下标（含），用于从某条助手回复
        创建分支；为空时复制整段会话。
        """
        rows = self.db.query(
            "SELECT project_id, employee_id, channel FROM session "
            "WHERE id = ? AND tenant_id = ?",
            (session_id, self._t),
        )
        if not rows:
            raise ProjectError(f"会话不存在: {session_id}")
        project_id = str(rows[0][0] or "")
        employee_id = str(rows[0][1] or "")
        channel = str(rows[0][2] or "")
        if channel in ("subagent", "team") or not project_id:
            raise ProjectError("只有项目会话可以创建分支")
        if self.get(project_id) is None:
            raise ProjectError("项目不存在")
        if up_to_index is not None and up_to_index < 0:
            raise ProjectError("分支点不能为负数")
        copied = self.db.query(
            "SELECT role, content, created_at, COALESCE(meta, '{}') FROM session_message "
            "WHERE session_id = ? AND tenant_id = ? ORDER BY created_at ASC, id ASC",
            (session_id, self._t),
        )
        if up_to_index is not None:
            copied = copied[: up_to_index + 1]
        new_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            "INSERT INTO session (id, employee_id, channel, chat_id, user_id, project_id, "
            "created_at, updated_at, tenant_id) VALUES (?,?,?,?,?,?,?,?,?)",
            (new_id, employee_id, "web", f"project:{project_id}:{new_id}",
             user_id, project_id, now, now, self._t),
        )
        for role, content, created_at, meta in copied:
            self.db.execute(
                "INSERT INTO session_message "
                "(id, session_id, role, content, created_at, tenant_id, meta) "
                "VALUES (?,?,?,?,?,?,?)",
                (uuid.uuid4().hex, new_id, role, content, created_at, self._t,
                 meta if isinstance(meta, str) else json.dumps(meta or {}, ensure_ascii=False)),
            )
        self.touch(project_id)
        return {
            "session_id": new_id,
            "project_id": project_id,
            "employee_id": employee_id,
            "title": "分支会话",
            "message_count": len(copied),
        }

    def delete_session(self, session_id: str) -> bool:
        """删除会话及其消息（分支上下文复制失败时的回滚）。"""
        rows = self.db.query(
            "SELECT project_id FROM session WHERE id = ? AND tenant_id = ?",
            (session_id, self._t),
        )
        if not rows:
            return False
        self.db.execute(
            "DELETE FROM session_message WHERE session_id = ? AND tenant_id = ?",
            (session_id, self._t),
        )
        self.db.execute(
            "DELETE FROM session WHERE id = ? AND tenant_id = ?",
            (session_id, self._t),
        )
        if rows[0][0]:
            self.touch(str(rows[0][0]))
        return True

    # ---------------------------------------------------------------- files
    def _safe_rel(self, rel_path: str) -> str:
        raw = str(rel_path or "").replace("\\", "/")
        if not raw or "\x00" in raw or raw.startswith("/"):
            raise ProjectError(f"非法文件路径: {rel_path!r}")
        if len(raw) > 500:
            raise ProjectError("文件路径过长")
        parts = raw.split("/")
        if len(parts) >= 2 and len(parts[0]) == 2 and parts[0][1] == ":" and parts[0][0].isalpha():
            raise ProjectError(f"非法文件路径: {rel_path!r}")
        for part in parts:
            if part in ("", ".", "..") or any(ord(ch) < 32 for ch in part):
                raise ProjectError(f"非法文件路径: {rel_path!r}")
        p = PurePosixPath(*parts)
        if p.is_absolute() or ".." in p.parts:
            raise ProjectError(f"非法文件路径: {rel_path!r}")
        return p.as_posix()

    def _formal_path(self, project_id: str, rel: str) -> Path:
        base = (self.root / project_id).resolve()
        target = (base / rel).resolve()
        if base != target and base not in target.parents:
            raise ProjectError("文件路径越界")
        return target

    @staticmethod
    def _atomic_write(target: Path, content: bytes) -> None:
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

    def _insert_version_record(
        self, *, project_id: str, file_id: str, revision_no: int, path: str,
        previous_path: str | None, size: int, sha256: str, content_type: str,
        storage_rel: str, deleted: int, change_type: str, source: str,
        change_set_id: str | None = None, actor: str | None = None,
        employee_id: str | None = None, session_id: str | None = None,
        summary: str | None = None, created_at: str | None = None,
    ) -> str:
        version_id = uuid.uuid4().hex
        self.db.execute(
            "INSERT INTO project_file_version "
            "(id, tenant_id, project_id, file_id, revision_no, path, previous_path, size, "
            "sha256, content_type, storage_rel, deleted, change_type, source, "
            "legacy_unlinked, change_set_id, actor, employee_id, session_id, summary, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                version_id, self._t, project_id, file_id, revision_no, path, previous_path,
                size, sha256, content_type, storage_rel, int(deleted), change_type, source,
                0, change_set_id, actor, employee_id, session_id, summary,
                created_at or now_iso(),
            ),
        )
        return version_id

    def save_file(
        self, project_id: str, rel_path: str, content: bytes,
        content_type: str = "application/octet-stream", *,
        actor: str | None = None, employee_id: str | None = None,
        session_id: str | None = None, summary: str | None = None,
        apply_id: str | None = None, change_set_id: str | None = None,
        source: str = "upload",
    ) -> dict[str, Any]:
        """正式文件写入（用户 HTTP 接口 / ApplyEngine / 内部流程专用，Agent 工具禁止直调）。"""
        project = self.get(project_id)
        if project is None:
            raise ProjectError("项目不存在")
        if len(content) > 20 * 1024 * 1024:
            raise ProjectError("单个文件不能超过 20MB")
        rel = self._safe_rel(rel_path)
        target = self._formal_path(project_id, rel)
        # 文件/目录前缀冲突
        if target.is_dir():
            raise ProjectError(f"目标路径是目录: {rel}")
        for parent in target.parents:
            if parent == (self.root / project_id).resolve():
                break
            if parent.exists() and parent.is_file():
                raise ProjectError(f"文件路径与已有文件冲突: {rel}")

        self._baseline_if_needed(project_id)
        existing = self.db.query(
            "SELECT id, file_id, revision_no, size, sha256, content_type FROM project_file "
            "WHERE project_id = ? AND path = ? AND tenant_id = ?",
            (project_id, rel, self._t),
        )
        old_size = int(existing[0][3]) if existing else 0
        total = int(
            self.db.query(
                "SELECT COALESCE(SUM(size), 0) FROM project_file "
                "WHERE project_id = ? AND tenant_id = ?",
                (project_id, self._t),
            )[0][0]
        )
        quota_bytes = config.project_quota_bytes()
        if total - old_size + len(content) > quota_bytes:
            raise ProjectError(f"项目工作区已超过 {quota_bytes // (1024 * 1024)}MB 配额")
        if not existing:
            count = int(
                self.db.query(
                    "SELECT COUNT(*) FROM project_file WHERE project_id = ? AND tenant_id = ?",
                    (project_id, self._t),
                )[0][0]
            )
            if count >= config.max_files():
                raise ProjectError(f"项目文件数超过上限 {config.max_files()}")
        try:
            self.blobs.ensure_history_quota(project_id, self.db, self._t, len(content))
        except Exception as exc:
            if type(exc).__name__ == "ChangeError":
                raise ProjectError(str(exc)) from exc
            raise

        digest, storage_rel = self.blobs.put(content)
        self._atomic_write(target, content)
        now = now_iso()
        with self.db.transaction():
            if existing:
                row = existing[0]
                row_id = str(row[0])
                file_id = str(row[1] or row_id)
                revision_no = int(row[2] or 1) + 1
                change_type = "modified"
                self.db.execute(
                    "UPDATE project_file SET file_id = ?, revision_no = ?, size = ?, sha256 = ?, "
                    "content_type = ?, updated_at = ? "
                    "WHERE tenant_id = ? AND project_id = ? AND id = ?",
                    (file_id, revision_no, len(content), digest, content_type, now,
                     self._t, project_id, row_id),
                )
            else:
                row_id = uuid.uuid4().hex
                file_id = uuid.uuid4().hex
                revision_no = 1
                change_type = "created"
                self.db.execute(
                    "INSERT INTO project_file "
                    "(id, project_id, path, size, sha256, content_type, created_at, tenant_id, "
                    "file_id, revision_no, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (row_id, project_id, rel, len(content), digest, content_type, now, self._t,
                     file_id, revision_no, now),
                )
            self._insert_version_record(
                project_id=project_id, file_id=file_id, revision_no=revision_no, path=rel,
                previous_path=None, size=len(content), sha256=digest, content_type=content_type,
                storage_rel=storage_rel, deleted=0, change_type=change_type,
                source=source, change_set_id=change_set_id, actor=actor,
                employee_id=employee_id, session_id=session_id, summary=summary,
                created_at=now,
            )
            revision = create_project_revision(
                self.db, tenant_id=self._t, project_id=project_id,
                source="upload", apply_id=apply_id, change_set_id=change_set_id,
                actor=actor, summary=summary or "",
            )
        # 项目文件被覆盖/替换：清理旧的自动入库切片，下次发送时重新入库。
        self._purge_knowledge_documents(project_id, rel)
        self.touch(project_id)
        return {
            "path": rel, "size": len(content), "sha256": digest,
            "content_type": content_type, "file_id": file_id,
            "revision_no": revision_no, "project_revision_seq": revision["seq"],
        }

    def _purge_knowledge_documents(self, project_id: str, rel_path: str | None = None) -> None:
        """清理项目附件自动入库产生的知识库文档/切片/向量（文件删除或覆盖时调用）。"""
        try:
            from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

            KnowledgeStore(self.db, tenant_id=self._t).delete_project_documents(
                project_id, rel_path
            )
        except Exception:  # noqa: BLE001 - 清理失败不阻断文件操作
            logger.exception("清理项目附件知识库切片失败: project=%s path=%s", project_id, rel_path)

    def list_versions(self, project_id: str, rel_path: str) -> list[dict[str, Any]]:
        """旧接口兼容：按 path 返回该路径的历史版本（不含当前正式版本）。"""
        rel = self._safe_rel(rel_path)
        self._baseline_if_needed(project_id)
        live_rows = self.db.query(
            "SELECT file_id, revision_no FROM project_file "
            "WHERE project_id = ? AND path = ? AND tenant_id = ?",
            (project_id, rel, self._t),
        )
        live_file_id = str(live_rows[0][0] or "") if live_rows else ""
        live_rev = int(live_rows[0][1] or 0) if live_rows else 0
        rows = self.db.query(
            "SELECT id, path, size, sha256, content_type, created_at, revision_no, "
            "change_type, previous_path, legacy_unlinked, file_id, deleted, source, summary, "
            "COALESCE(cleaned, 0) "
            "FROM project_file_version WHERE project_id = ? AND path = ? AND tenant_id = ? "
            "ORDER BY created_at DESC",
            (project_id, rel, self._t),
        )
        items: list[dict[str, Any]] = []
        for r in rows:
            file_id = str(r[10] or "")
            rev = int(r[6]) if r[6] is not None else None
            if live_file_id and file_id == live_file_id and rev == live_rev and not int(r[11] or 0):
                continue  # 当前正式版本由 /file 提供，历史列表不重复展示
            items.append({
                "id": r[0], "path": r[1], "size": int(r[2]), "sha256": r[3],
                "content_type": r[4], "created_at": str(r[5]),
                "revision_no": rev, "change_type": r[7],
                "previous_path": r[8], "legacy_unlinked": bool(r[9]),
                "file_id": file_id or None, "deleted": bool(r[11]),
                "source": r[12], "summary": r[13] or "",
                "cleaned": bool(r[14]),
            })
        return items

    def list_file_versions(
        self, project_id: str, *, file_id: str | None = None, rel_path: str | None = None,
        include_deleted: bool = True, include_legacy: bool = False,
    ) -> dict[str, Any]:
        """按 file_id 返回完整版本链（含当前版本与墓碑）；legacy 未关联快照单列。"""
        self._baseline_if_needed(project_id)
        if not file_id and rel_path:
            rel = self._safe_rel(rel_path)
            rows = self.db.query(
                "SELECT file_id, revision_no FROM project_file "
                "WHERE tenant_id = ? AND project_id = ? AND path = ?",
                (self._t, project_id, rel),
            )
            if rows:
                file_id = str(rows[0][0] or "")
            elif include_legacy:
                legacy = self._legacy_versions(project_id, rel)
                return {"items": [], "legacy_items": legacy}
        if not file_id:
            return {"items": [], "legacy_items": []}
        where = ["tenant_id = ?", "project_id = ?", "file_id = ?", "legacy_unlinked = 0"]
        params: list[Any] = [self._t, project_id, file_id]
        if not include_deleted:
            where.append("deleted = 0")
        rows = self.db.query(
            "SELECT id, file_id, revision_no, path, previous_path, size, sha256, content_type, "
            "deleted, change_type, source, change_set_id, actor, employee_id, session_id, "
            "summary, created_at, legacy_unlinked, COALESCE(cleaned, 0) FROM project_file_version "
            f"WHERE {' AND '.join(where)} ORDER BY revision_no DESC, created_at DESC",
            tuple(params),
        )
        live = self.db.query(
            "SELECT revision_no FROM project_file "
            "WHERE tenant_id = ? AND project_id = ? AND file_id = ?",
            (self._t, project_id, file_id),
        )
        live_rev = int(live[0][0]) if live else None
        tags_map = self.version_tags_map(project_id, file_id)
        items = [
            {
                "id": str(r[0]), "version_id": str(r[0]), "file_id": str(r[1]),
                "revision_no": int(r[2]) if r[2] is not None else None,
                "path": r[3], "previous_path": r[4],
                "size": int(r[5]), "sha256": r[6], "content_type": r[7],
                "deleted": bool(r[8]), "change_type": r[9], "source": r[10],
                "change_set_id": r[11], "actor": r[12], "employee_id": r[13],
                "session_id": r[14], "summary": r[15] or "",
                "created_at": str(r[16]),
                "legacy_unlinked": bool(r[17]),
                "cleaned": bool(r[18]),
                "tags": tags_map.get(str(r[0]), []),
                "is_current": (not bool(r[8])) and live_rev is not None
                and int(r[2] or 0) == live_rev,
            }
            for r in rows
        ]
        result: dict[str, Any] = {"items": items, "legacy_items": []}
        if include_legacy:
            result["legacy_items"] = self._legacy_versions(project_id, rel_path)
        return result

    # ------------------------------------------------------- P3-1 版本标签
    def version_tags_map(self, project_id: str, file_id: str) -> dict[str, list[str]]:
        try:
            rows = self.db.query(
                "SELECT version_id, tag_name FROM artifact_version_tag "
                "WHERE tenant_id = ? AND project_id = ? AND file_id = ? "
                "ORDER BY created_at ASC, tag_name ASC",
                (self._t, project_id, file_id),
            )
        except Exception:  # noqa: BLE001 - 旧库尚未应用 067
            return {}
        mapping: dict[str, list[str]] = {}
        for version_id, tag_name in rows:
            mapping.setdefault(str(version_id), []).append(str(tag_name))
        return mapping

    def add_file_version_tag(
        self, project_id: str, version_id: str, tag_name: str, created_by: str,
    ) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.projects.errors import ChangeError

        tag = str(tag_name or "").strip()
        if not tag:
            raise ChangeError("标签名不能为空", status_code=400, code="invalid_tag_name")
        if len(tag) > 64:
            raise ChangeError("标签名不能超过 64 个字符", status_code=400, code="invalid_tag_name")
        self._baseline_if_needed(project_id)
        rows = self.db.query(
            "SELECT file_id, legacy_unlinked FROM project_file_version "
            "WHERE tenant_id = ? AND project_id = ? AND id = ?",
            (self._t, project_id, version_id),
        )
        if not rows:
            raise ChangeError("版本不存在", status_code=404, code="version_not_found")
        file_id = str(rows[0][0] or "")
        if not file_id or int(rows[0][1] or 0):
            raise ChangeError(
                "历史遗留快照不支持版本标签", status_code=400, code="legacy_version_unsupported",
            )
        existing = self.db.query(
            "SELECT id, version_id FROM artifact_version_tag "
            "WHERE tenant_id = ? AND project_id = ? AND file_id = ? AND tag_name = ?",
            (self._t, project_id, file_id, tag),
        )
        if existing:
            if str(existing[0][1]) == version_id:
                return {
                    "detail": "ok", "created": False,
                    "tag": {
                        "id": str(existing[0][0]), "version_id": version_id,
                        "file_id": file_id, "tag_name": tag, "created_by": created_by,
                    },
                }
            raise ChangeError(
                f"标签「{tag}」已存在于该文件的其他版本",
                status_code=409, code="tag_conflict",
                details={"tag_name": tag, "version_id": str(existing[0][1])},
            )
        tag_id = uuid.uuid4().hex
        now = now_iso()
        self.db.execute(
            "INSERT INTO artifact_version_tag "
            "(id, tenant_id, project_id, file_id, version_id, tag_name, created_by, created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (tag_id, self._t, project_id, file_id, version_id, tag, created_by or "", now),
        )
        return {
            "detail": "ok", "created": True,
            "tag": {
                "id": tag_id, "version_id": version_id, "file_id": file_id,
                "tag_name": tag, "created_by": created_by or "", "created_at": now,
            },
        }

    def remove_file_version_tag(
        self, project_id: str, version_id: str, tag_name: str,
    ) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.projects.errors import ChangeError

        tag = str(tag_name or "").strip()
        if not tag:
            raise ChangeError("标签名不能为空", status_code=400, code="invalid_tag_name")
        rows = self.db.query(
            "SELECT id, file_id FROM artifact_version_tag "
            "WHERE tenant_id = ? AND project_id = ? AND version_id = ? AND tag_name = ?",
            (self._t, project_id, version_id, tag),
        )
        if not rows:
            raise ChangeError("标签不存在", status_code=404, code="tag_not_found")
        cur = self.db.execute(
            "DELETE FROM artifact_version_tag WHERE tenant_id = ? AND id = ?",
            (self._t, str(rows[0][0])),
        )
        return {
            "detail": "ok", "removed": int(cur.rowcount if cur else 0),
            "version_id": version_id, "file_id": str(rows[0][1] or ""), "tag_name": tag,
        }

    def delete_file_version(self, project_id: str, version_id: str) -> dict[str, Any]:
        """用户手动删除单个历史版本；最新/当前版本受保护不可删除。"""
        from cangqing_product.runtime.kernel.projects.errors import ChangeError

        self._baseline_if_needed(project_id)
        rows = self.db.query(
            "SELECT id, file_id, path, revision_no, storage_rel, legacy_unlinked "
            "FROM project_file_version WHERE tenant_id = ? AND project_id = ? AND id = ?",
            (self._t, project_id, version_id),
        )
        if not rows:
            raise ChangeError(
                "版本不存在或已被清理", status_code=404, code="version_not_found",
            )
        file_id = str(rows[0][1] or "")
        path = str(rows[0][2] or "")
        rev_no = rows[0][3]
        storage_rel = str(rows[0][4] or "")
        protected = False
        if file_id:
            latest = self.db.query(
                "SELECT id FROM project_file_version "
                "WHERE tenant_id = ? AND project_id = ? AND file_id = ? "
                "ORDER BY revision_no DESC, created_at DESC, id DESC LIMIT 1",
                (self._t, project_id, file_id),
            )
            if latest and str(latest[0][0]) == version_id:
                protected = True
            live = self.db.query(
                "SELECT revision_no FROM project_file "
                "WHERE tenant_id = ? AND project_id = ? AND file_id = ?",
                (self._t, project_id, file_id),
            )
            if live and rev_no is not None and int(live[0][0] or 0) == int(rev_no):
                protected = True
        else:
            latest = self.db.query(
                "SELECT id FROM project_file_version "
                "WHERE tenant_id = ? AND project_id = ? AND file_id IS NULL AND path = ? "
                "ORDER BY created_at DESC, id DESC LIMIT 1",
                (self._t, project_id, path),
            )
            if latest and str(latest[0][0]) == version_id:
                protected = True
        if protected:
            raise ChangeError(
                "最新版本不可删除，只能保留最新一版",
                status_code=409, code="latest_version_protected",
            )
        self.db.execute(
            "DELETE FROM artifact_version_tag "
            "WHERE tenant_id = ? AND project_id = ? AND version_id = ?",
            (self._t, project_id, version_id),
        )
        cur = self.db.execute(
            "DELETE FROM project_file_version WHERE tenant_id = ? AND id = ?",
            (self._t, version_id),
        )
        removed_blob = False
        if storage_rel:
            try:
                blobs = BlobStore(self.root)
                refs = blobs.referenced_rels(self.db, self._t, project_id)
                if storage_rel.startswith(".blobs/"):
                    rel = storage_rel
                elif len(storage_rel) == 64 and "/" not in storage_rel:
                    rel = blob_rel(storage_rel)
                else:
                    rel = storage_rel
                if rel not in refs:
                    target = (self.root / rel).resolve()
                    root_resolved = self.root.resolve()
                    if (
                        (target == root_resolved or root_resolved in target.parents)
                        and target.is_file()
                    ):
                        target.unlink()
                        removed_blob = True
            except Exception:  # noqa: BLE001 - Blob 物理清理失败不影响元数据删除
                pass
        return {
            "detail": "ok",
            "deleted": int(cur.rowcount or 0) if cur is not None else 0,
            "version_id": version_id,
            "file_id": file_id,
            "path": path,
            "revision_no": int(rev_no) if rev_no is not None else None,
            "removed_blob": removed_blob,
        }

    def _legacy_versions(self, project_id: str, rel_path: str | None = None) -> list[dict[str, Any]]:
        params: list[Any] = [self._t, project_id]
        where = "tenant_id = ? AND project_id = ? AND legacy_unlinked = 1"
        if rel_path:
            where += " AND path = ?"
            params.append(self._safe_rel(rel_path))
        rows = self.db.query(
            "SELECT id, path, size, sha256, content_type, created_at, COALESCE(cleaned, 0) "
            f"FROM project_file_version WHERE {where} ORDER BY created_at DESC",
            tuple(params),
        )
        return [
            {
                "id": str(r[0]), "version_id": str(r[0]), "path": r[1],
                "size": int(r[2]), "sha256": r[3], "content_type": r[4],
                "created_at": str(r[5]), "legacy_unlinked": True,
                "cleaned": bool(r[6]),
            }
            for r in rows
        ]

    def version_path(self, project_id: str, version_id: str) -> Path:
        rows = self.db.query(
            "SELECT storage_rel, COALESCE(cleaned, 0) FROM project_file_version "
            "WHERE project_id = ? AND id = ? AND tenant_id = ?",
            (project_id, version_id, self._t),
        )
        if not rows:
            raise ProjectError("版本不存在或已被清理")
        if int(rows[0][1] or 0):
            raise ProjectError("版本文件已被清理")
        rel = str(rows[0][0] or "")
        candidates = [self.root / rel, self.root / ".versions" / rel]
        for candidate in candidates:
            try:
                resolved = candidate.resolve()
            except OSError:
                continue
            root_resolved = self.root.resolve()
            if root_resolved != resolved and root_resolved not in resolved.parents:
                continue
            if resolved.is_file():
                return resolved
        raise ProjectError("版本文件已被清理")

    def list_files(self, project_id: str) -> list[dict[str, Any]]:
        self._baseline_if_needed(project_id)
        rows = self.db.query(
            "SELECT path, size, sha256, content_type, created_at, file_id, revision_no, updated_at "
            "FROM project_file WHERE project_id = ? AND tenant_id = ? ORDER BY path ASC",
            (project_id, self._t),
        )
        return [
            {
                "path": r[0], "size": int(r[1]), "sha256": r[2], "content_type": r[3],
                "created_at": str(r[4]), "file_id": str(r[5] or ""),
                "revision_no": int(r[6] or 1), "updated_at": str(r[7] or r[4]),
            }
            for r in rows
        ]

    def file_path(self, project_id: str, rel_path: str) -> Path:
        project = self.get(project_id, include_archived=True)
        if project is None:
            raise ProjectError("项目不存在")
        rel = self._safe_rel(rel_path)
        base = (self.root / project_id).resolve()
        target = (base / rel).resolve()
        if base not in target.parents or not target.is_file():
            raise ProjectError(f"文件不存在: {rel}")
        return target

    def read_text(self, project_id: str, rel_path: str, max_bytes: int = 200_000) -> dict[str, Any]:
        project = self.get(project_id, include_archived=True)
        if project is None:
            raise ProjectError("项目不存在")
        rel = self._safe_rel(rel_path)
        base = (self.root / project_id).resolve()
        target = (base / rel).resolve()
        if base not in target.parents:
            raise ProjectError("文件路径越界")
        if not target.is_file():
            raise ProjectError(f"文件不存在: {rel}")
        raw = target.read_bytes()
        if len(raw) > max_bytes:
            raise ProjectError(f"文件超过 {max_bytes // 1024}KB，不能直接读取")
        for enc in ("utf-8", "utf-8-sig", "gb18030"):
            try:
                return {"path": rel, "text": raw.decode(enc), "size": len(raw)}
            except UnicodeDecodeError:
                continue
        raise ProjectError("文件不是可读文本（二进制文件请先下载）")

    def extract_text_bytes(
        self, raw: bytes, rel_path: str, max_chars: int = 200_000, offset: int = 0,
    ) -> dict[str, Any]:
        """把文件字节抽取为文本（正式文件与 staging 有效版本共用）。"""
        rel = self._safe_rel(rel_path)
        suffix = PurePosixPath(rel).suffix.lower()
        if len(raw) > 20 * 1024 * 1024:
            raise ProjectError("附件超过 20MB，不能直接解析")
        text = ""
        if suffix in TEXT_CONTENT_SUFFIXES:
            for enc in ("utf-8", "utf-8-sig", "gb18030"):
                try:
                    text = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if not text:
                raise ProjectError("文本编码无法识别")
        elif suffix == ".pdf":
            from io import BytesIO

            from pypdf import PdfReader

            reader = PdfReader(BytesIO(raw))
            text = "\n".join((page.extract_text() or "") for page in reader.pages[:80])
        elif suffix == ".docx":
            from io import BytesIO

            from docx import Document

            document = Document(BytesIO(raw))
            parts = [p.text for p in document.paragraphs if p.text.strip()]
            for table in document.tables:
                for row in table.rows:
                    parts.append("\t".join(cell.text.strip() for cell in row.cells))
            text = "\n".join(parts)
        elif suffix == ".xlsx":
            from io import BytesIO

            from openpyxl import load_workbook

            workbook = load_workbook(BytesIO(raw), read_only=True, data_only=True)
            lines: list[str] = []
            for sheet in workbook.worksheets:
                lines.append(f"## {sheet.title}")
                for row in sheet.iter_rows(values_only=True):
                    values = [str(value) if value is not None else "" for value in row]
                    if any(values):
                        lines.append("\t".join(values))
            text = "\n".join(lines)
        else:
            raise ProjectError(f"暂不支持解析 {suffix or '该格式'}，请下载后处理")
        text = text.strip()
        total_chars = len(text)
        start = max(0, int(offset))
        segment = text[start:start + max(0, int(max_chars))]
        truncated = start + len(segment) < total_chars
        next_offset = start + len(segment) if truncated else None
        if truncated:
            segment += (
                f"\n…（内容过长已截断：本次返回 {len(segment)} 字符，"
                f"全文共 {total_chars} 字符；可带 offset={next_offset} 继续读取）"
            )
        return {
            "path": rel,
            "text": segment,
            "size": len(raw),
            "format": suffix or "text",
            "total_chars": total_chars,
            "offset": start,
            "truncated": truncated,
            "next_offset": next_offset,
        }

    def extract_text(
        self,
        project_id: str,
        rel_path: str,
        max_chars: int = 200_000,
        offset: int = 0,
    ) -> dict[str, Any]:
        """把常见附件抽取为文本，供项目会话里的员工读取。

        支持：txt/md/csv/json、PDF、DOCX、XLSX。其他格式请下载后处理。
        """
        project = self.get(project_id, include_archived=True)
        if project is None:
            raise ProjectError("项目不存在")
        rel = self._safe_rel(rel_path)
        target = (self.root / project_id / rel).resolve()
        base = (self.root / project_id).resolve()
        if base not in target.parents or not target.is_file():
            raise ProjectError(f"文件不存在: {rel}")
        raw = target.read_bytes()
        return self.extract_text_bytes(raw, rel, max_chars=max_chars, offset=offset)

    def delete_file(
        self, project_id: str, rel_path: str, *, actor: str | None = None,
        apply_id: str | None = None, change_set_id: str | None = None,
        summary: str | None = None,
    ) -> bool:
        rel = self._safe_rel(rel_path)
        self._baseline_if_needed(project_id)
        row = self.db.query(
            "SELECT id, file_id, revision_no, size, sha256, content_type FROM project_file "
            "WHERE project_id = ? AND path = ? AND tenant_id = ?",
            (project_id, rel, self._t),
        )
        if not row:
            return False
        rec = row[0]
        row_id = str(rec[0])
        file_id = str(rec[1] or row_id)
        old_sha = str(rec[4])
        old_size = int(rec[3] or 0)
        ctype = str(rec[5] or "application/octet-stream")
        revision_no = int(rec[2] or 1) + 1
        target = self._formal_path(project_id, rel)
        # 保留删除前内容 Blob
        storage_rel = blob_rel(old_sha)
        if target.is_file():
            try:
                payload = target.read_bytes()
                actual_sha, actual_rel = self.blobs.put(payload)
                old_sha, storage_rel = actual_sha, actual_rel
                old_size = len(payload)
            except OSError:
                pass
        now = now_iso()
        with self.db.transaction():
            self.db.execute(
                "DELETE FROM project_file WHERE id = ? AND tenant_id = ?",
                (row_id, self._t),
            )
            self._insert_version_record(
                project_id=project_id, file_id=file_id, revision_no=revision_no, path=rel,
                previous_path=None, size=old_size, sha256=old_sha, content_type=ctype,
                storage_rel=storage_rel, deleted=1, change_type="deleted", source="upload",
                change_set_id=change_set_id, actor=actor, summary=summary, created_at=now,
            )
            create_project_revision(
                self.db, tenant_id=self._t, project_id=project_id, source="delete",
                change_set_id=change_set_id, apply_id=apply_id, actor=actor,
                summary=summary or f"删除 {rel}",
            )
        if target.is_file():
            target.unlink(missing_ok=True)
        self._purge_knowledge_documents(project_id, rel)
        self.touch(project_id)
        return True

    def zip_path(self, project_id: str) -> Path:
        project = self.get(project_id, include_archived=True)
        if project is None:
            raise ProjectError("项目不存在")
        base = self.root / project_id
        out = self.root / f".{project_id}.zip"
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
            for file in sorted(base.rglob("*")):
                if file.is_file() and not file.is_symlink():
                    zf.write(file, file.relative_to(base).as_posix())
        return out

    def delete_project_dir(self, project_id: str) -> None:
        shutil.rmtree(self.root / project_id, ignore_errors=True)
        shutil.rmtree(self.root / ".versions" / project_id, ignore_errors=True)
        try:
            (self.root / f".{project_id}.zip").unlink(missing_ok=True)
        except OSError:
            pass
