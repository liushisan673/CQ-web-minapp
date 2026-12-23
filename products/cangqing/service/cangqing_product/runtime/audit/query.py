"""留痕事件流只读检索接口（任务 4，供控制台）。

设计（§2.3）：
- **append-only 写入**唯一通道在 kernel/runner/audit.py
  （:class:`AuditRecorder`，DB 触发器硬拒 UPDATE/DELETE）；
- 本模块是**只读**检索面：任意过滤组合 + 分页 + 时间范围 + payload
  关键字，供控制台留痕检索页与自测使用；
- 查询不触碰凭据/密文（audit_event 表本身无敏感列，payload 落库前
  已脱敏）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.tenant import resolve_tenant_id

#: 单页上限（防止一次拉全表）
MAX_LIMIT = 500
DEFAULT_LIMIT = 50


@dataclass
class AuditPage:
    """检索结果页（items 按请求排序；total 为过滤后总数）。"""

    items: list[dict[str, Any]] = field(default_factory=list)
    total: int = 0
    limit: int = DEFAULT_LIMIT
    offset: int = 0

    def event_types(self) -> list[str]:
        """便捷：本页事件类型序列（e2e 断言用）。"""
        return [e["event_type"] for e in self.items]


class AuditQuery:
    """audit_event 只读检索（控制台/自测共用；无任何写路径）。"""

    def __init__(self, db: Database, tenant_id: str | None = None) -> None:
        self.db = db
        self.tenant_id = resolve_tenant_id(tenant_id, db)

    def _filters(
        self,
        *,
        session_id: str | None = None,
        employee_id: str | None = None,
        event_type: str | None = None,
        event_types: list[str] | None = None,
        channel: str | None = None,
        actor: str | None = None,
        ts_from: str | None = None,
        ts_to: str | None = None,
        text: str | None = None,
        visible_user: str | None = None,
        visible_actors: list[str] | None = None,
    ) -> tuple[list[str], list[Any]]:
        """构造租户 + 过滤条件；检索与 SSE 增量订阅共用，避免两套口径。"""
        # 强制租户条件：调用方不能通过 employee/session 等过滤条件越过租户边界。
        conds: list[str] = ["tenant_id = ?"]
        params: list[Any] = [self.tenant_id]
        if session_id is not None:
            conds.append("session_id = ?")
            params.append(session_id)
        if employee_id is not None:
            conds.append("employee_id = ?")
            params.append(employee_id)
        if event_type is not None:
            conds.append("event_type = ?")
            params.append(event_type)
        if event_types:
            names = [str(item) for item in event_types if item]
            if names:
                conds.append(f"event_type IN ({','.join('?' * len(names))})")
                params.extend(names)
        if channel is not None:
            conds.append("channel = ?")
            params.append(channel)
        if actor is not None:
            conds.append("actor = ?")
            params.append(actor)
        if ts_from is not None:
            conds.append("ts > ?")
            params.append(str(ts_from))
        if ts_to is not None:
            conds.append("ts < ?")
            params.append(str(ts_to))
        if text:
            if self.db.backend == "postgresql":
                # JSONB 没有 lower(jsonb)；走 text 转换 + ILIKE
                conds.append("payload::text ILIKE ?")
            else:
                conds.append("lower(payload) LIKE lower(?)")
            params.append(f"%{text}%")
        if visible_user is not None:
            # 实时 ACL：项目 owner/member 可读该项目全部会话，普通渠道会话
            # 仅 session.user_id 对应用户可读。被移出项目后，历史 actor 或
            # 旧成员关系不能继续作为访问凭据。子查询均带 tenant_id。
            conds.append(
                "("
                "EXISTS (SELECT 1 FROM session s WHERE s.tenant_id = audit_event.tenant_id "
                "AND s.id = audit_event.session_id AND s.user_id = ? "
                "AND (s.project_id IS NULL OR s.project_id = ''))"
                " OR EXISTS (SELECT 1 FROM session s WHERE s.tenant_id = audit_event.tenant_id "
                "AND s.id = audit_event.session_id AND s.project_id IS NOT NULL "
                "AND s.project_id <> '' AND ("
                "EXISTS (SELECT 1 FROM project p WHERE p.tenant_id = s.tenant_id "
                "AND p.id = s.project_id AND p.owner_id = ?)"
                " OR EXISTS (SELECT 1 FROM project_member pm WHERE pm.tenant_id = s.tenant_id "
                "AND pm.project_id = s.project_id AND pm.user_id = ?)))"
                " OR EXISTS (SELECT 1 FROM team_task tt JOIN team_run tr "
                "ON tr.tenant_id = tt.tenant_id AND tr.id = tt.run_id "
                "WHERE tt.tenant_id = audit_event.tenant_id "
                "AND tt.session_id = audit_event.session_id AND ("
                "EXISTS (SELECT 1 FROM project p WHERE p.tenant_id = tr.tenant_id "
                "AND p.id = tr.project_id AND p.owner_id = ?)"
                " OR EXISTS (SELECT 1 FROM project_member pm WHERE pm.tenant_id = tr.tenant_id "
                "AND pm.project_id = tr.project_id AND pm.user_id = ?))"
                "))"
            )
            params.extend([visible_user, visible_user, visible_user, visible_user, visible_user])
        if visible_actors is not None:
            actors = [str(item) for item in visible_actors if item]
            if actors:
                placeholders = ",".join("?" * len(actors))
                conds.append(f"actor IN ({placeholders})")
                params.extend(actors)
            else:
                conds.append("1 = 0")
        return conds, params

    def search(self, *args: Any, **kwargs: Any) -> AuditPage:
        from cangqing_product.runtime.kernel.runner.audit import flush_pending_audit

        flush_pending_audit(self.db)
        return self._search(*args, **kwargs)

    def _search(
        self,
        *,
        session_id: str | None = None,
        employee_id: str | None = None,
        event_type: str | None = None,
        event_types: list[str] | None = None,
        channel: str | None = None,
        actor: str | None = None,
        ts_from: str | None = None,
        ts_to: str | None = None,
        text: str | None = None,
        order: str = "asc",
        limit: int = DEFAULT_LIMIT,
        offset: int = 0,
        visible_user: str | None = None,
        visible_actors: list[str] | None = None,
    ) -> AuditPage:
        """组合过滤检索。

        :param ts_from/ts_to: ISO 时间字符串（含时区；开区间）。
        :param text: payload 模糊匹配（LIKE，sqlite/PG 通用大小写不敏感）。
        :param event_types: 多事件类型过滤（会话执行链路一次拉取用）。
        :param order: asc（事件流时间序）/ desc（最新在前）。
        """
        conds, params = self._filters(
            session_id=session_id, employee_id=employee_id, event_type=event_type,
            event_types=event_types,
            channel=channel, actor=actor, ts_from=ts_from, ts_to=ts_to,
            text=text, visible_user=visible_user, visible_actors=visible_actors,
        )
        where = (" WHERE " + " AND ".join(conds)) if conds else ""
        total = self.db.query(
            f"SELECT COUNT(*) FROM audit_event{where}", tuple(params)
        )[0][0]

        limit = max(1, min(int(limit), MAX_LIMIT))
        offset = max(0, int(offset))
        direction = "DESC" if order == "desc" else "ASC"
        rows = self.db.query(
            "SELECT event_id, ts, tenant_id, employee_id, session_id, channel, "
            f"actor, event_type, payload_schema_ver, payload, redactions "
            f"FROM audit_event{where} ORDER BY ts {direction}, event_id {direction} "
            "LIMIT ? OFFSET ?",
            tuple(params) + (limit, offset),
        )
        items = [self._row_to_item(r) for r in rows]
        return AuditPage(items=items, total=total, limit=limit, offset=offset)

    def after(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        from cangqing_product.runtime.kernel.runner.audit import flush_pending_audit

        flush_pending_audit(self.db)
        return self._after(*args, **kwargs)

    def _after(
        self,
        *,
        ts: str,
        event_id: str | None = None,
        session_id: str | None = None,
        employee_id: str | None = None,
        event_type: str | None = None,
        event_types: list[str] | None = None,
        channel: str | None = None,
        actor: str | None = None,
        ts_from: str | None = None,
        text: str | None = None,
        visible_user: str | None = None,
        visible_actors: list[str] | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """按 (ts, event_id) 游标取增量事件（SSE 实时订阅用）。

        ``event_id`` 用 ``CAST(... AS TEXT)`` 比较，兼容 PG 的 UUID 列与
        SQLite 的 TEXT 列；事件按时间正序返回。
        """
        conds, params = self._filters(
            session_id=session_id, employee_id=employee_id, event_type=event_type,
            event_types=event_types,
            channel=channel, actor=actor, ts_from=ts_from, text=text,
            visible_user=visible_user, visible_actors=visible_actors,
        )
        if event_id:
            conds.append("(ts > ? OR (ts = ? AND CAST(event_id AS TEXT) > ?))")
            params.extend([str(ts), str(ts), str(event_id)])
        else:
            conds.append("ts >= ?")
            params.append(str(ts))
        limit = max(1, min(int(limit), MAX_LIMIT))
        where = " WHERE " + " AND ".join(conds)
        rows = self.db.query(
            "SELECT event_id, ts, tenant_id, employee_id, session_id, channel, "
            f"actor, event_type, payload_schema_ver, payload, redactions "
            f"FROM audit_event{where} ORDER BY ts ASC, event_id ASC LIMIT ?",
            tuple(params) + (limit,),
        )
        return [self._row_to_item(r) for r in rows]

    def event_ts(self, event_id: str) -> str | None:
        """按 event_id 查事件时间戳（SSE 断线重连 Last-Event-ID 续传用）。"""
        rows = self.db.query(
            "SELECT ts FROM audit_event WHERE tenant_id = ? AND CAST(event_id AS TEXT) = ?",
            (self.tenant_id, str(event_id)),
        )
        if not rows:
            return None
        value = rows[0][0]
        return value.isoformat() if hasattr(value, "isoformat") else str(value)

    def by_session(self, session_id: str, *, order: str = "asc") -> list[dict[str, Any]]:
        """单会话全程事件流（演示/自测主入口，不限分页上限取 MAX_LIMIT）。"""
        page = self.search(session_id=session_id, order=order, limit=MAX_LIMIT)
        return page.items

    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_item(r: tuple) -> dict[str, Any]:
        return {
            "event_id": str(r[0]),
            "ts": r[1].isoformat() if hasattr(r[1], "isoformat") else r[1],
            "tenant_id": r[2],
            "employee_id": r[3],
            "session_id": r[4],
            "channel": r[5],
            "actor": r[6],
            "event_type": r[7],
            "payload_schema_ver": r[8],
            "payload": _loads(r[9]),
            "redactions": _loads(r[10]),
        }


def _loads(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return value  # PG JSONB 驱动可能已解析
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return value
