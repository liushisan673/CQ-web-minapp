"""会话管理（§7 session 表：渠道会话配对，内核执行线程的锚）。

- thread_id（langgraph checkpoint）默认等于 session.id；非默认租户使用
  ``tenant:<tenant>:<session-id>``，避免共用 checkpoint 表时串上下文；
- (tenant_id, channel, chat_id, user_id, employee_id) 唯一 —— 同一用户同一
  会话窗口在同一租户内复用 session（migration 034）；
- 外部渠道会话（channel != web）按「渠道 + 账号 + 会话」复用（参照 nanobot
  ``channel:chat_id`` / OpenClaw ``channel:accountId:peerId``）：同一外部会话里
  不同发言人（群聊）共享一个 session，外部身份重新绑定也不会分裂成新会话。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.tenant import resolve_tenant_id


class SessionNotFound(Exception):
    """会话不存在（resume 校验）。"""


def _is_external_channel(channel: str) -> bool:
    name = str(channel or "").strip().lower()
    return bool(name) and name != "web"


def _external_session_row(
    db: Database, tenant: str, channel: str, chat_id: str, account_id: str,
) -> tuple | None:
    """外部渠道按对话定位已有 session（账号精确匹配优先，兼容无账号旧行）。"""
    if account_id:
        rows = db.query(
            "SELECT id, COALESCE(account_id, ''), COALESCE(chat_type, '') "
            "FROM session WHERE tenant_id = ? AND channel = ? AND chat_id = ? "
            "AND COALESCE(account_id, '') = ? "
            "ORDER BY updated_at DESC LIMIT 1",
            (tenant, channel, chat_id, account_id),
        )
        if rows:
            return rows[0]
        # 兼容账号字段上线前的历史外部会话：同渠道同会话且尚未绑定账号。
        rows = db.query(
            "SELECT id, COALESCE(account_id, ''), COALESCE(chat_type, '') "
            "FROM session WHERE tenant_id = ? AND channel = ? AND chat_id = ? "
            "AND COALESCE(account_id, '') = '' "
            "ORDER BY updated_at DESC LIMIT 1",
            (tenant, channel, chat_id),
        )
        return rows[0] if rows else None
    rows = db.query(
        "SELECT id, COALESCE(account_id, ''), COALESCE(chat_type, '') "
        "FROM session WHERE tenant_id = ? AND channel = ? AND chat_id = ? "
        "ORDER BY updated_at DESC LIMIT 1",
        (tenant, channel, chat_id),
    )
    return rows[0] if rows else None


def _backfill_session(
    db: Database, tenant: str, session_id: str, *,
    project_id: str | None, account_id: str | None, chat_type: str | None,
) -> None:
    if project_id:
        db.execute(
            "UPDATE session SET project_id = CASE "
            "WHEN COALESCE(project_id, '') = '' THEN ? ELSE project_id END "
            "WHERE id = ? AND tenant_id = ?",
            (project_id, session_id, tenant),
        )
    if account_id or chat_type:
        db.execute(
            "UPDATE session SET "
            "account_id = CASE WHEN COALESCE(account_id, '') = '' THEN ? ELSE account_id END, "
            "chat_type = CASE WHEN COALESCE(chat_type, '') = '' THEN ? ELSE chat_type END "
            "WHERE id = ? AND tenant_id = ?",
            (account_id or "", chat_type or "", session_id, tenant),
        )


def get_or_create_session(
    db: Database,
    employee_id: str,
    channel: str,
    chat_id: str,
    user_id: str,
    project_id: str | None = None,
    tenant_id: str | None = None,
    account_id: str | None = None,
    chat_type: str | None = None,
) -> str:
    """取或建会话，返回 session_id（uuid）。幂等：唯一键冲突走查询。

    ``account_id`` / ``chat_type``：渠道来源账号与单聊/群聊标记（docs/85
    P2.5）；已有会话缺失时补写，便于按账号成员过滤会话可见性。
    外部渠道按「渠道 + 账号 + 会话 chat_id」复用，不按发送者/员工拆分。
    """
    tenant = resolve_tenant_id(tenant_id, db)
    account = str(account_id or "").strip()
    external = _is_external_channel(channel)
    if external:
        found = _external_session_row(db, tenant, channel, chat_id, account)
        if found is not None:
            session_id = str(found[0])
            _backfill_session(
                db, tenant, session_id, project_id=project_id,
                account_id=account or None, chat_type=chat_type,
            )
            return session_id
    else:
        rows = db.query(
            "SELECT id FROM session WHERE tenant_id = ? AND channel = ? AND chat_id = ? "
            "AND user_id = ? AND employee_id = ?",
            (tenant, channel, chat_id, user_id, employee_id),
        )
        if rows:
            session_id = str(rows[0][0])
            _backfill_session(
                db, tenant, session_id, project_id=project_id,
                account_id=account or None, chat_type=chat_type,
            )
            return session_id
    session_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    try:
        db.execute(
            "INSERT INTO session (id, employee_id, channel, chat_id, user_id, "
            "project_id, created_at, updated_at, tenant_id, account_id, chat_type) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (session_id, employee_id, channel, chat_id, user_id, project_id,
             now, now, tenant, account or None, chat_type or ""),
        )
    except Exception:
        # 并发竞态兜底：唯一键冲突 → 重查（仍必须限定租户）。
        if external:
            found = _external_session_row(db, tenant, channel, chat_id, account)
            if found is not None:
                return str(found[0])
        rows = db.query(
            "SELECT id FROM session WHERE tenant_id = ? AND channel = ? AND chat_id = ? "
            "AND user_id = ? AND employee_id = ?",
            (tenant, channel, chat_id, user_id, employee_id),
        )
        if rows:
            return str(rows[0][0])
        raise
    return session_id


def get_session(
    db: Database, session_id: str, tenant_id: str | None = None
) -> dict | None:
    """会话详情（resume 入口校验/控制台用）。"""
    tenant = resolve_tenant_id(tenant_id, db)
    rows = db.query(
        "SELECT id, employee_id, channel, chat_id, user_id, project_id, created_at, updated_at "
        "FROM session WHERE id = ? AND tenant_id = ?",
        (session_id, tenant),
    )
    if not rows:
        return None
    r = rows[0]
    return {
        "session_id": r[0], "employee_id": r[1], "channel": r[2],
        "chat_id": r[3], "user_id": r[4], "project_id": r[5],
        "created_at": r[6], "updated_at": r[7], "tenant_id": tenant,
    }


def touch_session(
    db: Database, session_id: str, tenant_id: str | None = None
) -> None:
    """会话活跃时间戳刷新（每轮对话后）。"""
    tenant = resolve_tenant_id(tenant_id, db)
    db.execute(
        "UPDATE session SET updated_at = ? WHERE id = ? AND tenant_id = ?",
        (datetime.now(timezone.utc).isoformat(), session_id, tenant),
    )
