"""项目级跨进程读写租约锁 + fencing token（§7.4.2）。

实现约束：
- 使用独立短事务 / 独立 Database 句柄，不嵌套业务请求事务；
- SQLite 使用 `BEGIN IMMEDIATE` 串行化锁状态变更，短 busy_timeout + 重试等待，
  异步入口用 `asyncio.sleep` 让出事件循环；
- PostgreSQL 在同一事务连接内对 `project_lock` 门户行 `SELECT ... FOR UPDATE`；
- 每次授予新写租约递增 `fence_token`；写提交必须在业务事务内校验 fence。
"""

from __future__ import annotations

import asyncio
import os
import socket
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from cangqing_product.runtime.kernel.projects import config
from cangqing_product.runtime.kernel.projects.errors import (
    FenceMismatch,
    ProjectLockBusy,
    ProjectLockTimeout,
)
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.tenant import resolve_tenant_id

#: 单次锁事务的 SQLite busy 超时（毫秒）；等待由重试循环控制，避免阻塞事件循环。
_ATTEMPT_BUSY_TIMEOUT_MS = 150


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def _default_owner() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


class _RetryBusy(Exception):
    """单次获取尝试遇到竞争/锁竞争，需等待后重试。"""


@dataclass
class Lease:
    id: str
    tenant_id: str
    project_id: str
    mode: str
    token: str
    fence_token: int | None
    owner: str
    expires_at: str
    created_at: str
    url: str
    lost: bool = False
    _last_renew: float = field(default_factory=time.monotonic)
    _heartbeat_task: asyncio.Task | None = None

    def _db(self) -> Database:
        # 续租/释放允许等待既有短事务提交，避免瞬时锁竞争被误判为租约丢失
        return Database(self.url, tenant_id=self.tenant_id, busy_timeout_ms=5000)

    def to_dict(self) -> dict:
        return {
            "id": self.id, "project_id": self.project_id, "mode": self.mode,
            "token": self.token, "fence_token": self.fence_token,
            "owner": self.owner, "expires_at": self.expires_at,
        }

    def renew(self, *, ttl: float | None = None) -> bool:
        """续租；写租约同时校验 fence_token 未变。失败标记 lost 并返回 False。"""
        ttl = config.lock_ttl_seconds() if ttl is None else float(ttl)
        db = self._db()
        try:
            now = _now()
            new_exp = _iso(now + timedelta(seconds=ttl))
            now_iso = _iso(now)
            with db.transaction():
                if db.backend == "postgresql":
                    rows = db.query(
                        "SELECT fence_token FROM project_lock "
                        "WHERE tenant_id = ? AND project_id = ? FOR UPDATE",
                        (self.tenant_id, self.project_id),
                    )
                else:
                    rows = db.query(
                        "SELECT fence_token FROM project_lock "
                        "WHERE tenant_id = ? AND project_id = ?",
                        (self.tenant_id, self.project_id),
                    )
                if not rows:
                    self.lost = True
                    return False
                if self.mode == "write":
                    if self.fence_token is None or int(rows[0][0]) != int(self.fence_token):
                        self.lost = True
                        return False
                cur = db.execute(
                    "UPDATE project_lock_lease SET expires_at = ?, last_heartbeat_at = ? "
                    "WHERE token = ? AND tenant_id = ? AND project_id = ? "
                    "AND mode = ? AND expires_at > ?",
                    (
                        new_exp, now_iso, self.token, self.tenant_id,
                        self.project_id, self.mode, now_iso,
                    ),
                )
                if not cur or not cur.rowcount:
                    self.lost = True
                    return False
            self.expires_at = new_exp
            self._last_renew = time.monotonic()
            return True
        except Exception:
            self.lost = True
            return False
        finally:
            db.close()

    def release(self) -> None:
        db = self._db()
        try:
            db.execute(
                "DELETE FROM project_lock_lease WHERE token = ? AND tenant_id = ? "
                "AND project_id = ?",
                (self.token, self.tenant_id, self.project_id),
            )
        except Exception:
            pass
        finally:
            db.close()

    def maybe_renew(self, *, force: bool = False) -> bool:
        """按 TTL/3 懒续租；force=True 立即续租并校验租约。"""
        if self.lost:
            return False
        if force or (time.monotonic() - self._last_renew) >= config.lock_heartbeat_interval():
            return self.renew()
        return True

    def check(self) -> None:
        """校验租约仍有效（可能触发续租）；失效抛 LockLost 子类。"""
        if not self.maybe_renew(force=False):
            if self.fence_token is not None:
                raise FenceMismatch("项目写租约已失效（fence 已变化或租约过期）")
            raise ProjectLockBusy("项目读租约已失效")
        if self.lost:
            raise FenceMismatch("项目写租约已失效")

    async def start_heartbeat(self) -> None:
        if self._heartbeat_task is not None and not self._heartbeat_task.done():
            return
        interval = config.lock_heartbeat_interval()

        async def _beat() -> None:
            while not self.lost:
                await asyncio.sleep(interval)
                if self.lost:
                    break
                ok = await asyncio.to_thread(self.renew)
                if not ok:
                    self.lost = True
                    break

        self._heartbeat_task = asyncio.create_task(_beat())

    async def stop_heartbeat(self) -> None:
        task = self._heartbeat_task
        self._heartbeat_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def release_async(self) -> None:
        await self.stop_heartbeat()
        await asyncio.to_thread(self.release)


class ProjectLock:
    """基于数据库表的项目级读写租约锁。

    所有锁状态变更都先锁定 `project_lock` 门户行（SQLite 由 BEGIN IMMEDIATE
    全局串行，PG 由 SELECT ... FOR UPDATE 行锁串行），再检查有效租约。
    """

    def __init__(self, db: Database, tenant_id: str | None = None) -> None:
        self.db = db
        self.url = db.url
        self.tenant_id = resolve_tenant_id(tenant_id, db)

    def _db(self) -> Database:
        return Database(self.url, tenant_id=self.tenant_id, busy_timeout_ms=_ATTEMPT_BUSY_TIMEOUT_MS)

    # ------------------------------------------------------------- attempts
    def _attempt(
        self, project_id: str, mode: str, owner: str, ttl: float,
    ) -> Lease:
        db = self._db()
        try:
            now = _now()
            now_iso = _iso(now)
            expires = _iso(now + timedelta(seconds=ttl))
            try:
                with db.transaction():
                    if db.backend == "sqlite":
                        db.execute(
                            "INSERT OR IGNORE INTO project_lock "
                            "(tenant_id, project_id, fence_token, updated_at) VALUES (?,?,?,?)",
                            (self.tenant_id, project_id, 0, now_iso),
                        )
                        fence_row = db.query(
                            "SELECT fence_token FROM project_lock "
                            "WHERE tenant_id = ? AND project_id = ?",
                            (self.tenant_id, project_id),
                        )
                    else:  # pragma: no cover - 真实 PG 环境
                        db.execute(
                            "INSERT INTO project_lock "
                            "(tenant_id, project_id, fence_token, updated_at) VALUES (?,?,?,?) "
                            "ON CONFLICT (tenant_id, project_id) DO NOTHING",
                            (self.tenant_id, project_id, 0, now_iso),
                        )
                        fence_row = db.query(
                            "SELECT fence_token FROM project_lock "
                            "WHERE tenant_id = ? AND project_id = ? FOR UPDATE",
                            (self.tenant_id, project_id),
                        )
                    current_fence = int(fence_row[0][0]) if fence_row else 0
                    db.execute(
                        "DELETE FROM project_lock_lease WHERE tenant_id = ? "
                        "AND project_id = ? AND expires_at <= ?",
                        (self.tenant_id, project_id, now_iso),
                    )
                    if mode == "read":
                        conflicts = db.query(
                            "SELECT 1 FROM project_lock_lease WHERE tenant_id = ? "
                            "AND project_id = ? AND mode = 'write' AND expires_at > ? LIMIT 1",
                            (self.tenant_id, project_id, now_iso),
                        )
                    else:
                        conflicts = db.query(
                            "SELECT 1 FROM project_lock_lease WHERE tenant_id = ? "
                            "AND project_id = ? AND expires_at > ? LIMIT 1",
                            (self.tenant_id, project_id, now_iso),
                        )
                    if conflicts:
                        raise _RetryBusy()
                    fence: int | None = None
                    if mode == "write":
                        db.execute(
                            "UPDATE project_lock SET fence_token = fence_token + 1, "
                            "updated_at = ? WHERE tenant_id = ? AND project_id = ?",
                            (now_iso, self.tenant_id, project_id),
                        )
                        updated = db.query(
                            "SELECT fence_token FROM project_lock "
                            "WHERE tenant_id = ? AND project_id = ?",
                            (self.tenant_id, project_id),
                        )
                        fence = int(updated[0][0]) if updated else current_fence + 1
                    lease_id = uuid.uuid4().hex
                    token = uuid.uuid4().hex
                    db.execute(
                        "INSERT INTO project_lock_lease "
                        "(id, tenant_id, project_id, mode, token, fence_token, owner, "
                        "expires_at, last_heartbeat_at, created_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (
                            lease_id, self.tenant_id, project_id, mode, token, fence,
                            owner, expires, now_iso, now_iso,
                        ),
                    )
                return Lease(
                    id=lease_id, tenant_id=self.tenant_id, project_id=project_id,
                    mode=mode, token=token, fence_token=fence, owner=owner,
                    expires_at=expires, created_at=now_iso, url=self.url,
                )
            except _RetryBusy:
                raise
            except sqlite3.OperationalError as exc:
                message = str(exc).lower()
                if "locked" in message or "busy" in message:
                    raise _RetryBusy() from exc
                raise
        finally:
            db.close()

    def _wait_error(self, project_id: str, mode: str) -> ProjectLockTimeout:
        label = "写锁" if mode == "write" else "读锁"
        return ProjectLockTimeout(
            f"项目文件正在应用/恢复变更，获取项目{label}超时，请稍后重试",
            details={"project_id": project_id, "mode": mode},
        )

    def acquire(
        self, project_id: str, mode: str, *,
        wait_seconds: float | None = None, ttl: float | None = None,
        owner: str | None = None,
    ) -> Lease:
        if mode not in ("read", "write"):
            raise ValueError(f"未知锁模式: {mode}")
        wait = config.lock_wait_seconds() if wait_seconds is None else max(0.0, float(wait_seconds))
        ttl = config.lock_ttl_seconds() if ttl is None else max(0.2, float(ttl))
        owner = owner or _default_owner()
        deadline = time.monotonic() + wait
        last_error: Exception | None = None
        while True:
            try:
                return self._attempt(project_id, mode, owner, ttl)
            except _RetryBusy as exc:
                last_error = exc
            except Exception as exc:  # noqa: BLE001 - 锁表/DB 异常按普通 DB 错误失败
                if isinstance(exc, (ProjectLockBusy,)):
                    raise
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise self._wait_error(project_id, mode) from last_error
            time.sleep(min(0.05, remaining))

    async def acquire_async(
        self, project_id: str, mode: str, *,
        wait_seconds: float | None = None, ttl: float | None = None,
        owner: str | None = None,
    ) -> Lease:
        if mode not in ("read", "write"):
            raise ValueError(f"未知锁模式: {mode}")
        wait = config.lock_wait_seconds() if wait_seconds is None else max(0.0, float(wait_seconds))
        ttl = config.lock_ttl_seconds() if ttl is None else max(0.2, float(ttl))
        owner = owner or _default_owner()
        deadline = time.monotonic() + wait
        last_error: Exception | None = None
        while True:
            try:
                return await asyncio.to_thread(self._attempt, project_id, mode, owner, ttl)
            except _RetryBusy as exc:
                last_error = exc
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise self._wait_error(project_id, mode) from last_error
            await asyncio.sleep(min(0.05, remaining))

    def acquire_write(self, project_id: str, **kwargs) -> Lease:
        return self.acquire(project_id, "write", **kwargs)

    def acquire_write_async(self, project_id: str, **kwargs) -> Lease:
        return self.acquire_async(project_id, "write", **kwargs)

    def acquire_read(self, project_id: str, **kwargs) -> Lease:
        return self.acquire(project_id, "read", **kwargs)

    def acquire_read_async(self, project_id: str, **kwargs) -> Lease:
        return self.acquire_async(project_id, "read", **kwargs)

    # -------------------------------------------------------------- checks
    @staticmethod
    def assert_fence_in_tx(
        db: Database, *, tenant_id: str, project_id: str,
        token: str, fence_token: int,
    ) -> None:
        """在业务提交事务内（同一事务连接）锁定门户行并校验 fence 与租约。"""
        now_iso = _iso(_now())
        if db.backend == "postgresql":
            rows = db.query(
                "SELECT fence_token FROM project_lock "
                "WHERE tenant_id = ? AND project_id = ? FOR UPDATE",
                (tenant_id, project_id),
            )
        else:
            rows = db.query(
                "SELECT fence_token FROM project_lock "
                "WHERE tenant_id = ? AND project_id = ?",
                (tenant_id, project_id),
            )
        if not rows or int(rows[0][0]) != int(fence_token):
            raise FenceMismatch("项目 fencing token 已变化，旧写租约不能提交")
        leases = db.query(
            "SELECT 1 FROM project_lock_lease WHERE tenant_id = ? AND project_id = ? "
            "AND token = ? AND mode = 'write' AND expires_at > ? LIMIT 1",
            (tenant_id, project_id, token, now_iso),
        )
        if not leases:
            raise FenceMismatch("项目写租约已过期或已被接管，不能提交")

    def has_active_lease(self, project_id: str) -> bool:
        db = self._db()
        try:
            rows = db.query(
                "SELECT 1 FROM project_lock_lease WHERE tenant_id = ? AND project_id = ? "
                "AND expires_at > ? LIMIT 1",
                (self.tenant_id, project_id, _iso(_now())),
            )
            return bool(rows)
        finally:
            db.close()

    def ensure_project_row(self, project_id: str) -> None:
        db = self._db()
        try:
            now_iso = _iso(_now())
            if db.backend == "sqlite":
                db.execute(
                    "INSERT OR IGNORE INTO project_lock "
                    "(tenant_id, project_id, fence_token, updated_at) VALUES (?,?,?,?)",
                    (self.tenant_id, project_id, 0, now_iso),
                )
            else:  # pragma: no cover
                db.execute(
                    "INSERT INTO project_lock "
                    "(tenant_id, project_id, fence_token, updated_at) VALUES (?,?,?,?) "
                    "ON CONFLICT (tenant_id, project_id) DO NOTHING",
                    (self.tenant_id, project_id, 0, now_iso),
                )
        finally:
            db.close()
