"""租户注册表与生命周期（docs/66 B1 / docs/52 §5）。

- 状态机：``active`` → ``suspended`` → ``active``；``active/suspended`` → ``deleted``（软删除 + 保留期）。
- 未登记的租户键按 ``active`` 处理，保持开发/测试与历史数据兼容；只有登记过且状态
  非 active 的租户会被拦截。
- 停用/注销只阻止访问与登录，不物理删除数据；``retention_until`` 之后由运维另行清理。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from cangqing_product.runtime.storage.db import Database

TENANT_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
STATUS_ACTIVE = "active"
STATUS_SUSPENDED = "suspended"
STATUS_DELETED = "deleted"
DEFAULT_RETENTION_DAYS = 30


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _db() -> Database:
    # 注册表本身是全局表，按 default 句柄读写后再显式过滤 tenant_id。
    return Database(tenant_id="default")


def valid_tenant_id(tenant_id: str) -> bool:
    return bool(TENANT_ID_RE.match(tenant_id or ""))


def get_tenant(tenant_id: str) -> dict[str, Any] | None:
    rows = _db().query(
        "SELECT tenant_id, name, status, plan, data_plane, note, created_at, "
        "updated_at, suspended_at, deleted_at, retention_until "
        "FROM tenant WHERE tenant_id = ?",
        (tenant_id,),
    )
    if not rows:
        return None
    row = rows[0]
    return {
        "tenant_id": row[0], "name": row[1], "status": row[2], "plan": row[3],
        "data_plane": row[4], "note": row[5],
        "created_at": row[6], "updated_at": row[7],
        "suspended_at": row[8], "deleted_at": row[9], "retention_until": row[10],
    }


def list_tenants() -> list[dict[str, Any]]:
    rows = _db().query(
        "SELECT tenant_id, name, status, plan, data_plane, note, created_at, "
        "updated_at, suspended_at, deleted_at, retention_until "
        "FROM tenant ORDER BY created_at, tenant_id"
    )
    return [
        {
            "tenant_id": r[0], "name": r[1], "status": r[2], "plan": r[3],
            "data_plane": r[4], "note": r[5],
            "created_at": r[6], "updated_at": r[7],
            "suspended_at": r[8], "deleted_at": r[9], "retention_until": r[10],
        }
        for r in rows
    ]


def block_reason(tenant_id: str | None) -> str | None:
    """返回拦截原因（``suspended`` / ``deleted``）；None 表示允许访问。

    未登记租户放行；注册表不可用（未迁移）同样放行，避免升级期间全站不可用。
    """
    if not tenant_id:
        return None
    try:
        tenant = get_tenant(tenant_id)
    except Exception:  # noqa: BLE001 - 未迁移时保持可用
        return None
    if tenant is None:
        return None
    status = str(tenant["status"])
    if status == STATUS_SUSPENDED:
        return STATUS_SUSPENDED
    if status == STATUS_DELETED:
        return STATUS_DELETED
    return None


def provision(
    tenant_id: str, name: str = "", *, plan: str = "standard",
    data_plane: str = "shared", note: str = "",
) -> dict[str, Any]:
    """登记租户；重复登记返回 ``ValueError``（由调用方转 409）。"""
    tenant_id = (tenant_id or "").strip()
    if not valid_tenant_id(tenant_id):
        raise ValueError("租户标识只能包含字母、数字、点、下划线和短横线（1-64 位）")
    db = _db()
    if get_tenant(tenant_id) is not None:
        raise ValueError("租户已存在")
    now = _now()
    db.execute(
        "INSERT INTO tenant (tenant_id, name, status, plan, data_plane, note, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (tenant_id, name or tenant_id, STATUS_ACTIVE, plan, data_plane, note,
         now.isoformat(), now.isoformat()),
    )
    return get_tenant(tenant_id) or {}


def _update_status(
    tenant_id: str, status: str, *, extra_sql: str = "", extra_params: tuple = (),
) -> None:
    now = _now().isoformat()
    _db().execute(
        f"UPDATE tenant SET status = ?, updated_at = ?{extra_sql} WHERE tenant_id = ?",
        (status, now, *extra_params, tenant_id),
    )


def suspend(tenant_id: str) -> None:
    _update_status(
        tenant_id, STATUS_SUSPENDED,
        extra_sql=", suspended_at = ?", extra_params=(_now().isoformat(),),
    )


def resume(tenant_id: str) -> None:
    _update_status(
        tenant_id, STATUS_ACTIVE,
        extra_sql=", suspended_at = NULL, deleted_at = NULL, retention_until = NULL",
    )


def soft_delete(tenant_id: str, retention_days: int = DEFAULT_RETENTION_DAYS) -> None:
    now = _now()
    _update_status(
        tenant_id, STATUS_DELETED,
        extra_sql=", deleted_at = ?, retention_until = ?",
        extra_params=(now.isoformat(),
                      (now + timedelta(days=retention_days)).isoformat()),
    )


def demote_other_admins(tenant_id: str, keep_username: str) -> int:
    """移交时把该租户其余管理员降为成员，保留至少一个可用管理员。"""
    cur = _db().execute(
        "UPDATE auth_user SET role = 'member', updated_at = ? "
        "WHERE tenant_id = ? AND role = 'admin' AND username <> ?",
        (_now().isoformat(), tenant_id, keep_username),
    )
    return max(0, int(getattr(cur, "rowcount", 0) or 0))


def upsert_admin(tenant_id: str, username: str, password_hash: str) -> None:
    """开通/移交用：在目标租户内创建或重置一个管理员账号。"""
    from cangqing_product.runtime.storage.org import (
        ensure_auth_user_id,
        new_user_id,
    )

    now = _now().isoformat()
    db = _db()
    rows = db.query(
        "SELECT 1 FROM auth_user WHERE tenant_id = ? AND username = ?",
        (tenant_id, username),
    )
    if rows:
        db.execute(
            "UPDATE auth_user SET role = 'admin', status = 'active', "
            "password_hash = ?, updated_at = ? WHERE tenant_id = ? AND username = ?",
            (password_hash, now, tenant_id, username),
        )
        ensure_auth_user_id(db, tenant_id, username)
    else:
        db.execute(
            "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
            "created_at, updated_at, user_id, display_name, source) "
            "VALUES (?,?,?,'admin','active',?,?,?,?, 'local')",
            (
                tenant_id, username, password_hash, now, now,
                new_user_id(), username,
            ),
        )
