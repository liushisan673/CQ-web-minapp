"""定时任务仓储：CRUD、到期领取、运行记录、调度租约。"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from cangqing_product.runtime.kernel.projects import ProjectStore, ProjectError
from cangqing_product.runtime.kernel.scheduler.cron import (
    CronError,
    describe_cron,
    next_run,
    parse_timezone,
    validate_cron,
)
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.tenant import normalize_tenant_id

_COLUMNS = (
    "id, name, project_id, employee_id, prompt, cron, timezone, enabled, "
    "session_id, next_run_at, last_run_at, last_status, last_error, "
    "created_by, created_at, updated_at, target_channel, target_chat_id, "
    "target_account_id, tenant_id"
)

_STATUSES = ("ok", "error", "running")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None = None) -> str:
    return (value or _now()).isoformat()


def _utc_iso(value: datetime) -> str:
    """统一存 UTC：避免带 +08:00 的 ISO 与 UTC ISO 字符串比较出错。"""
    return value.astimezone(timezone.utc).isoformat()


def _row(row: tuple) -> dict[str, Any]:
    keys = [name.strip() for name in _COLUMNS.split(",")]
    item = dict(zip(keys, row))
    item["enabled"] = bool(item.get("enabled"))
    item["cron_text"] = describe_cron(item.get("cron") or "")
    item["employee_id"] = item.get("employee_id") or None
    item["target_channel"] = item.get("target_channel") or None
    item["target_chat_id"] = item.get("target_chat_id") or None
    item["target_account_id"] = item.get("target_account_id") or None
    return item


class ScheduleError(ValueError):
    """定时任务参数非法。"""


class ScheduleStore:
    def __init__(self, db: Database, tenant_id: str | None = None) -> None:
        self.db = db
        self.tenant_id = normalize_tenant_id(
            tenant_id if tenant_id is not None else db.tenant_id
        )
        self.projects = ProjectStore(db, tenant_id=self.tenant_id)

    def for_tenant(self, tenant_id: str) -> "ScheduleStore":
        return ScheduleStore(self.db.for_tenant(tenant_id), tenant_id=tenant_id)

    # ------------------------------------------------------------------ 查询
    def list(self, project_id: str | None = None) -> list[dict[str, Any]]:
        if project_id:
            rows = self.db.query(
                f"SELECT {_COLUMNS} FROM schedule "
                "WHERE tenant_id = ? AND project_id = ? ORDER BY created_at DESC",
                (self.tenant_id, project_id),
            )
        else:
            rows = self.db.query(
                f"SELECT {_COLUMNS} FROM schedule WHERE tenant_id = ? "
                "ORDER BY created_at DESC",
                (self.tenant_id,),
            )
        return [_row(row) for row in rows]

    def get(self, schedule_id: str) -> dict[str, Any] | None:
        rows = self.db.query(
            f"SELECT {_COLUMNS} FROM schedule WHERE id = ? AND tenant_id = ?",
            (schedule_id, self.tenant_id),
        )
        return _row(rows[0]) if rows else None

    # ------------------------------------------------------------------ 写入
    def _validate(
        self,
        *,
        project_id: str,
        employee_id: str | None,
        cron: str,
        timezone_name: str,
        name: str,
        prompt: str,
    ) -> str:
        if not str(name or "").strip():
            raise ScheduleError("任务名称不能为空")
        if not str(prompt or "").strip():
            raise ScheduleError("提示词不能为空")
        if self.projects.get(project_id) is None:
            raise ScheduleError("项目不存在")
        if employee_id:
            rows = self.db.query(
                "SELECT status FROM employee WHERE id = ? AND tenant_id = ?",
                (employee_id, self.tenant_id),
            )
            if not rows:
                raise ScheduleError("执行者不存在")
            if str(rows[0][0]) != "active":
                raise ScheduleError("执行者未上岗")
        try:
            validate_cron(cron)
            parse_timezone(timezone_name)
        except CronError as exc:
            raise ScheduleError(str(exc)) from exc
        return " ".join(str(cron).split())

    @staticmethod
    def _validate_target(
        target_channel: str | None, target_chat_id: str | None,
    ) -> tuple[str | None, str | None]:
        """推送目标：渠道与会话 ID 必须成对出现。"""
        channel = str(target_channel or "").strip() or None
        chat_id = str(target_chat_id or "").strip() or None
        if bool(channel) != bool(chat_id):
            raise ScheduleError("推送目标需同时填写渠道与会话 ID")
        return channel, chat_id

    def create(
        self,
        *,
        name: str,
        project_id: str,
        prompt: str,
        cron: str,
        timezone_name: str = "Asia/Shanghai",
        employee_id: str | None = None,
        enabled: bool = True,
        created_by: str | None = None,
        target_channel: str | None = None,
        target_chat_id: str | None = None,
        target_account_id: str | None = None,
    ) -> dict[str, Any]:
        cron = self._validate(
            project_id=project_id, employee_id=employee_id,
            cron=cron, timezone_name=timezone_name, name=name, prompt=prompt,
        )
        target_channel, target_chat_id = self._validate_target(
            target_channel, target_chat_id
        )
        schedule_id = str(uuid.uuid4())
        now = _now()
        upcoming = next_run(cron, now, timezone_name)
        self.db.execute(
            "INSERT INTO schedule (id, name, project_id, employee_id, prompt, cron, "
            "timezone, enabled, session_id, next_run_at, last_run_at, last_status, "
            "last_error, created_by, created_at, updated_at, target_channel, "
            "target_chat_id, target_account_id, tenant_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                schedule_id, name.strip(), project_id, employee_id, prompt, cron,
                timezone_name, 1 if enabled else 0, None,
                _utc_iso(upcoming) if upcoming else None,
                None, None, None, created_by, now.isoformat(), now.isoformat(),
                target_channel, target_chat_id,
                str(target_account_id or "").strip() or None,
                self.tenant_id,
            ),
        )
        return self.get(schedule_id) or {}

    def update(self, schedule_id: str, **fields: Any) -> dict[str, Any]:
        current = self.get(schedule_id)
        if current is None:
            raise ScheduleError("任务不存在")
        name = str(fields.get("name", current["name"]))
        prompt = str(fields.get("prompt", current["prompt"]))
        cron = str(fields.get("cron", current["cron"]))
        timezone_name = str(fields.get("timezone", current["timezone"]))
        employee_id = fields.get("employee_id", current["employee_id"])
        enabled = bool(fields.get("enabled", current["enabled"]))
        target_channel, target_chat_id = self._validate_target(
            fields.get("target_channel", current.get("target_channel")),
            fields.get("target_chat_id", current.get("target_chat_id")),
        )
        target_account_id = fields.get(
            "target_account_id", current.get("target_account_id")
        )
        cron = self._validate(
            project_id=current["project_id"], employee_id=employee_id,
            cron=cron, timezone_name=timezone_name, name=name, prompt=prompt,
        )
        now = _now()
        needs_next = (
            cron != current["cron"]
            or timezone_name != current["timezone"]
            or enabled != current["enabled"]
            or not current.get("next_run_at")
        )
        upcoming = next_run(cron, now, timezone_name) if needs_next else None
        self.db.execute(
            "UPDATE schedule SET name = ?, employee_id = ?, prompt = ?, cron = ?, "
            "timezone = ?, enabled = ?, next_run_at = ?, updated_at = ?, "
            "target_channel = ?, target_chat_id = ?, target_account_id = ? "
            "WHERE id = ? AND tenant_id = ?",
            (
                name.strip(), employee_id, prompt, cron, timezone_name,
                1 if enabled else 0,
                _utc_iso(upcoming) if (needs_next and upcoming) else (
                    None if needs_next else current.get("next_run_at")
                ),
                now.isoformat(),
                target_channel, target_chat_id,
                str(target_account_id or "").strip() or None,
                schedule_id, self.tenant_id,
            ),
        )
        return self.get(schedule_id) or {}

    def delete(self, schedule_id: str) -> bool:
        self.db.execute(
            "DELETE FROM schedule_run WHERE schedule_id = ? AND tenant_id = ?",
            (schedule_id, self.tenant_id),
        )
        cur = self.db.execute(
            "DELETE FROM schedule WHERE id = ? AND tenant_id = ?",
            (schedule_id, self.tenant_id),
        )
        return bool(getattr(cur, "rowcount", 0))

    def run_now(self, schedule_id: str) -> dict[str, Any]:
        """立即执行：把下次时间置为当前时间，由调度循环下一 tick 领取。"""
        item = self.get(schedule_id)
        if item is None:
            raise ScheduleError("任务不存在")
        now = _iso()
        self.db.execute(
            "UPDATE schedule SET next_run_at = ?, last_status = NULL, "
            "last_error = NULL, enabled = 1, updated_at = ? "
            "WHERE id = ? AND tenant_id = ?",
            (now, now, schedule_id, self.tenant_id),
        )
        return self.get(schedule_id) or {}

    # ------------------------------------------------------------------ 触发
    def due(
        self, now: str | None = None, limit: int = 20, *, all_tenants: bool = False,
    ) -> list[dict[str, Any]]:
        where = "enabled = 1 AND next_run_at IS NOT NULL AND next_run_at <= ?"
        params: list[Any] = [now or _iso(), int(limit)]
        if not all_tenants:
            where = f"tenant_id = ? AND {where}"
            params = [self.tenant_id, now or _iso(), int(limit)]
        rows = self.db.query(
            f"SELECT {_COLUMNS} FROM schedule WHERE {where} "
            "ORDER BY next_run_at ASC LIMIT ?",
            tuple(params),
        )
        return [_row(row) for row in rows]

    def claim(
        self,
        schedule_id: str,
        expected_next: str,
        next_at: str | None,
        now: str | None = None,
    ) -> bool:
        """原子领取一次到期执行；并发下只有一个调用方成功。"""
        moment = now or _iso()
        cur = self.db.execute(
            "UPDATE schedule SET next_run_at = ?, last_run_at = ?, "
            "last_status = 'running', last_error = NULL, updated_at = ? "
            "WHERE id = ? AND tenant_id = ? AND enabled = 1 AND next_run_at = ?",
            (next_at, moment, moment, schedule_id, self.tenant_id, expected_next),
        )
        return getattr(cur, "rowcount", 0) == 1

    def finish(self, schedule_id: str, status: str, error: str | None = None) -> None:
        if status not in _STATUSES:
            status = "error"
        self.db.execute(
            "UPDATE schedule SET last_status = ?, last_error = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ?",
            (status, (error or "")[:2000] or None, _iso(), schedule_id, self.tenant_id),
        )

    def set_session(self, schedule_id: str, session_id: str) -> None:
        self.db.execute(
            "UPDATE schedule SET session_id = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ?",
            (session_id, _iso(), schedule_id, self.tenant_id),
        )

    # -------------------------------------------------------------- 运行记录
    def start_run(self, schedule_id: str, session_id: str) -> str:
        run_id = str(uuid.uuid4())
        self.db.execute(
            "INSERT INTO schedule_run (id, schedule_id, session_id, status, "
            "started_at, tenant_id) VALUES (?,?,?,?,?,?)",
            (run_id, schedule_id, session_id, "running", _iso(), self.tenant_id),
        )
        return run_id

    def finish_run(self, run_id: str, status: str, error: str | None = None) -> None:
        self.db.execute(
            "UPDATE schedule_run SET status = ?, finished_at = ?, error = ? "
            "WHERE id = ? AND tenant_id = ?",
            (status, _iso(), (error or "")[:2000] or None, run_id, self.tenant_id),
        )

    def runs(self, schedule_id: str, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id, schedule_id, session_id, status, started_at, finished_at, error "
            "FROM schedule_run WHERE schedule_id = ? AND tenant_id = ? "
            "ORDER BY started_at DESC LIMIT ?",
            (schedule_id, self.tenant_id, int(limit)),
        )
        keys = ("id", "schedule_id", "session_id", "status",
                "started_at", "finished_at", "error")
        return [dict(zip(keys, row)) for row in rows]

    # ------------------------------------------------------------------ 租约
    def acquire_lease(self, owner: str, ttl_seconds: int = 60) -> bool:
        now = _now()
        expires = _iso(now + timedelta(seconds=max(5, ttl_seconds)))
        now_iso = now.isoformat()
        self.db.execute(
            "INSERT INTO scheduler_lease (id, owner, expires_at) "
            "VALUES ('scheduler', ?, ?) ON CONFLICT (id) DO NOTHING",
            (owner, expires),
        )
        rows = self.db.query(
            "SELECT owner, expires_at FROM scheduler_lease WHERE id = 'scheduler'"
        )
        if not rows:
            return False
        current_owner, current_expires = str(rows[0][0]), str(rows[0][1])
        if current_owner == owner:
            self.db.execute(
                "UPDATE scheduler_lease SET expires_at = ? WHERE id = 'scheduler'",
                (expires,),
            )
            return True
        if current_expires <= now_iso:
            cur = self.db.execute(
                "UPDATE scheduler_lease SET owner = ?, expires_at = ? "
                "WHERE id = 'scheduler' AND expires_at = ?",
                (owner, expires, current_expires),
            )
            return getattr(cur, "rowcount", 0) == 1
        return False

    def release_lease(self, owner: str) -> None:
        self.db.execute(
            "DELETE FROM scheduler_lease WHERE id = 'scheduler' AND owner = ?",
            (owner,),
        )
