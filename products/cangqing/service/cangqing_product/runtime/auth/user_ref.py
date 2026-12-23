"""用户标识兼容解析（P3 第 3 步）：username ↔ auth_user.user_id。

存量资源外键（会话、项目、渠道账号等）可能存 username，新写入/身份映射可能存
user_id；授权判断统一用 :func:`user_ref_set` / :func:`same_user_ref` 做双向兼容，
避免分批迁移期间出现“同一用户两种写法互相不可见”。
"""

from __future__ import annotations

from typing import Any, Iterable


def _normalize_tenant(tenant_id: str | None) -> str:
    from cangqing_product.runtime.storage.tenant import normalize_tenant_id

    return normalize_tenant_id(tenant_id)


def _lookup(
    db: Any, tenant: str, ident: str,
) -> dict[str, str] | None:
    from cangqing_product.runtime.storage import org

    ident = str(ident or "").strip()
    if not ident:
        return None
    try:
        rows = db.query(
            "SELECT username, COALESCE(user_id, ''), COALESCE(display_name, '') "
            "FROM auth_user WHERE tenant_id = ? AND (username = ? OR user_id = ?) LIMIT 1",
            (tenant, ident, ident),
        )
    except Exception:  # noqa: BLE001 - 未迁移 053 时退回原值兼容
        rows = []
    if rows:
        username = str(rows[0][0])
        user_id = str(rows[0][1] or "").strip()
        if not user_id:
            user_id = org.ensure_auth_user_id(db, tenant, username)
        return {
            "username": username,
            "user_id": user_id,
            "display_name": str(rows[0][2] or "") or username,
        }
    try:
        from cangqing_product.runtime.services.auth import _load_users

        static = _load_users()
        for username, item in static.items():
            if not isinstance(item, dict):
                continue
            if _normalize_tenant(str(item.get("tenant_id") or "default")) != tenant:
                continue
            if str(username) != ident and org.stable_user_id(
                tenant, str(username)
            ) != ident:
                continue
            return {
                "username": str(username),
                "user_id": org.stable_user_id(tenant, str(username)),
                "display_name": str(
                    item.get("display_name") or item.get("name") or username
                ),
            }
    except Exception:  # noqa: BLE001
        pass
    return None


def lookup_user_ref(
    tenant_id: str | None, ident: str, *, db: Any | None = None,
) -> dict[str, str] | None:
    """按 username 或 user_id 解析目录用户。"""
    tenant = _normalize_tenant(tenant_id)
    if db is not None:
        return _lookup(db, tenant, ident)
    try:
        from cangqing_product.runtime.storage.db import Database

        own = Database(tenant_id=tenant)
    except Exception:  # noqa: BLE001
        return None
    try:
        return _lookup(own, tenant, ident)
    finally:
        try:
            own.close()
        except Exception:  # noqa: BLE001
            pass


def user_ref_set(
    tenant_id: str | None, ident: str, *, db: Any | None = None,
) -> set[str]:
    """返回该标识所有等价写法集合（原值 + username + user_id）；未知标识返回原值。"""
    raw = str(ident or "").strip()
    if not raw:
        return set()
    found = lookup_user_ref(tenant_id, raw, db=db)
    refs = {raw}
    if found:
        refs.add(found["username"])
        if found.get("user_id"):
            refs.add(found["user_id"])
    return {item for item in refs if item}


def expand_user_refs(
    tenant_id: str | None, idents: Iterable[str], *, db: Any | None = None,
) -> set[str]:
    out: set[str] = set()
    for ident in idents:
        out.update(user_ref_set(tenant_id, ident, db=db))
    return out


def same_user_ref(
    tenant_id: str | None, left: str, right: str, *, db: Any | None = None,
) -> bool:
    if not left or not right:
        return False
    if left == right:
        return True
    return bool(
        user_ref_set(tenant_id, left, db=db)
        & user_ref_set(tenant_id, right, db=db)
    )
