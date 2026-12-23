"""统一资源授权视图（P4）：聚合项目 / 渠道账号的资源级授权。

P4 采用兼容读取方案：不新建第二套授权表，读取时把
``project.owner_id + project_member`` 与
``channel_account.owner_user_id + channel_account_member`` 归一为同一种
``{resource_type, resource_id, resource_name, role, source}`` 结构，并兼容
username / user_id 两种标识。
"""

from __future__ import annotations

from typing import Any


def _refs(tenant: str, ident: str, db: Any) -> list[str]:
    from cangqing_product.runtime.auth.user_ref import user_ref_set

    refs = sorted(user_ref_set(tenant, ident, db=db) or {str(ident)})
    return refs or [""]


def _user_display(tenant: str, stored: str, db: Any) -> tuple[str, str]:
    from cangqing_product.runtime.auth.user_ref import lookup_user_ref

    found = lookup_user_ref(tenant, stored, db=db)
    if not found:
        return str(stored or ""), str(stored or "")
    return found["username"], found.get("display_name") or found["username"]


def list_user_resource_grants(
    tenant_id: str, ident: str, *, db: Any | None = None,
) -> dict[str, Any]:
    """返回某用户在某租户的资源级授权（项目 + 渠道账号）。"""
    from cangqing_product.runtime.storage.tenant import normalize_tenant_id

    tenant = normalize_tenant_id(tenant_id)
    own_db = db is None
    if db is None:
        from cangqing_product.runtime.storage.db import Database

        db = Database(tenant_id=tenant)
    try:
        refs = _refs(tenant, ident, db)
        ph = ",".join("?" * len(refs))

        projects: dict[str, dict[str, Any]] = {}
        for row in db.query(
            "SELECT id, name, status FROM project "
            f"WHERE tenant_id = ? AND owner_id IN ({ph})",
            (tenant, *refs),
        ):
            pid = str(row[0])
            projects[pid] = {
                "resource_type": "project",
                "resource_id": pid,
                "resource_name": str(row[1] or ""),
                "role": "owner",
                "source": "owner",
                "status": str(row[2] or ""),
            }
        for row in db.query(
            "SELECT pm.project_id, COALESCE(p.name, ''), pm.role, pm.created_at, p.status "
            "FROM project_member pm LEFT JOIN project p "
            "ON p.tenant_id = pm.tenant_id AND p.id = pm.project_id "
            f"WHERE pm.tenant_id = ? AND pm.user_id IN ({ph})",
            (tenant, *refs),
        ):
            pid = str(row[0])
            if pid in projects:
                continue
            projects[pid] = {
                "resource_type": "project",
                "resource_id": pid,
                "resource_name": str(row[1] or ""),
                "role": str(row[2] or "member"),
                "source": "member",
                "status": str(row[4] or "") if len(row) > 4 else "",
                "created_at": row[3],
            }

        channels: dict[str, dict[str, Any]] = {}

        def _put_channel(
            aid: str, name: str, channel_name: str, mode: str,
            visibility: str, scope: str, department_id: str,
            role: str, source: str, created_at: Any = None,
        ) -> None:
            rank = {"owner": 0, "manager": 1, "member": 2, "viewer": 3}
            current = channels.get(aid)
            if current is not None and (
                rank.get(current.get("role", "member"), 9)
                <= rank.get(role, 9)
            ):
                return
            channels[aid] = {
                "resource_type": "channel_account",
                "resource_id": aid,
                "resource_name": name or aid,
                "channel_name": channel_name,
                "mode": mode or "bot",
                "visibility": visibility or "private",
                "scope": scope or "personal",
                "department_id": department_id or "",
                "role": role,
                "source": source,
                **({"created_at": created_at} if created_at else {}),
            }

        for row in db.query(
            "SELECT id, label, channel_name, mode, visibility, "
            "COALESCE(scope, 'personal'), COALESCE(department_id, '') "
            "FROM channel_account "
            f"WHERE tenant_id = ? AND owner_user_id IN ({ph})",
            (tenant, *refs),
        ):
            _put_channel(
                str(row[0]), str(row[1] or row[0]), str(row[2] or ""),
                str(row[3] or "bot"), str(row[4] or "private"),
                str(row[5] or "personal"), str(row[6] or ""),
                "owner", "owner",
            )
        try:
            grant_rows = db.query(
                "SELECT g.account_id, COALESCE(a.label, g.account_id), g.role, "
                "g.created_at, COALESCE(a.channel_name, ''), COALESCE(a.mode, 'bot'), "
                "COALESCE(a.visibility, 'private'), COALESCE(a.scope, 'personal'), "
                "COALESCE(a.department_id, '') "
                "FROM channel_account_grant g LEFT JOIN channel_account a "
                "ON a.tenant_id = g.tenant_id AND a.id = g.account_id "
                "WHERE g.tenant_id = ? AND g.principal_type = 'user' "
                f"AND g.principal_id IN ({ph})",
                (tenant, *refs),
            )
        except Exception:  # noqa: BLE001 - 未迁移 057 时退回旧成员表
            grant_rows = []
        for row in grant_rows:
            role = _grant_role_legacy(str(row[2] or "use"))
            _put_channel(
                str(row[0]), str(row[1] or row[0]), str(row[4] or ""),
                str(row[5] or "bot"), str(row[6] or "private"),
                str(row[7] or "personal"), str(row[8] or ""),
                role, "grant", row[3],
            )
        try:
            member_rows = db.query(
                "SELECT m.account_id, COALESCE(a.label, m.account_id), m.role, m.created_at, "
                "COALESCE(a.channel_name, ''), COALESCE(a.mode, 'bot'), "
                "COALESCE(a.visibility, 'private'), COALESCE(a.scope, 'personal'), "
                "COALESCE(a.department_id, '') "
                "FROM channel_account_member m LEFT JOIN channel_account a "
                "ON a.tenant_id = m.tenant_id AND a.id = m.account_id "
                f"WHERE m.tenant_id = ? AND m.user_id IN ({ph})",
                (tenant, *refs),
            )
        except Exception:  # noqa: BLE001 - 旧表不存在
            member_rows = []
        for row in member_rows:
            _put_channel(
                str(row[0]), str(row[1] or row[0]), str(row[4] or ""),
                str(row[5] or "bot"), str(row[6] or "private"),
                str(row[7] or "personal"), str(row[8] or ""),
                _legacy_member_role(str(row[2] or "member")), "member", row[3],
            )
        project_items = sorted(projects.values(), key=lambda item: item["resource_id"])
        channel_items = sorted(channels.values(), key=lambda item: item["resource_id"])
        return {
            "projects": project_items,
            "channels": channel_items,
            "total": len(project_items) + len(channel_items),
        }
    finally:
        if own_db:
            try:
                db.close()
            except Exception:  # noqa: BLE001
                pass


def list_resource_grants(
    tenant_id: str, resource_type: str, resource_id: str, *, db: Any | None = None,
) -> dict[str, Any]:
    """返回单个资源的授权主体列表（项目 / 渠道账号）。"""
    from cangqing_product.runtime.storage.tenant import normalize_tenant_id

    tenant = normalize_tenant_id(tenant_id)
    kind = str(resource_type or "").strip().lower()
    if kind == "channel":
        kind = "channel_account"
    if kind not in ("project", "channel_account"):
        raise ValueError(f"不支持的资源类型: {resource_type}")
    own_db = db is None
    if db is None:
        from cangqing_product.runtime.storage.db import Database

        db = Database(tenant_id=tenant)
    try:
        rid = str(resource_id or "").strip()
        items: dict[str, dict[str, Any]] = {}
        if kind == "project":
            rows = db.query(
                "SELECT name, owner_id FROM project WHERE tenant_id = ? AND id = ?",
                (tenant, rid),
            )
            if not rows:
                raise ValueError("资源不存在")
            name = str(rows[0][0] or "")
            owner = str(rows[0][1] or "")
            if owner:
                username, display = _user_display(tenant, owner, db)
                items[owner] = {
                    "user_id": owner,
                    "username": username,
                    "display_name": display,
                    "role": "owner",
                    "source": "owner",
                    "created_at": None,
                }
            for row in db.query(
                "SELECT user_id, role, created_at FROM project_member "
                "WHERE tenant_id = ? AND project_id = ?",
                (tenant, rid),
            ):
                uid = str(row[0])
                if uid in items:
                    continue
                username, display = _user_display(tenant, uid, db)
                items[uid] = {
                    "user_id": uid,
                    "username": username,
                    "display_name": display,
                    "role": str(row[1] or "member"),
                    "source": "member",
                    "created_at": row[2],
                }
        else:
            rows = db.query(
                "SELECT label, owner_user_id, COALESCE(scope, 'personal'), "
                "COALESCE(department_id, '') "
                "FROM channel_account WHERE tenant_id = ? AND id = ?",
                (tenant, rid),
            )
            if not rows:
                raise ValueError("资源不存在")
            name = str(rows[0][0] or "")
            owner = str(rows[0][1] or "")
            scope = str(rows[0][2] or "personal")
            department_id = str(rows[0][3] or "")
            if owner:
                username, display = _user_display(tenant, owner, db)
                items[owner] = {
                    "user_id": owner,
                    "username": username,
                    "display_name": display,
                    "principal_type": "user",
                    "principal_id": owner,
                    "role": "owner",
                    "source": "owner",
                    "created_at": None,
                }
            try:
                grant_rows = db.query(
                    "SELECT principal_type, principal_id, role, granted_by, created_at "
                    "FROM channel_account_grant "
                    "WHERE tenant_id = ? AND account_id = ? ORDER BY created_at ASC",
                    (tenant, rid),
                )
            except Exception:  # noqa: BLE001 - 未迁移 057
                grant_rows = []
            for row in grant_rows:
                ptype = str(row[0] or "user")
                pid = str(row[1] or "")
                role = _grant_role_legacy(str(row[2] or "use"))
                if ptype == "department":
                    dept_rows = db.query(
                        "SELECT name FROM department WHERE tenant_id = ? AND dept_id = ?",
                        (tenant, pid),
                    )
                    display = str(dept_rows[0][0]) if dept_rows else pid
                    items[f"department:{pid}"] = {
                        "user_id": "",
                        "username": "",
                        "display_name": display,
                        "principal_type": "department",
                        "principal_id": pid,
                        "role": role,
                        "source": "grant",
                        "granted_by": row[3],
                        "created_at": row[4],
                    }
                    continue
                if pid in items:
                    continue
                username, display = _user_display(tenant, pid, db)
                items[pid] = {
                    "user_id": pid,
                    "username": username,
                    "display_name": display,
                    "principal_type": "user",
                    "principal_id": pid,
                    "role": role,
                    "source": "grant",
                    "granted_by": row[3],
                    "created_at": row[4],
                }
            try:
                member_rows = db.query(
                    "SELECT user_id, role, created_at FROM channel_account_member "
                    "WHERE tenant_id = ? AND account_id = ?",
                    (tenant, rid),
                )
            except Exception:  # noqa: BLE001 - 旧表不存在
                member_rows = []
            for row in member_rows:
                uid = str(row[0])
                if uid in items:
                    continue
                username, display = _user_display(tenant, uid, db)
                items[uid] = {
                    "user_id": uid,
                    "username": username,
                    "display_name": display,
                    "principal_type": "user",
                    "principal_id": uid,
                    "role": _legacy_member_role(str(row[1] or "member")),
                    "source": "member",
                    "created_at": row[2],
                }
        order = {"owner": 0, "manager": 1, "member": 2, "viewer": 3}
        result = sorted(
            items.values(),
            key=lambda item: (order.get(item["role"], 9), item["user_id"]),
        )
        payload = {
            "resource_type": kind,
            "resource_id": rid,
            "name": name,
            "items": result,
            "total": len(result),
        }
        if kind == "channel_account":
            payload.update({
                "scope": scope,
                "department_id": department_id,
            })
        return payload
    finally:
        if own_db:
            try:
                db.close()
            except Exception:  # noqa: BLE001
                pass


def _grant_role_legacy(role: str) -> str:
    return "manager" if str(role or "").strip().lower() == "manager" else "member"


def _legacy_member_role(role: str) -> str:
    value = str(role or "").strip().lower()
    if value == "owner":
        return "owner"
    if value == "manager":
        return "manager"
    return "member"
