"""渠道会话可见性（docs/85 P2.5 + 边界 1）。

会话归属账号（``session.account_id``）后，可见性按账号作用域与统一授权判定：

- 管理员：全部会话；
- ``session.user_id == actor``：自己的会话；
- 账号可见性复用 :class:`ChannelAccountStore.access_for`：
  公司级对租户有效用户可用；部门级对部门及子部门成员可用；
  个人级仅 owner + 被授权用户/部门可用；
- 其余：不可见（私有机器人会话不对其他成员开放）。
"""

from __future__ import annotations

from typing import Any

from cangqing_product.runtime.auth.user_ref import user_ref_set

_SESSION_COLUMNS = (
    "s.id, s.employee_id, s.channel, s.chat_id, s.user_id, s.project_id, "
    "s.title, s.account_id, s.chat_type, s.created_at, s.updated_at"
)


def _account_store(db: Any, tenant_id: str) -> Any:
    from cangqing_product.runtime.channels.accounts import ChannelAccountStore

    tenant_db = (
        db if str(getattr(db, "tenant_id", "")) == str(tenant_id)
        else db.for_tenant(tenant_id)
    )
    return ChannelAccountStore(tenant_db)


def visible_account_ids(
    db: Any, tenant_id: str, actor: str, *, is_admin: bool = False,
    authz: Any | None = None,
) -> list[str] | None:
    """当前用户可见的账号 id 集合；``None`` 表示不限制（管理员）。"""
    if is_admin:
        return None
    store = _account_store(db, tenant_id)
    out: list[str] = []
    for row in store._query_all(None):
        base = store._public(row)
        if store.access_for(base, actor, authz=authz) is not None:
            out.append(str(base["id"]))
    return out


def account_visible(
    db: Any, tenant_id: str, account_id: str, actor: str, *, is_admin: bool = False,
    authz: Any | None = None,
) -> bool:
    """单个账号是否对当前用户可见。"""
    if is_admin:
        rows = db.query(
            "SELECT 1 FROM channel_account WHERE id = ? AND tenant_id = ?",
            (account_id, tenant_id),
        )
        return bool(rows)
    store = _account_store(db, tenant_id)
    account = store.get(account_id)
    if account is None:
        return False
    return store.access_for(account, actor, authz=authz) is not None


def _row_to_item(row: tuple, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    (
        session_id, employee_id, channel, chat_id, user_id, project_id,
        title, account_id, chat_type, created_at, updated_at,
    ) = row
    item: dict[str, Any] = {
        "id": session_id,
        "employee_id": employee_id,
        "channel": channel,
        "chat_id": chat_id,
        "user_id": user_id,
        "project_id": project_id,
        "title": title,
        "account_id": account_id,
        "chat_type": str(chat_type or ""),
        "created_at": str(created_at or ""),
        "updated_at": str(updated_at or ""),
    }
    if extra:
        item.update(extra)
    return item


def _session_row(db: Any, tenant_id: str, session_id: str) -> tuple | None:
    rows = db.query(
        f"SELECT {_SESSION_COLUMNS} FROM session s "
        "WHERE s.id = ? AND s.tenant_id = ?",
        (session_id, tenant_id),
    )
    return rows[0] if rows else None


def session_visible(
    db: Any, tenant_id: str, session_id: str, actor: str, *, is_admin: bool = False,
    authz: Any | None = None,
) -> dict[str, Any] | None:
    """会话对当前用户可见时返回会话信息（含账号摘要），否则 ``None``。"""
    row = _session_row(db, tenant_id, session_id)
    if row is None:
        return None
    account_id = row[7]
    if not is_admin:
        refs = user_ref_set(tenant_id, actor, db=db) or {str(actor)}
        if str(row[4] or "") not in refs:
            account_id_str = str(account_id or "")
            if not account_id_str:
                return None
            if not account_visible(
                db, tenant_id, account_id_str, actor, authz=authz,
            ):
                return None
    extra: dict[str, Any] = {}
    if account_id:
        account_rows = db.query(
            "SELECT label, mode, channel_name FROM channel_account "
            "WHERE id = ? AND tenant_id = ?",
            (account_id, tenant_id),
        )
        if account_rows:
            extra["account_label"] = account_rows[0][0]
            extra["account_mode"] = account_rows[0][1]
            extra["channel_name"] = account_rows[0][2]
    return _row_to_item(row, extra)


def list_channel_sessions(
    db: Any, tenant_id: str, actor: str, *, is_admin: bool = False,
    account_id: str | None = None, limit: int = 50, offset: int = 0,
    authz: Any | None = None,
) -> dict[str, Any]:
    """按账号成员可见过滤的渠道会话列表（不含 web/项目专属会话）。"""
    # PG 的 session.account_id 可能以空字符串表示未绑定（历史行/默认值），
    # 不能只用 IS NOT NULL，否则 web 会话和未绑定历史外部会话都会混入列表。
    where = [
        "s.tenant_id = ?",
        "s.channel <> 'web'",
        "s.account_id IS NOT NULL",
        "s.account_id <> ''",
    ]
    params: list[Any] = [tenant_id]
    if not is_admin:
        refs = sorted(user_ref_set(tenant_id, actor, db=db) or {str(actor)})
        ids = visible_account_ids(
            db, tenant_id, actor, is_admin=False, authz=authz,
        )
        user_placeholders = ",".join("?" * len(refs))
        if ids:
            where.append(
                f"(s.user_id IN ({user_placeholders}) "
                f"OR s.account_id IN ({','.join('?' * len(ids))}))"
            )
            params.extend([*refs, *ids])
        else:
            where.append(f"s.user_id IN ({user_placeholders})")
            params.extend([*refs])
    if account_id:
        where.append("s.account_id = ?")
        params.append(account_id)
    clause = " AND ".join(where)
    total_rows = db.query(
        f"SELECT COUNT(*) FROM session s WHERE {clause}", params,
    )
    rows = db.query(
        f"SELECT {_SESSION_COLUMNS}, a.label AS account_label, a.mode AS account_mode "
        "FROM session s LEFT JOIN channel_account a "
        "ON a.id = s.account_id AND a.tenant_id = s.tenant_id "
        f"WHERE {clause} "
        "ORDER BY s.updated_at DESC, s.id LIMIT ? OFFSET ?",
        [*params, max(1, min(int(limit), 200)), max(0, int(offset))],
    )
    items = [
        _row_to_item(row[:11], {
            "account_label": row[11], "account_mode": row[12],
        })
        for row in rows
    ]
    return {
        "items": items,
        "total": int(total_rows[0][0]) if total_rows else 0,
        "limit": limit,
        "offset": offset,
    }


def project_for_channel_session(
    db: Any, tenant_id: str, *, user_id: str = "", account_id: str = "",
) -> str | None:
    """解析外部渠道会话应绑定的工作区：账号配置优先，其次用户默认工作区。"""
    tenant = str(tenant_id or getattr(db, "tenant_id", "default"))
    tenant_db = (
        db if str(getattr(db, "tenant_id", "")) == tenant else db.for_tenant(tenant)
    )
    configured = ""
    owner = ""
    if account_id:
        try:
            store = _account_store(db, tenant)
            creds = store.runtime_credentials(str(account_id))
            configured = str((creds or {}).get("project_id") or "").strip()
            owner = str((creds or {}).get("owner_user_id") or "").strip()
        except Exception:  # noqa: BLE001 - 账号凭据读取失败按默认工作区处理
            configured = ""
            owner = ""
        if configured:
            rows = tenant_db.query(
                "SELECT 1 FROM project WHERE id = ? AND tenant_id = ?",
                (configured, tenant),
            )
            if rows:
                return configured
    for candidate in (str(user_id or ""), owner):
        if not candidate:
            continue
        rows = tenant_db.query(
            "SELECT id FROM project WHERE tenant_id = ? AND owner_id = ? "
            "AND status = 'active' ORDER BY created_at ASC LIMIT 1",
            (tenant, candidate),
        )
        if rows:
            return str(rows[0][0])
        rows = tenant_db.query(
            "SELECT p.id FROM project p JOIN project_member pm "
            "ON pm.project_id = p.id AND pm.tenant_id = p.tenant_id "
            "WHERE p.tenant_id = ? AND p.status = 'active' AND pm.user_id = ? "
            "ORDER BY p.created_at ASC LIMIT 1",
            (tenant, candidate),
        )
        if rows:
            return str(rows[0][0])
    return None


def bind_orphan_channel_sessions(db: Any, tenant_id: str) -> int:
    """历史未绑定工作区的外部会话自动归入默认工作区。"""
    tenant = str(tenant_id or getattr(db, "tenant_id", "default"))
    tenant_db = (
        db if str(getattr(db, "tenant_id", "")) == tenant else db.for_tenant(tenant)
    )
    rows = tenant_db.query(
        "SELECT id, COALESCE(user_id, ''), COALESCE(account_id, '') FROM session "
        "WHERE tenant_id = ? "
        "AND COALESCE(channel, '') NOT IN ('', 'web', 'subagent', 'team') "
        "AND (project_id IS NULL OR project_id = '')",
        (tenant,),
    )
    if not rows:
        return 0
    cache: dict[tuple[str, str], str | None] = {}
    bound = 0
    for session_id, user_id, account_id in rows:
        key = (str(user_id or ""), str(account_id or ""))
        if key not in cache:
            cache[key] = project_for_channel_session(
                tenant_db, tenant, user_id=key[0], account_id=key[1],
            )
        project_id = cache[key]
        if not project_id:
            continue
        tenant_db.execute(
            "UPDATE session SET project_id = ? WHERE id = ? AND tenant_id = ? "
            "AND (project_id IS NULL OR project_id = '')",
            (project_id, session_id, tenant),
        )
        bound += 1
    return bound


def _outbound_account_row(
    db: Any, tenant_id: str, channel: str, account_id: str | None,
) -> tuple | None:
    """主动出站归属的渠道账号：显式账号优先，否则取该渠道首个可用账号。"""
    account = str(account_id or "").strip()
    if account:
        rows = db.query(
            "SELECT id, COALESCE(employee_id, ''), COALESCE(owner_user_id, '') "
            "FROM channel_account WHERE id = ? AND tenant_id = ? AND channel_name = ?",
            (account, tenant_id, channel),
        )
        if rows:
            return rows[0]
    rows = db.query(
        "SELECT id, COALESCE(employee_id, ''), COALESCE(owner_user_id, '') "
        "FROM channel_account WHERE tenant_id = ? AND channel_name = ? "
        "ORDER BY CASE WHEN enabled THEN 0 ELSE 1 END, created_at ASC LIMIT 1",
        (tenant_id, channel),
    )
    return rows[0] if rows else None


def record_outbound_message(
    db: Any,
    tenant_id: str,
    *,
    channel: str,
    chat_id: str,
    content: str,
    account_id: str | None = None,
    created_by: str | None = None,
) -> str | None:
    """主动出站落会话：找不到该外部会话时创建，找到则复用，并追加出站消息。

    参照 nanobot / OpenClaw 的「会话按渠道 + 账号 + 对话标识」模型：
    向某个外部 chat 发送消息时即建立/复用对应苍擎外部会话，后续该 chat 的
    入站消息会继续落入同一会话（``sessions.get_or_create_session``）。
    返回 session_id；无可用账号或落库失败返回 None（不影响出站结果）。
    """
    name = str(channel or "").strip()
    chat = str(chat_id or "").strip()
    text = str(content or "")
    if not name or not chat or not text:
        return None
    tenant = str(tenant_id or getattr(db, "tenant_id", "") or "default")
    tenant_db = (
        db if str(getattr(db, "tenant_id", "")) == tenant else db.for_tenant(tenant)
    )
    try:
        account = _outbound_account_row(tenant_db, tenant, name, account_id)
        if account is None:
            return None
        account_row_id, account_employee, account_owner = (
            str(account[0]), str(account[1] or ""), str(account[2] or ""),
        )
        employee_id = account_employee
        if not employee_id:
            employees = tenant_db.query(
                "SELECT id FROM employee WHERE tenant_id = ? AND status = ? "
                "ORDER BY created_at ASC LIMIT 1",
                (tenant, "active"),
            )
            employee_id = str(employees[0][0]) if employees else ""
        if not employee_id:
            return None
        user_id = str(created_by or "").strip() or account_owner or "system"
        from cangqing_product.runtime.kernel.projects import ProjectStore
        from cangqing_product.runtime.kernel.runner.sessions import (
            get_or_create_session,
        )

        session_id = get_or_create_session(
            tenant_db, employee_id, name, chat, user_id,
            tenant_id=tenant, account_id=account_row_id, chat_type=None,
        )
        ProjectStore(tenant_db, tenant_id=tenant).append_message(
            session_id, "assistant", text,
            meta={
                "entry": "channel",
                "channel": name,
                "direction": "outbound",
                "account_id": account_row_id,
            },
        )
        return session_id
    except Exception:  # noqa: BLE001 - 外发记录失败不影响消息已送达
        import logging

        logging.getLogger(
            "cangqing_product.runtime.kernel.channel_sessions"
        ).warning(
            "主动出站会话落库失败: channel=%s chat=%s", name, chat, exc_info=True,
        )
        return None
