"""B4 通知公告统一服务 + B3-2 端配置/内部智能体治理收尾（migration 076）。

消费端（Web/小程序共用同一 ``user_id`` 与同一份已读状态）：
- ``GET /api/storefront/home?client=web|miniapp``（仅端配置白名单字段，默认空结构）
- ``GET /api/announcements?client=&page=&page_size=``、``GET /api/announcements/{id}``
- ``POST /api/announcements/{id}/read``、``POST /api/announcements/read-all``
- ``GET /api/announcements/popup?client=miniapp``（最新未读弹窗公告）
- ``GET /api/notifications?status=&type=&page=&page_size=``、``GET /api/notifications/unread-count``
- ``GET /api/notifications/{id}``、``POST /api/notifications/{id}/read``、``POST /api/notifications/read-all``
- ``GET/PUT /api/notification-preferences``（必达类型不可关闭）

运营端（独立 ``cq_ops_session`` + 权限码 + 原因 + 一次性 reauth + 审计）：
- 公告 ``/api/ops/announcements*``（草稿/排期/发布/下线/复制新草稿/归档）
- 通知 ``/api/ops/notifications*``（批次草稿/发送/投递统计；目标服务端解析固化、防重）
- 端配置 ``/api/ops/end-config/{client}*``（草稿/预览/发布/历史/回滚）
- 内部智能体治理 ``/api/ops/agents/{employee_id}/profile*``（T-10 上架/安全状态/紧急停用）

边界：公告与个人通知三对象分离、公告不复制为每人通知；展示中禁改正文/标题/级别；
运营端不代改已读、不导出完整 PII、不做站外推送；不改 Core。
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import unquote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from cangqing_product import background_jobs as jobs

CLIENT_TYPES = ("web", "miniapp")
ANNOUNCEMENT_LEVELS = ("info", "notice", "warning")
ANNOUNCEMENT_STATUSES = ("draft", "scheduled", "published", "offline", "expired", "archived")
TARGET_SCOPES = ("all", "user_ids", "client_type", "grade", "account_status")
NOTIFICATION_TYPES = ("system", "billing", "credit", "security", "recharge_succeeded", "refund_completed")
MANDATORY_TYPES = frozenset({"recharge_succeeded", "refund_completed", "security"})

# 端配置白名单：绝不包含首页智能体推荐/列表/分类或内部提示词/密钥
END_CONFIG_KEYS = frozenset({
    "maintenance_mode", "maintenance_notice", "welcome_message",
    "placeholder_message", "chat_prompt", "quick_entries", "entry_visibility",
    "feature_switches",
})

_ANNOUNCEMENT_COLUMNS = (
    "announcement_id, title, body, content_format, level, clients_json, target_scope, "
    "target_grades_json, popup_enabled, pinned, start_at, end_at, status, published_at, "
    "archived_at, copied_from_announcement_id, created_by, created_at, updated_at"
)
_BATCH_COLUMNS = (
    "batch_id, title, body, content_format, level, type, target_scope, target_filter_json, "
    "dedupe_key, idempotency_key, status, target_count, resolved_count, delivered_count, "
    "failed_count, target_resolved_at, created_by, created_at, updated_at"
)
_NOTIFICATION_COLUMNS = (
    "notification_id, user_id, batch_id, type, title, body, content_format, level, "
    "link, related_ref, mandatory, dedupe_key, status, expires_at, archived_at, "
    "created_at, updated_at"
)


# ------------------------------------------------------------------ 基础工具
def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat()


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _env_int(name: str, default: int) -> int:
    raw = str(os.environ.get(name, "") or "").strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return default


def notification_ttl_days() -> int:
    return _env_int("CQ_NOTIFICATION_DEFAULT_TTL_DAYS", 90)


def notification_archive_days() -> int:
    return max(notification_ttl_days(), _env_int("CQ_NOTIFICATION_ARCHIVE_AFTER_DAYS", 180))


def announcement_read_retention_days() -> int:
    return _env_int("CQ_ANNOUNCEMENT_READ_STATE_RETENTION_DAYS", 180)


def _json_loads(value: Any, default: Any) -> Any:
    try:
        return json.loads(str(value or "")) if isinstance(value, str) else (value if value is not None else default)
    except (ValueError, TypeError):
        return default


def _clients(value: Any) -> list[str]:
    parsed = _json_loads(value, [])
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if str(item) in CLIENT_TYPES]


def _hash_token(value: str) -> str:
    import hashlib

    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


def _db(tenant: str) -> Any:
    from cangqing_product.runtime.storage.db import Database

    return Database(tenant_id=tenant)


def _authed(request: Request) -> tuple[Any, str, str, str]:
    from cangqing_product.consumer import profile_user_id
    from cangqing_product.identity import gateway_actor

    actor, _role, tenant = gateway_actor(request)
    db = _db(tenant)
    user_id = profile_user_id(tenant, actor)
    return db, tenant, actor, user_id


def _ops_guard(db: Any, request: Request, permission: str) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    from cangqing_product.ops import (
        _current_session, _forbidden, _password_change_required, _role_permissions,
    )

    session, error = _current_session(db, request)
    if error is not None:
        return None, error
    assert session is not None
    if session["account"]["must_change_password"]:
        return None, _password_change_required()
    _role_name, permissions = _role_permissions(db, session["account"]["role_id"])
    if permission not in permissions:
        return None, _forbidden(f"缺少权限码：{permission}")
    return session, None


def _ops_write_guard(
    db: Any, request: Request, permission: str,
) -> tuple[dict[str, Any] | None, str, JSONResponse | None]:
    """运营端写操作：会话 + 权限 + 原因 + 一次性 reauth（敏感动作）。"""
    session, error = _ops_guard(db, request, permission)
    if error is not None:
        return None, "", error
    assert session is not None
    reason = unquote(str(request.headers.get("x-ops-reason", "") or "")).strip()[:500]
    if not reason:
        return None, "", JSONResponse(
            {"detail": "写操作需提供 X-Ops-Reason 原因"}, status_code=400,
        )
    from cangqing_product.ops_center import _consume_reauth, _reauth_required

    if not _consume_reauth(db, request, session["account"]["account_id"]):
        return None, "", _reauth_required()
    return session, reason, None


def _ops_audit(db: Any, request: Request, session: dict[str, Any], *, action: str, target_type: str,
               target_id: str, reason: str, before: Any = None, after: Any = None, result: str = "success") -> None:
    from cangqing_product.ops import _audit

    account = session["account"]
    _audit(
        db, request,
        account_id=account["account_id"], account_name=account["username"],
        action=action, target_type=target_type, target_id=target_id,
        before=before, after=after, reason=reason, result=result,
    )


def _unavailable() -> JSONResponse:
    return JSONResponse(
        {"detail": "通知公告存储不可用，请确认已执行 migration 076", "code": "notification_unavailable"},
        status_code=503,
    )


def _page(values: tuple[int, int]) -> tuple[int, int]:
    page = max(1, int(values[0] or 1))
    page_size = max(1, min(int(values[1] or 20), 100))
    return page, page_size


def _read_map(db: Any, user_id: str, item_type: str) -> dict[str, str]:
    rows = db.query(
        "SELECT item_id, read_at FROM notification_read_state "
        "WHERE user_id = ? AND item_type = ?",
        (user_id, item_type),
    )
    return {str(r[0]): str(r[1]) for r in rows}


def _mark_read(db: Any, user_id: str, item_type: str, item_id: str, client_type: str) -> str:
    """幂等标记已读；重复标记返回原 read_at（跨端共享，不按 client 区分）。"""
    rows = db.query(
        "SELECT read_at FROM notification_read_state "
        "WHERE user_id = ? AND item_type = ? AND item_id = ? LIMIT 1",
        (user_id, item_type, item_id),
    )
    if rows:
        return str(rows[0][0])
    read_at = _iso()
    db.execute(
        "INSERT INTO notification_read_state "
        "(read_id, user_id, item_type, item_id, client_type, read_at, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (uuid.uuid4().hex, user_id, item_type, item_id, client_type, read_at, read_at),
    )
    return read_at


# ------------------------------------------------------------------ 统一通知服务
def emit_notification(
    tenant: str,
    user_id: str,
    *,
    title: str,
    body: str = "",
    type: str = "system",
    level: str = "info",
    link: str = "",
    related_ref: str = "",
    dedupe_key: str = "",
    mandatory: bool = False,
    batch_id: str = "",
    ttl_days: int | None = None,
    db: Any = None,
) -> tuple[str, bool]:
    """幂等写入个人通知（供批次投递与后续计费事件调用；事件与通知解耦）。

    返回 ``(notification_id, created)``；``dedupe_key`` 非空时按
    ``(user_id, dedupe_key)`` 去重。偏好仅影响非必达类型。
    """
    database = db if db is not None else _db(tenant)
    if not mandatory:
        pref = database.query(
            "SELECT enabled FROM notification_preference WHERE user_id = ? AND type = ? LIMIT 1",
            (user_id, type),
        )
        if pref and not pref[0][0]:
            return "", False
    if dedupe_key:
        rows = database.query(
            "SELECT notification_id FROM notification WHERE user_id = ? AND dedupe_key = ? LIMIT 1",
            (user_id, dedupe_key),
        )
        if rows:
            return str(rows[0][0]), False
    now = _now()
    notification_id = uuid.uuid4().hex
    expires_at = _iso(now + timedelta(days=int(ttl_days or notification_ttl_days())))
    database.execute(
        "INSERT INTO notification "
        "(notification_id, user_id, batch_id, type, title, body, content_format, level, "
        "link, related_ref, mandatory, dedupe_key, status, expires_at, archived_at, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?, 'plain', ?,?,?,?,?, 'active', ?, NULL, ?, ?)",
        (
            notification_id, user_id, batch_id, type, title[:200], body[:20000], level,
            link[:500], related_ref[:200], 1 if mandatory else 0, dedupe_key[:200],
            expires_at, _iso(now), _iso(now),
        ),
    )
    return notification_id, True


# ------------------------------------------------------------------ 公告/通知查询
def _announcement_dict(row: tuple[Any, ...], read_at: str | None) -> dict[str, Any]:
    item = dict(zip(_ANNOUNCEMENT_COLUMNS.split(', '), row))
    item["popup_enabled"] = bool(item["popup_enabled"])
    item["pinned"] = bool(item["pinned"])
    item["clients"] = _clients(item.pop("clients_json"))
    item["target_grades"] = _json_loads(item.pop("target_grades_json"), [])
    item["is_read"] = bool(read_at)
    item["read_at"] = read_at
    return item


def _user_grade(db: Any, user_id: str) -> str:
    try:
        rows = db.query(
            "SELECT grade FROM consumer_profile WHERE user_id = ? LIMIT 1", (user_id,)
        )
        return str(rows[0][0] or "") if rows else ""
    except Exception:  # noqa: BLE001 - 069 未迁移时不做年级定向
        return ""


def _announcement_visible(db: Any, *, client: str, grade: str, now_iso: str) -> list[tuple[Any, ...]]:
    rows = db.query(
        f"SELECT {_ANNOUNCEMENT_COLUMNS} FROM ops_announcement "
        "WHERE status = 'published' AND (start_at IS NULL OR start_at <= ?) "
        "AND (end_at IS NULL OR end_at > ?) "
        "ORDER BY pinned DESC, published_at DESC, created_at DESC",
        (now_iso, now_iso),
    )
    matched: list[tuple[Any, ...]] = []
    for row in rows:
        item = dict(zip(_ANNOUNCEMENT_COLUMNS.split(', '), row))
        if client not in _clients(item["clients_json"]):
            continue
        if item["target_scope"] == "grade" and grade not in _json_loads(item["target_grades_json"], []):
            continue
        matched.append(row)
    return matched


def _notification_dict(row: tuple[Any, ...], read_at: str | None) -> dict[str, Any]:
    item = dict(zip(_NOTIFICATION_COLUMNS.split(', '), row))
    item["mandatory"] = bool(item["mandatory"])
    item["is_read"] = bool(read_at)
    item["read_at"] = read_at
    return item


def _unread_counts(db: Any, user_id: str, client: str) -> dict[str, int]:
    now_iso = _iso()
    grade = _user_grade(db, user_id)
    visible = _announcement_visible(db, client=client, grade=grade, now_iso=now_iso)
    read_ann = _read_map(db, user_id, "announcement")
    ann_unread = sum(1 for row in visible if str(row[0]) not in read_ann)
    notif_rows = db.query(
        "SELECT notification_id FROM notification "
        "WHERE user_id = ? AND status = 'active' AND (expires_at IS NULL OR expires_at > ?)",
        (user_id, now_iso),
    )
    read_notif = _read_map(db, user_id, "notification")
    notif_unread = sum(1 for row in notif_rows if str(row[0]) not in read_notif)
    return {
        "notifications_unread": notif_unread,
        "announcements_unread": ann_unread,
        "total_unread": notif_unread + ann_unread,
    }


# ------------------------------------------------------------------ 维护任务处理器
def _announcement_expire_handler(payload: dict[str, Any]) -> None:
    tenant = str(payload.get("tenant") or "default")
    db = _db(tenant)
    now_iso = _iso()
    db.execute(
        "UPDATE ops_announcement SET status = 'expired', updated_at = ? "
        "WHERE status IN ('scheduled','published') AND end_at IS NOT NULL AND end_at <= ?",
        (now_iso, now_iso),
    )


def _notification_archive_handler(payload: dict[str, Any]) -> None:
    tenant = str(payload.get("tenant") or "default")
    db = _db(tenant)
    now = _now()
    now_iso = _iso(now)
    # 过期通知不计未读；归档（≠物理删除）按配置窗口
    db.execute(
        "UPDATE notification SET status = 'expired', updated_at = ? "
        "WHERE status = 'active' AND expires_at IS NOT NULL AND expires_at <= ?",
        (now_iso, now_iso),
    )
    archive_cutoff = _iso(now - timedelta(days=max(0, notification_archive_days() - notification_ttl_days())))
    db.execute(
        "UPDATE notification SET status = 'archived', archived_at = ?, updated_at = ? "
        "WHERE status = 'expired' AND expires_at IS NOT NULL AND expires_at <= ?",
        (now_iso, now_iso, archive_cutoff),
    )


def _announcement_read_cleanup_handler(payload: dict[str, Any]) -> None:
    tenant = str(payload.get("tenant") or "default")
    db = _db(tenant)
    cutoff = _iso(_now() - timedelta(days=announcement_read_retention_days()))
    db.execute(
        "DELETE FROM notification_read_state WHERE item_type = 'announcement' "
        "AND read_at <= ? AND item_id IN ("
        "SELECT announcement_id FROM ops_announcement "
        "WHERE status IN ('archived','offline','expired') "
        "AND (archived_at IS NOT NULL AND archived_at <= ? OR updated_at <= ?))",
        (cutoff, cutoff, cutoff),
    )


def _notification_delivery_handler(payload: dict[str, Any]) -> None:
    """通知批次异步投递：目标服务端解析固化后逐条幂等写入个人通知。"""
    tenant = str(payload.get("tenant") or "default")
    batch_id = str(payload.get("batch_id") or "")
    db = _db(tenant)
    rows = db.query(f"SELECT {_BATCH_COLUMNS} FROM notification_batch WHERE batch_id = ? LIMIT 1", (batch_id,))
    if not rows:
        return
    batch = dict(zip(_BATCH_COLUMNS.split(', '), rows[0]))
    now_iso = _iso()
    # 目标解析与固化：仅首次发送时解析，之后用户变化不改目标
    if not batch["target_resolved_at"]:
        user_ids = _resolve_targets(db, tenant, batch["target_scope"], _json_loads(batch["target_filter_json"], {}))
        for user_id in user_ids:
            db.execute(
                "INSERT OR IGNORE INTO notification_delivery "
                "(delivery_id, batch_id, notification_id, user_id, status, attempts, last_error, created_at, updated_at) "
                "VALUES (?,?,?,?, 'pending', 0, '', ?, ?)",
                (uuid.uuid4().hex, batch_id, "", user_id, now_iso, now_iso),
            )
        db.execute(
            "UPDATE notification_batch SET target_count = ?, resolved_count = ?, "
            "target_resolved_at = ?, status = 'processing', updated_at = ? WHERE batch_id = ?",
            (len(user_ids), len(user_ids), now_iso, now_iso, batch_id),
        )
    pending = db.query(
        "SELECT delivery_id, user_id FROM notification_delivery "
        "WHERE batch_id = ? AND status = 'pending' ORDER BY created_at LIMIT 2000",
        (batch_id,),
    )
    skipped = 0
    for delivery_id, user_id in pending:
        dedupe_key = f"batch:{batch_id}:{user_id}"
        error = ""
        try:
            notification_id, created = emit_notification(
                tenant, user_id,
                title=batch["title"], body=batch["body"], type=batch["type"],
                level=batch["level"], dedupe_key=dedupe_key,
                mandatory=batch["type"] in MANDATORY_TYPES,
                batch_id=batch_id, db=db,
            )
            if created:
                db.execute(
                    "UPDATE notification_delivery SET status = 'sent', notification_id = ?, "
                    "attempts = attempts + 1, last_error = '', updated_at = ? WHERE delivery_id = ?",
                    (notification_id, now_iso, delivery_id),
                )
            else:
                skipped += 1
                db.execute(
                    "UPDATE notification_delivery SET status = 'skipped', attempts = attempts + 1, "
                    "last_error = '偏好关闭或已存在', updated_at = ? WHERE delivery_id = ?",
                    (now_iso, delivery_id),
                )
        except Exception as exc:  # noqa: BLE001 - 单条失败不影响其他投递
            error = str(exc)[:1000]
            db.execute(
                "UPDATE notification_delivery SET status = 'failed', attempts = attempts + 1, "
                "last_error = ?, updated_at = ? WHERE delivery_id = ?",
                (error, now_iso, delivery_id),
            )
    counts = db.query(
        "SELECT status, COUNT(1) FROM notification_delivery WHERE batch_id = ? GROUP BY status",
        (batch_id,),
    )
    stat = {str(r[0]): int(r[1]) for r in counts}
    pending_left = stat.get("pending", 0)
    failed = stat.get("failed", 0)
    delivered = stat.get("sent", 0)
    status = "processing" if pending_left else ("partial_failed" if failed else "succeeded")
    db.execute(
        "UPDATE notification_batch SET status = ?, delivered_count = ?, failed_count = ?, "
        "updated_at = ? WHERE batch_id = ?",
        (status, delivered, failed, now_iso, batch_id),
    )
    if pending_left:
        raise RuntimeError(f"仍有 {pending_left} 条待投递，需继续处理")


HANDLERS = {
    "announcement_expire": _announcement_expire_handler,
    "notification_archive": _notification_archive_handler,
    "announcement_read_cleanup": _announcement_read_cleanup_handler,
    "notification_delivery": _notification_delivery_handler,
}


def enqueue_maintenance(tenant: str, *, db: Any = None) -> None:
    """入队过期/归档/阅读清理维护任务（幂等，按当天 biz_key）。"""
    today = _now().date().isoformat()
    for job_type in (
        "announcement_expire", "notification_archive", "announcement_read_cleanup",
    ):
        jobs.enqueue_job(tenant, job_type, f"{tenant}:{today}", {"tenant": tenant}, db=db)


def process_due_jobs(tenant: str, *, db: Any = None, limit: int = 10) -> dict[str, int]:
    """由维护循环或端点惰性触发；无需常驻独立 worker。"""
    enqueue_maintenance(tenant, db=db)
    return jobs.run_due_jobs(tenant, HANDLERS, db=db, limit=limit)


def _resolve_targets(db: Any, tenant: str, scope: str, filt: dict[str, Any]) -> list[str]:
    """服务端枚举白名单解析目标 user_id，不接受任意字段/SQL/表达式。"""
    if scope not in TARGET_SCOPES:
        return []
    where = ["tenant_id = ?", "status = 'active'"]
    params: list[Any] = [tenant]
    if scope == "user_ids":
        ids = [str(x) for x in (filt.get("user_ids") or []) if str(x).strip()]
        if not ids:
            return []
        where.append("user_id IN (" + ",".join("?" for _ in ids) + ")")
        params.extend(ids[:1000])
    elif scope == "account_status":
        status = str(filt.get("account_status") or "active")
        if status not in ("active", "disabled"):
            return []
        where = ["tenant_id = ?", "status = ?"]
        params = [tenant, status]
    elif scope == "client_type":
        client = str(filt.get("client_type") or "")
        if client not in CLIENT_TYPES:
            return []
        rows = db.query(
            "SELECT DISTINCT user_id FROM auth_session WHERE tenant_id = ? AND client_type = ?",
            (tenant, client),
        )
        allowed = {str(r[0]) for r in rows}
        if not allowed:
            return []
        all_rows = db.query(
            "SELECT user_id FROM auth_user WHERE " + " AND ".join(where), tuple(params)
        )
        return [str(r[0]) for r in all_rows if str(r[0]) in allowed]
    elif scope == "grade":
        grades = [str(x) for x in (filt.get("grades") or []) if str(x).strip()]
        if not grades:
            return []
        try:
            rows = db.query(
                "SELECT DISTINCT user_id FROM consumer_profile WHERE grade IN ("
                + ",".join("?" for _ in grades) + ")",
                tuple(grades),
            )
        except Exception:  # noqa: BLE001 - 069 未迁移
            return []
        allowed = {str(r[0]) for r in rows}
        if not allowed:
            return []
        all_rows = db.query(
            "SELECT user_id FROM auth_user WHERE " + " AND ".join(where), tuple(params)
        )
        return [str(r[0]) for r in all_rows if str(r[0]) in allowed]
    rows = db.query("SELECT user_id FROM auth_user WHERE " + " AND ".join(where), tuple(params))
    return [str(r[0]) for r in rows]


# ------------------------------------------------------------------ 输入模型
class AnnouncementIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=20000)
    content_format: str = Field(default="markdown", pattern="^(markdown|plain)$")
    level: str = Field(default="info", pattern="^(info|notice|warning)$")
    clients: list[str] = Field(default_factory=lambda: ["web", "miniapp"])
    target_scope: str = Field(default="all", pattern="^(all|grade)$")
    target_grades: list[str] = Field(default_factory=list)
    popup_enabled: bool = False
    pinned: bool = False
    start_at: str | None = None
    end_at: str | None = None
    reason: str | None = Field(default=None, max_length=500)


class AnnouncementPatchIn(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    body: str | None = Field(default=None, max_length=20000)
    content_format: str | None = Field(default=None, pattern="^(markdown|plain)$")
    level: str | None = Field(default=None, pattern="^(info|notice|warning)$")
    clients: list[str] | None = None
    target_scope: str | None = Field(default=None, pattern="^(all|grade)$")
    target_grades: list[str] | None = None
    popup_enabled: bool | None = None
    pinned: bool | None = None
    start_at: str | None = None
    end_at: str | None = None
    reason: str | None = Field(default=None, max_length=500)


class PublishIn(BaseModel):
    start_at: str | None = None
    end_at: str | None = None
    reason: str | None = Field(default=None, max_length=500)


class BatchIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=20000)
    content_format: str = Field(default="plain", pattern="^(markdown|plain)$")
    level: str = Field(default="info", pattern="^(info|notice|warning)$")
    type: str = Field(default="system", pattern="^(" + "|".join(NOTIFICATION_TYPES) + ")$")
    target_scope: str = Field(default="all", pattern="^(" + "|".join(TARGET_SCOPES) + ")$")
    target_filter: dict[str, Any] = Field(default_factory=dict)
    dedupe_key: str = Field(default="", max_length=200)
    reason: str | None = Field(default=None, max_length=500)


class EndConfigDraftIn(BaseModel):
    draft_version: int = Field(ge=0)
    snapshot: dict[str, Any] = Field(default_factory=dict)
    change_summary: str = Field(default="", max_length=500)
    reason: str | None = Field(default=None, max_length=500)


class EndConfigPublishIn(BaseModel):
    draft_version: int = Field(ge=0)
    reason: str | None = Field(default=None, max_length=500)


class EndConfigRollbackIn(BaseModel):
    version_id: str = Field(min_length=1)
    reason: str | None = Field(default=None, max_length=500)


class PreferenceIn(BaseModel):
    type: str = Field(pattern="^(" + "|".join(NOTIFICATION_TYPES) + ")$")
    enabled: bool


class AgentProfileIn(BaseModel):
    listing_status: str = Field(pattern="^(draft|listed|delisted)$")
    reason: str | None = Field(default=None, max_length=500)


class AgentProfileMetaIn(BaseModel):
    summary: str | None = Field(default=None, max_length=500)
    visible_clients: list[str] | None = None
    route_visibility_meta: dict[str, Any] | None = None
    reason: str | None = Field(default=None, max_length=500)


class EmergencyIn(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


def _clean_snapshot(raw: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in raw.items() if key in END_CONFIG_KEYS}


def _announcement_row(db: Any, announcement_id: str) -> dict[str, Any] | None:
    rows = db.query(
        f"SELECT {_ANNOUNCEMENT_COLUMNS} FROM ops_announcement WHERE announcement_id = ? LIMIT 1",
        (announcement_id,),
    )
    return _announcement_dict(rows[0], None) if rows else None


# ------------------------------------------------------------------ Router
def create_notification_router() -> APIRouter:
    router = APIRouter()

    # ====================================================== 消费端：端配置首页
    @router.get("/api/storefront/home")
    async def storefront_home(client: str = "web") -> JSONResponse:
        if client not in CLIENT_TYPES:
            return JSONResponse({"detail": "client 仅支持 web|miniapp"}, status_code=400)
        db = _db("default")
        try:
            process_due_jobs("default", db=db, limit=5)
            rows = db.query(
                "SELECT v.snapshot_json, v.version_id, v.published_at FROM ops_end_config c "
                "JOIN ops_end_config_version v ON v.version_id = c.active_version_id "
                "WHERE c.client = ? AND v.status = 'active' LIMIT 1",
                (client,),
            )
            if rows:
                snapshot = _clean_snapshot(_json_loads(rows[0][0], {}))
                return JSONResponse({
                    "client": client, "published": True,
                    "version_id": rows[0][1], "published_at": rows[0][2],
                    **snapshot,
                })
            return JSONResponse({
                "client": client, "published": False,
                "maintenance_mode": False, "maintenance_notice": "",
                "welcome_message": "", "placeholder_message": "",
                "chat_prompt": "", "quick_entries": [],
                "entry_visibility": {}, "feature_switches": {},
            })
        except Exception:  # noqa: BLE001 - 076 未迁移返回默认空结构（不伪造内容）
            return JSONResponse({
                "client": client, "published": False,
                "maintenance_mode": False, "maintenance_notice": "",
                "welcome_message": "", "placeholder_message": "",
                "chat_prompt": "", "quick_entries": [],
                "entry_visibility": {}, "feature_switches": {},
            })

    # ====================================================== 消费端：公告
    @router.get("/api/announcements/popup")
    async def popup_announcement(request: Request, client: str = "miniapp") -> JSONResponse:
        if client not in CLIENT_TYPES:
            return JSONResponse({"detail": "client 仅支持 web|miniapp"}, status_code=400)
        try:
            db, _tenant, _actor, user_id = _authed(request)
            process_due_jobs(db.tenant_id, db=db, limit=5)
            grade = _user_grade(db, user_id)
            visible = _announcement_visible(db, client=client, grade=grade, now_iso=_iso())
            read = _read_map(db, user_id, "announcement")
            for row in visible:
                item = _announcement_dict(row, read.get(str(row[0])))
                if item["popup_enabled"] and not item["is_read"]:
                    return JSONResponse(item)
            return JSONResponse(None)
        except Exception:  # noqa: BLE001 - 未就绪/未迁移不弹、不伪造
            return JSONResponse(None)

    @router.get("/api/announcements")
    async def list_announcements(
        request: Request, client: str = "web", page: int = 1, page_size: int = 20,
    ) -> JSONResponse:
        if client not in CLIENT_TYPES:
            return JSONResponse({"detail": "client 仅支持 web|miniapp"}, status_code=400)
        try:
            db, _tenant, _actor, user_id = _authed(request)
            process_due_jobs(db.tenant_id, db=db, limit=5)
            grade = _user_grade(db, user_id)
            visible = _announcement_visible(db, client=client, grade=grade, now_iso=_iso())
            read = _read_map(db, user_id, "announcement")
            items = [_announcement_dict(row, read.get(str(row[0]))) for row in visible]
            pg, size = _page((page, page_size))
            return JSONResponse({
                "items": items[(pg - 1) * size:pg * size],
                "total": len(items), "page": pg, "page_size": size,
                "unread_count": sum(1 for item in items if not item["is_read"]),
            })
        except Exception:  # noqa: BLE001
            return _unavailable()

    @router.get("/api/announcements/{announcement_id}")
    async def get_announcement(announcement_id: str, request: Request, client: str = "web") -> JSONResponse:
        if client not in CLIENT_TYPES:
            return JSONResponse({"detail": "client 仅支持 web|miniapp"}, status_code=400)
        try:
            db, _tenant, _actor, user_id = _authed(request)
            grade = _user_grade(db, user_id)
            for row in _announcement_visible(db, client=client, grade=grade, now_iso=_iso()):
                if str(row[0]) == announcement_id:
                    read = _read_map(db, user_id, "announcement")
                    return JSONResponse(_announcement_dict(row, read.get(announcement_id)))
            return JSONResponse({"detail": "公告不存在或已下线"}, status_code=404)
        except Exception:  # noqa: BLE001
            return _unavailable()

    @router.post("/api/announcements/{announcement_id}/read")
    async def read_announcement(announcement_id: str, request: Request, client: str = "web") -> JSONResponse:
        if client not in CLIENT_TYPES:
            return JSONResponse({"detail": "client 仅支持 web|miniapp"}, status_code=400)
        try:
            db, _tenant, _actor, user_id = _authed(request)
            grade = _user_grade(db, user_id)
            visible = {str(row[0]) for row in _announcement_visible(db, client=client, grade=grade, now_iso=_iso())}
            if announcement_id not in visible:
                return JSONResponse({"detail": "公告不存在或已下线"}, status_code=404)
            return JSONResponse({"read_at": _mark_read(db, user_id, "announcement", announcement_id, client)})
        except Exception:  # noqa: BLE001
            return _unavailable()

    @router.post("/api/announcements/read-all")
    async def read_all_announcements(request: Request, client: str = "web") -> JSONResponse:
        if client not in CLIENT_TYPES:
            return JSONResponse({"detail": "client 仅支持 web|miniapp"}, status_code=400)
        try:
            db, _tenant, _actor, user_id = _authed(request)
            grade = _user_grade(db, user_id)
            visible = [str(row[0]) for row in _announcement_visible(db, client=client, grade=grade, now_iso=_iso())]
            updated = 0
            for item_id in visible:
                before = db.query(
                    "SELECT 1 FROM notification_read_state "
                    "WHERE user_id = ? AND item_type = 'announcement' AND item_id = ?",
                    (user_id, item_id),
                )
                if not before:
                    _mark_read(db, user_id, "announcement", item_id, client)
                    updated += 1
            return JSONResponse({"updated_count": updated})
        except Exception:  # noqa: BLE001
            return _unavailable()

    # ====================================================== 消费端：个人通知
    @router.get("/api/notifications/unread-count")
    async def unread_count(request: Request, client: str = "web") -> JSONResponse:
        if client not in CLIENT_TYPES:
            return JSONResponse({"detail": "client 仅支持 web|miniapp"}, status_code=400)
        try:
            db, _tenant, _actor, user_id = _authed(request)
            process_due_jobs(db.tenant_id, db=db, limit=5)
            return JSONResponse(_unread_counts(db, user_id, client))
        except Exception:  # noqa: BLE001
            return _unavailable()

    @router.get("/api/notifications")
    async def list_notifications(
        request: Request, status: str = "all", type: str = "",
        page: int = 1, page_size: int = 20,
    ) -> JSONResponse:
        if status not in ("unread", "all"):
            return JSONResponse({"detail": "status 仅支持 unread|all"}, status_code=400)
        try:
            db, _tenant, _actor, user_id = _authed(request)
            process_due_jobs(db.tenant_id, db=db, limit=5)
            read = _read_map(db, user_id, "notification")
            now_iso = _iso()
            rows = db.query(
                f"SELECT {_NOTIFICATION_COLUMNS} FROM notification "
                "WHERE user_id = ? AND status = 'active' AND (expires_at IS NULL OR expires_at > ?) "
                "ORDER BY created_at DESC",
                (user_id, now_iso),
            )
            items = []
            for row in rows:
                item = _notification_dict(row, read.get(str(row[0])))
                if type and item["type"] != type:
                    continue
                if status == "unread" and item["is_read"]:
                    continue
                items.append(item)
            pg, size = _page((page, page_size))
            return JSONResponse({
                "items": items[(pg - 1) * size:pg * size],
                "total": len(items), "page": pg, "page_size": size,
                "unread_count": sum(1 for item in items if not item["is_read"]),
            })
        except Exception:  # noqa: BLE001
            return _unavailable()

    @router.get("/api/notifications/{notification_id}")
    async def get_notification(notification_id: str, request: Request) -> JSONResponse:
        try:
            db, _tenant, _actor, user_id = _authed(request)
            rows = db.query(
                f"SELECT {_NOTIFICATION_COLUMNS} FROM notification "
                "WHERE notification_id = ? AND user_id = ? LIMIT 1",
                (notification_id, user_id),
            )
            if not rows:
                return JSONResponse({"detail": "通知不存在"}, status_code=404)
            read = _read_map(db, user_id, "notification")
            return JSONResponse(_notification_dict(rows[0], read.get(notification_id)))
        except Exception:  # noqa: BLE001
            return _unavailable()

    @router.post("/api/notifications/{notification_id}/read")
    async def read_notification(notification_id: str, request: Request) -> JSONResponse:
        try:
            db, _tenant, _actor, user_id = _authed(request)
            rows = db.query(
                "SELECT 1 FROM notification WHERE notification_id = ? AND user_id = ? LIMIT 1",
                (notification_id, user_id),
            )
            if not rows:
                return JSONResponse({"detail": "通知不存在"}, status_code=404)
            return JSONResponse({"read_at": _mark_read(db, user_id, "notification", notification_id, "web")})
        except Exception:  # noqa: BLE001
            return _unavailable()

    @router.post("/api/notifications/read-all")
    async def read_all_notifications(request: Request) -> JSONResponse:
        try:
            db, _tenant, _actor, user_id = _authed(request)
            rows = db.query(
                "SELECT notification_id FROM notification WHERE user_id = ? AND status = 'active'",
                (user_id,),
            )
            read = _read_map(db, user_id, "notification")
            updated = 0
            for (item_id,) in rows:
                if str(item_id) not in read:
                    _mark_read(db, user_id, "notification", str(item_id), "web")
                    updated += 1
            return JSONResponse({"updated_count": updated})
        except Exception:  # noqa: BLE001
            return _unavailable()

    @router.get("/api/notification-preferences")
    async def get_preferences(request: Request) -> JSONResponse:
        try:
            db, _tenant, _actor, user_id = _authed(request)
            rows = db.query(
                "SELECT type, enabled FROM notification_preference WHERE user_id = ?", (user_id,)
            )
            return JSONResponse({
                "items": [
                    {"type": str(r[0]), "enabled": bool(r[1]), "mandatory": str(r[0]) in MANDATORY_TYPES}
                    for r in rows
                ],
                "mandatory_types": sorted(MANDATORY_TYPES),
            })
        except Exception:  # noqa: BLE001
            return _unavailable()

    @router.put("/api/notification-preferences")
    async def put_preference(body: PreferenceIn, request: Request) -> JSONResponse:
        if body.type in MANDATORY_TYPES and not body.enabled:
            return JSONResponse(
                {"detail": "必达类通知不可关闭", "code": "mandatory_notification"},
                status_code=409,
            )
        try:
            db, _tenant, _actor, user_id = _authed(request)
            db.execute(
                "INSERT INTO notification_preference (preference_id, user_id, type, enabled, updated_at) "
                "VALUES (?,?,?,?,?) ON CONFLICT (user_id, type) DO UPDATE SET enabled = excluded.enabled, "
                "updated_at = excluded.updated_at",
                (uuid.uuid4().hex, user_id, body.type, 1 if body.enabled else 0, _iso()),
            )
            return JSONResponse({"type": body.type, "enabled": body.enabled})
        except Exception:  # noqa: BLE001
            return _unavailable()

    # ====================================================== 运营端：公告管理
    @router.get("/api/ops/announcements")
    async def ops_list_announcements(
        request: Request, status: str = "", page: int = 1, page_size: int = 20,
    ) -> JSONResponse:
        db = _db("default")
        session, error = _ops_guard(db, request, "ops.announcement.read")
        if error is not None:
            return error
        assert session is not None
        try:
            where, params = [], []
            if status:
                if status not in ANNOUNCEMENT_STATUSES:
                    return JSONResponse({"detail": "未知公告状态"}, status_code=400)
                where.append("status = ?")
                params.append(status)
            clause = (" WHERE " + " AND ".join(where)) if where else ""
            total = int(db.query(f"SELECT COUNT(1) FROM ops_announcement{clause}", tuple(params))[0][0])
            pg, size = _page((page, page_size))
            rows = db.query(
                f"SELECT {_ANNOUNCEMENT_COLUMNS} FROM ops_announcement{clause} "
                "ORDER BY created_at DESC LIMIT ? OFFSET ?",
                tuple(params) + (size, (pg - 1) * size),
            )
            return JSONResponse({
                "items": [_announcement_dict(row, None) for row in rows],
                "total": total, "page": pg, "page_size": size,
            })
        except Exception:  # noqa: BLE001
            return _unavailable()

    @router.post("/api/ops/announcements")
    async def ops_create_announcement(body: AnnouncementIn, request: Request) -> JSONResponse:
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.announcement.manage")
        if error is not None:
            return error
        assert session is not None
        clients = [c for c in body.clients if c in CLIENT_TYPES]
        if not clients:
            return JSONResponse({"detail": "展示端不能为空"}, status_code=400)
        start_at, end_at = _parse_dt(body.start_at), _parse_dt(body.end_at)
        if body.start_at and start_at is None or body.end_at and end_at is None:
            return JSONResponse({"detail": "展示时间格式无效"}, status_code=400)
        if start_at and end_at and end_at <= start_at:
            return JSONResponse({"detail": "结束时间须晚于开始时间"}, status_code=400)
        announcement_id = uuid.uuid4().hex
        now_iso = _iso()
        db.execute(
            "INSERT INTO ops_announcement "
            "(announcement_id, title, body, content_format, level, clients_json, target_scope, "
            "target_grades_json, popup_enabled, pinned, start_at, end_at, status, published_at, "
            "archived_at, copied_from_announcement_id, created_by, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?, 'draft', NULL, NULL, '', ?,?,?)",
            (
                announcement_id, body.title, body.body, body.content_format, body.level,
                json.dumps(clients), body.target_scope, json.dumps(body.target_grades),
                1 if body.popup_enabled else 0, 1 if body.pinned else 0,
                _iso(start_at) if start_at else None, _iso(end_at) if end_at else None,
                session["account"]["username"], now_iso, now_iso,
            ),
        )
        item = _announcement_row(db, announcement_id)
        _ops_audit(db, request, session, action="ops.announcement.create",
                   target_type="announcement", target_id=announcement_id, reason=reason, after=item)
        return JSONResponse(item, status_code=201)

    @router.get("/api/ops/announcements/{announcement_id}")
    async def ops_get_announcement(announcement_id: str, request: Request) -> JSONResponse:
        db = _db("default")
        session, error = _ops_guard(db, request, "ops.announcement.read")
        if error is not None:
            return error
        item = _announcement_row(db, announcement_id)
        if item is None:
            return JSONResponse({"detail": "公告不存在"}, status_code=404)
        return JSONResponse(item)

    @router.patch("/api/ops/announcements/{announcement_id}")
    async def ops_patch_announcement(announcement_id: str, body: AnnouncementPatchIn, request: Request) -> JSONResponse:
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.announcement.manage")
        if error is not None:
            return error
        assert session is not None
        existing = _announcement_row(db, announcement_id)
        if existing is None:
            return JSONResponse({"detail": "公告不存在"}, status_code=404)
        if existing["status"] in ("published", "scheduled"):
            # T-01：展示中禁改正文/标题/级别/展示端（仅可改 end_at）
            locked = (
                "title", "body", "content_format", "level", "clients",
                "target_scope", "target_grades", "popup_enabled", "pinned", "start_at",
            )
            for field in locked:
                if getattr(body, field) is not None:
                    return JSONResponse(
                        {"detail": "展示中公告不可修改正文/标题/级别，请先下线或复制为新草稿",
                         "code": "announcement_content_locked"},
                        status_code=409,
                    )
        updates: dict[str, Any] = {}
        mapping = {
            "title": "title", "body": "body", "content_format": "content_format",
            "level": "level", "popup_enabled": "popup_enabled", "pinned": "pinned",
        }
        for key, column in mapping.items():
            value = getattr(body, key)
            if value is not None:
                updates[column] = (
                    (1 if value else 0) if column in ("popup_enabled", "pinned") else value
                )
        if body.clients is not None:
            clients = [c for c in body.clients if c in CLIENT_TYPES]
            if not clients:
                return JSONResponse({"detail": "展示端不能为空"}, status_code=400)
            updates["clients_json"] = json.dumps(clients)
        if body.target_grades is not None:
            updates["target_grades_json"] = json.dumps(body.target_grades)
        if body.target_scope is not None:
            updates["target_scope"] = body.target_scope
        if body.start_at:
            parsed = _parse_dt(body.start_at)
            if parsed is None:
                return JSONResponse({"detail": "开始时间格式无效"}, status_code=400)
            updates["start_at"] = _iso(parsed)
        if body.end_at:
            parsed = _parse_dt(body.end_at)
            if parsed is None:
                return JSONResponse({"detail": "结束时间格式无效"}, status_code=400)
            updates["end_at"] = _iso(parsed)
        if not updates:
            return JSONResponse(existing)
        updates["updated_at"] = _iso()
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        db.execute(
            f"UPDATE ops_announcement SET {set_clause} WHERE announcement_id = ?",
            tuple(updates.values()) + (announcement_id,),
        )
        item = _announcement_row(db, announcement_id)
        _ops_audit(db, request, session, action="ops.announcement.update",
                   target_type="announcement", target_id=announcement_id,
                   reason=reason, before=existing, after=item)
        return JSONResponse(item)

    @router.delete("/api/ops/announcements/{announcement_id}")
    async def ops_delete_announcement(announcement_id: str, request: Request) -> JSONResponse:
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.announcement.manage")
        if error is not None:
            return error
        assert session is not None
        existing = _announcement_row(db, announcement_id)
        if existing is None:
            return JSONResponse({"detail": "公告不存在"}, status_code=404)
        if existing["status"] in ("published", "scheduled"):
            return JSONResponse({"detail": "展示中/排期中公告禁删，请先下线"}, status_code=409)
        db.execute("DELETE FROM ops_announcement WHERE announcement_id = ?", (announcement_id,))
        _ops_audit(db, request, session, action="ops.announcement.delete",
                   target_type="announcement", target_id=announcement_id,
                   reason=reason, before=existing)
        return JSONResponse({"deleted": True})

    @router.post("/api/ops/announcements/{announcement_id}/publish")
    async def ops_publish_announcement(announcement_id: str, body: PublishIn, request: Request) -> JSONResponse:
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.announcement.manage")
        if error is not None:
            return error
        assert session is not None
        existing = _announcement_row(db, announcement_id)
        if existing is None:
            return JSONResponse({"detail": "公告不存在"}, status_code=404)
        if existing["status"] != "draft":
            return JSONResponse({"detail": "仅草稿可发布；展示中修改请复制新草稿"}, status_code=409)
        start_at = _parse_dt(body.start_at) if body.start_at else None
        end_at = _parse_dt(body.end_at) if body.end_at else None
        if (body.start_at and start_at is None) or (body.end_at and end_at is None):
            return JSONResponse({"detail": "展示时间格式无效"}, status_code=400)
        now = _now()
        status = "scheduled" if (start_at and start_at > now) else (
            "expired" if (end_at and end_at <= now) else "published"
        )
        db.execute(
            "UPDATE ops_announcement SET status = ?, start_at = COALESCE(?, start_at), "
            "end_at = COALESCE(?, end_at), published_at = ?, updated_at = ? WHERE announcement_id = ?",
            (
                status, _iso(start_at) if start_at else None, _iso(end_at) if end_at else None,
                _iso(now), _iso(now), announcement_id,
            ),
        )
        item = _announcement_row(db, announcement_id)
        _ops_audit(db, request, session, action="ops.announcement.publish",
                   target_type="announcement", target_id=announcement_id,
                   reason=reason, before=existing, after=item)
        return JSONResponse(item)

    @router.post("/api/ops/announcements/{announcement_id}/offline")
    async def ops_offline_announcement(announcement_id: str, request: Request) -> JSONResponse:
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.announcement.manage")
        if error is not None:
            return error
        assert session is not None
        existing = _announcement_row(db, announcement_id)
        if existing is None:
            return JSONResponse({"detail": "公告不存在"}, status_code=404)
        if existing["status"] not in ("published", "scheduled"):
            return JSONResponse({"detail": "仅展示中/排期中公告可下线"}, status_code=409)
        db.execute(
            "UPDATE ops_announcement SET status = 'offline', updated_at = ? WHERE announcement_id = ?",
            (_iso(), announcement_id),
        )
        item = _announcement_row(db, announcement_id)
        _ops_audit(db, request, session, action="ops.announcement.offline",
                   target_type="announcement", target_id=announcement_id,
                   reason=reason, before=existing, after=item)
        return JSONResponse(item)

    @router.post("/api/ops/announcements/{announcement_id}/copy")
    async def ops_copy_announcement(announcement_id: str, request: Request) -> JSONResponse:
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.announcement.manage")
        if error is not None:
            return error
        assert session is not None
        existing = _announcement_row(db, announcement_id)
        if existing is None:
            return JSONResponse({"detail": "公告不存在"}, status_code=404)
        new_id = uuid.uuid4().hex
        now_iso = _iso()
        db.execute(
            "INSERT INTO ops_announcement "
            "(announcement_id, title, body, content_format, level, clients_json, target_scope, "
            "target_grades_json, popup_enabled, pinned, start_at, end_at, status, published_at, "
            "archived_at, copied_from_announcement_id, created_by, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?, NULL, NULL, 'draft', NULL, NULL, ?, ?,?,?)",
            (
                new_id, existing["title"], existing["body"], existing["content_format"],
                existing["level"], json.dumps(existing["clients"]), existing["target_scope"],
                json.dumps(existing["target_grades"]), 1 if existing["popup_enabled"] else 0,
                1 if existing["pinned"] else 0, announcement_id,
                session["account"]["username"], now_iso, now_iso,
            ),
        )
        item = _announcement_row(db, new_id)
        _ops_audit(db, request, session, action="ops.announcement.copy",
                   target_type="announcement", target_id=new_id, reason=reason,
                   before=existing, after=item)
        return JSONResponse(item, status_code=201)

    @router.post("/api/ops/announcements/{announcement_id}/archive")
    async def ops_archive_announcement(announcement_id: str, request: Request) -> JSONResponse:
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.announcement.manage")
        if error is not None:
            return error
        assert session is not None
        existing = _announcement_row(db, announcement_id)
        if existing is None:
            return JSONResponse({"detail": "公告不存在"}, status_code=404)
        if existing["status"] in ("published", "scheduled"):
            return JSONResponse({"detail": "展示中/排期中公告禁归档，请先下线"}, status_code=409)
        now_iso = _iso()
        db.execute(
            "UPDATE ops_announcement SET status = 'archived', archived_at = ?, updated_at = ? "
            "WHERE announcement_id = ?",
            (now_iso, now_iso, announcement_id),
        )
        item = _announcement_row(db, announcement_id)
        _ops_audit(db, request, session, action="ops.announcement.archive",
                   target_type="announcement", target_id=announcement_id,
                   reason=reason, before=existing, after=item)
        return JSONResponse(item)

    # ====================================================== 运营端：通知批次
    @router.get("/api/ops/notifications")
    async def ops_list_batches(
        request: Request, status: str = "", page: int = 1, page_size: int = 20,
    ) -> JSONResponse:
        db = _db("default")
        session, error = _ops_guard(db, request, "ops.notification.read")
        if error is not None:
            return error
        where, params = [], []
        if status:
            where.append("status = ?")
            params.append(status)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        total = int(db.query(f"SELECT COUNT(1) FROM notification_batch{clause}", tuple(params))[0][0])
        pg, size = _page((page, page_size))
        rows = db.query(
            f"SELECT {_BATCH_COLUMNS} FROM notification_batch{clause} "
            "ORDER BY created_at DESC LIMIT ? OFFSET ?",
            tuple(params) + (size, (pg - 1) * size),
        )
        return JSONResponse({
            "items": [dict(zip(_BATCH_COLUMNS.split(', '), row)) for row in rows],
            "total": total, "page": pg, "page_size": size,
        })

    @router.post("/api/ops/notifications")
    async def ops_create_batch(body: BatchIn, request: Request) -> JSONResponse:
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.notification.manage")
        if error is not None:
            return error
        assert session is not None
        idempotency_key = str(request.headers.get("idempotency-key", "") or "").strip()[:200]
        dedupe_key = body.dedupe_key.strip()[:200]
        for key_name, key_value in (("idempotency_key", idempotency_key), ("dedupe_key", dedupe_key)):
            if not key_value:
                continue
            rows = db.query(
                f"SELECT {_BATCH_COLUMNS} FROM notification_batch WHERE {key_name} = ? LIMIT 1",
                (key_value,),
            )
            if rows:
                return JSONResponse(dict(zip(_BATCH_COLUMNS.split(', '), rows[0])))
        batch_id = uuid.uuid4().hex
        now_iso = _iso()
        db.execute(
            "INSERT INTO notification_batch "
            "(batch_id, title, body, content_format, level, type, target_scope, target_filter_json, "
            "dedupe_key, idempotency_key, status, target_count, resolved_count, delivered_count, "
            "failed_count, target_resolved_at, created_by, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?, 'draft', 0, 0, 0, 0, NULL, ?,?,?)",
            (
                batch_id, body.title, body.body, body.content_format, body.level, body.type,
                body.target_scope, json.dumps(body.target_filter, ensure_ascii=False),
                dedupe_key, idempotency_key, session["account"]["username"], now_iso, now_iso,
            ),
        )
        item = dict(zip(_BATCH_COLUMNS.split(', '), db.query(
            f"SELECT {_BATCH_COLUMNS} FROM notification_batch WHERE batch_id = ?", (batch_id,)
        )[0]))
        _ops_audit(db, request, session, action="ops.notification.create",
                   target_type="notification_batch", target_id=batch_id, reason=reason, after=item)
        return JSONResponse(item, status_code=201)

    @router.get("/api/ops/notifications/{batch_id}")
    async def ops_get_batch(batch_id: str, request: Request) -> JSONResponse:
        db = _db("default")
        session, error = _ops_guard(db, request, "ops.notification.read")
        if error is not None:
            return error
        rows = db.query(f"SELECT {_BATCH_COLUMNS} FROM notification_batch WHERE batch_id = ?", (batch_id,))
        if not rows:
            return JSONResponse({"detail": "批次不存在"}, status_code=404)
        return JSONResponse(dict(zip(_BATCH_COLUMNS.split(', '), rows[0])))

    @router.post("/api/ops/notifications/{batch_id}/send")
    async def ops_send_batch(batch_id: str, request: Request) -> JSONResponse:
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.notification.manage")
        if error is not None:
            return error
        assert session is not None
        rows = db.query(f"SELECT {_BATCH_COLUMNS} FROM notification_batch WHERE batch_id = ?", (batch_id,))
        if not rows:
            return JSONResponse({"detail": "批次不存在"}, status_code=404)
        batch = dict(zip(_BATCH_COLUMNS.split(', '), rows[0]))
        if batch["status"] != "draft":
            return JSONResponse({"detail": "仅草稿批次可发送，重复发送请使用 Idempotency-Key"}, status_code=409)
        # 目标数预览在响应中返回（脱敏统计），目标解析与固化在后台任务中完成
        targets = _resolve_targets(db, "default", batch["target_scope"],
                                   _json_loads(batch["target_filter_json"], {}))
        jobs.enqueue_job("default", "notification_delivery", batch_id,
                         {"tenant": "default", "batch_id": batch_id}, db=db)
        process_due_jobs("default", db=db, limit=5)
        updated = dict(zip(_BATCH_COLUMNS.split(', '), db.query(
            f"SELECT {_BATCH_COLUMNS} FROM notification_batch WHERE batch_id = ?", (batch_id,)
        )[0]))
        _ops_audit(db, request, session, action="ops.notification.send",
                   target_type="notification_batch", target_id=batch_id,
                   reason=reason, before=batch, after=updated)
        return JSONResponse({**updated, "preview_target_count": len(targets)})

    @router.post("/api/ops/notifications/{batch_id}/retry-failed")
    async def ops_retry_failed(batch_id: str, request: Request) -> JSONResponse:
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.notification.manage")
        if error is not None:
            return error
        assert session is not None
        rows = db.query("SELECT 1 FROM notification_batch WHERE batch_id = ?", (batch_id,))
        if not rows:
            return JSONResponse({"detail": "批次不存在"}, status_code=404)
        cur = db.execute(
            "UPDATE notification_delivery SET status = 'pending', last_error = '' "
            "WHERE batch_id = ? AND status = 'failed'",
            (batch_id,),
        )
        jobs.enqueue_job("default", "notification_delivery", f"retry:{batch_id}",
                         {"tenant": "default", "batch_id": batch_id}, db=db)
        process_due_jobs("default", db=db, limit=5)
        _ops_audit(db, request, session, action="ops.notification.retry_failed",
                   target_type="notification_batch", target_id=batch_id, reason=reason)
        return JSONResponse({"retried": getattr(cur, "rowcount", 0)})

    @router.get("/api/ops/notifications/{batch_id}/deliveries")
    async def ops_deliveries(batch_id: str, request: Request, page: int = 1, page_size: int = 20) -> JSONResponse:
        db = _db("default")
        session, error = _ops_guard(db, request, "ops.notification.read")
        if error is not None:
            return error
        rows = db.query("SELECT 1 FROM notification_batch WHERE batch_id = ?", (batch_id,))
        if not rows:
            return JSONResponse({"detail": "批次不存在"}, status_code=404)
        # 仅脱敏统计与投递状态，不导出完整 PII 清单
        counts = db.query(
            "SELECT status, COUNT(1) FROM notification_delivery WHERE batch_id = ? GROUP BY status",
            (batch_id,),
        )
        pg, size = _page((page, page_size))
        items = db.query(
            "SELECT delivery_id, status, attempts, last_error, created_at, updated_at "
            "FROM notification_delivery WHERE batch_id = ? ORDER BY created_at LIMIT ? OFFSET ?",
            (batch_id, size, (pg - 1) * size),
        )
        return JSONResponse({
            "summary": {str(r[0]): int(r[1]) for r in counts},
            "items": [dict(zip(("delivery_id", "status", "attempts", "last_error", "created_at", "updated_at"), r))
                      for r in items],
            "page": pg, "page_size": size,
        })

    # ====================================================== 运营端：端配置版本化（B3-2）
    @router.get("/api/ops/end-config/{client}")
    async def ops_get_end_config(client: str, request: Request) -> JSONResponse:
        if client not in CLIENT_TYPES:
            return JSONResponse({"detail": "client 仅支持 web|miniapp"}, status_code=400)
        db = _db("default")
        session, error = _ops_guard(db, request, "ops.endconfig.read")
        if error is not None:
            return error
        rows = db.query(
            "SELECT draft_json, draft_version, active_version_id, updated_at FROM ops_end_config WHERE client = ?",
            (client,),
        )
        draft = _clean_snapshot(_json_loads(rows[0][0], {})) if rows else {}
        draft_version = int(rows[0][1]) if rows else 0
        active_version_id = str(rows[0][2]) if rows else ""
        versions = db.query(
            "SELECT version_id, version_no, snapshot_json, change_summary, status, created_by, published_at "
            "FROM ops_end_config_version WHERE client = ? ORDER BY version_no DESC",
            (client,),
        )
        return JSONResponse({
            "client": client, "draft": draft, "draft_version": draft_version,
            "active_version_id": active_version_id,
            "versions": [
                {
                    "version_id": r[0], "version_no": r[1],
                    "snapshot": _clean_snapshot(_json_loads(r[2], {})),
                    "change_summary": r[3], "status": r[4],
                    "created_by": r[5], "published_at": r[6],
                }
                for r in versions
            ],
        })

    @router.put("/api/ops/end-config/{client}/draft")
    async def ops_put_end_config_draft(client: str, body: EndConfigDraftIn, request: Request) -> JSONResponse:
        if client not in CLIENT_TYPES:
            return JSONResponse({"detail": "client 仅支持 web|miniapp"}, status_code=400)
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.endconfig.manage")
        if error is not None:
            return error
        assert session is not None
        rows = db.query("SELECT draft_version FROM ops_end_config WHERE client = ?", (client,))
        current_version = int(rows[0][0]) if rows else 0
        if body.draft_version != current_version:
            return JSONResponse(
                {"detail": "草稿版本冲突，请刷新后重试", "code": "draft_version_conflict"},
                status_code=409,
            )
        snapshot = _clean_snapshot(body.snapshot)
        now_iso = _iso()
        db.execute(
            "INSERT INTO ops_end_config (client, draft_json, draft_version, active_version_id, updated_at) "
            "VALUES (?,?,?, '', ?) ON CONFLICT (client) DO UPDATE SET "
            "draft_json = excluded.draft_json, draft_version = excluded.draft_version, "
            "updated_at = excluded.updated_at",
            (client, json.dumps({**snapshot, "_change_summary": body.change_summary[:500]}, ensure_ascii=False),
             current_version + 1, now_iso),
        )
        _ops_audit(db, request, session, action="ops.endconfig.draft_save",
                   target_type="end_config", target_id=client, reason=reason,
                   after={"draft_version": current_version + 1})
        return JSONResponse({"client": client, "draft": snapshot, "draft_version": current_version + 1})

    @router.post("/api/ops/end-config/{client}/publish")
    async def ops_publish_end_config(client: str, body: EndConfigPublishIn, request: Request) -> JSONResponse:
        if client not in CLIENT_TYPES:
            return JSONResponse({"detail": "client 仅支持 web|miniapp"}, status_code=400)
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.endconfig.publish")
        if error is not None:
            return error
        assert session is not None
        rows = db.query("SELECT draft_json, draft_version FROM ops_end_config WHERE client = ?", (client,))
        if not rows or int(rows[0][1]) != body.draft_version:
            return JSONResponse({"detail": "草稿版本冲突或不存在", "code": "draft_version_conflict"}, status_code=409)
        raw = _json_loads(rows[0][0], {})
        change_summary = str(raw.pop("_change_summary", "")) if isinstance(raw, dict) else ""
        snapshot = _clean_snapshot(raw)
        max_ver = db.query(
            "SELECT COALESCE(MAX(version_no), 0) FROM ops_end_config_version WHERE client = ?", (client,)
        )[0][0]
        version_id = uuid.uuid4().hex
        now_iso = _iso()
        db.execute(
            "UPDATE ops_end_config_version SET status = 'archived' WHERE client = ? AND status = 'active'",
            (client,),
        )
        db.execute(
            "INSERT INTO ops_end_config_version "
            "(version_id, client, version_no, snapshot_json, change_summary, status, created_by, published_at, created_at) "
            "VALUES (?,?,?,?,?, 'active', ?,?,?)",
            (version_id, client, int(max_ver) + 1, json.dumps(snapshot, ensure_ascii=False),
             change_summary, session["account"]["username"], now_iso, now_iso),
        )
        db.execute(
            "UPDATE ops_end_config SET active_version_id = ?, updated_at = ? WHERE client = ?",
            (version_id, now_iso, client),
        )
        _ops_audit(db, request, session, action="ops.endconfig.publish",
                   target_type="end_config", target_id=version_id, reason=reason,
                   after={"client": client, "version_no": int(max_ver) + 1})
        return JSONResponse({"client": client, "version_id": version_id, "version_no": int(max_ver) + 1})

    @router.post("/api/ops/end-config/{client}/rollback")
    async def ops_rollback_end_config(client: str, body: EndConfigRollbackIn, request: Request) -> JSONResponse:
        if client not in CLIENT_TYPES:
            return JSONResponse({"detail": "client 仅支持 web|miniapp"}, status_code=400)
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.endconfig.publish")
        if error is not None:
            return error
        assert session is not None
        rows = db.query(
            "SELECT version_no, snapshot_json FROM ops_end_config_version "
            "WHERE version_id = ? AND client = ? LIMIT 1",
            (body.version_id, client),
        )
        if not rows:
            return JSONResponse({"detail": "历史版本不存在"}, status_code=404)
        snapshot = _clean_snapshot(_json_loads(rows[0][1], {}))
        max_ver = db.query(
            "SELECT COALESCE(MAX(version_no), 0) FROM ops_end_config_version WHERE client = ?", (client,)
        )[0][0]
        version_id = uuid.uuid4().hex
        now_iso = _iso()
        db.execute(
            "UPDATE ops_end_config_version SET status = 'archived' WHERE client = ? AND status = 'active'",
            (client,),
        )
        db.execute(
            "INSERT INTO ops_end_config_version "
            "(version_id, client, version_no, snapshot_json, change_summary, status, created_by, published_at, created_at) "
            "VALUES (?,?,?,?,?, 'active', ?,?,?)",
            (version_id, client, int(max_ver) + 1, json.dumps(snapshot, ensure_ascii=False),
             f"回滚自版本 {rows[0][0]}", session["account"]["username"], now_iso, now_iso),
        )
        db.execute(
            "UPDATE ops_end_config SET active_version_id = ?, updated_at = ? WHERE client = ?",
            (version_id, now_iso, client),
        )
        _ops_audit(db, request, session, action="ops.endconfig.rollback",
                   target_type="end_config", target_id=version_id, reason=reason,
                   after={"client": client, "from_version_id": body.version_id, "version_no": int(max_ver) + 1})
        return JSONResponse({"client": client, "version_id": version_id, "version_no": int(max_ver) + 1})

    # ====================================================== 运营端：内部智能体治理 T-10
    @router.get("/api/ops/agents/{employee_id}/profile")
    async def ops_agent_profile(employee_id: str, request: Request) -> JSONResponse:
        db = _db("default")
        session, error = _ops_guard(db, request, "ops.agent.read")
        if error is not None:
            return error
        rows = db.query(
            "SELECT employee_id, listing_status, safety_status, active_version_id, "
            "published_at, suspended_at, suspended_reason, created_at, updated_at, "
            "summary, visible_clients_json, route_visibility_meta_json, updated_by "
            "FROM ops_agent_profile WHERE employee_id = ? LIMIT 1",
            (employee_id,),
        )
        if not rows:
            return JSONResponse({
                "employee_id": employee_id, "listing_status": "draft",
                "safety_status": "normal", "active_version_id": "",
                "summary": "", "visible_clients": ["web", "miniapp", "wechat_channel"],
                "route_visibility_meta": {}, "updated_by": "",
            })
        item = dict(zip(
            ("employee_id", "listing_status", "safety_status", "active_version_id",
             "published_at", "suspended_at", "suspended_reason", "created_at", "updated_at",
             "summary", "visible_clients_json", "route_visibility_meta_json", "updated_by"),
            rows[0],
        ))
        item["summary"] = str(item.get("summary") or "")
        item["visible_clients"] = _json_loads(item.pop("visible_clients_json", "[]"), [])
        item["route_visibility_meta"] = _json_loads(item.pop("route_visibility_meta_json", "{}"), {})
        return JSONResponse(item)

    @router.patch("/api/ops/agents/{employee_id}/profile")
    async def ops_patch_agent_profile_meta(
        employee_id: str, body: AgentProfileMetaIn, request: Request,
    ) -> JSONResponse:
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.agent.manage")
        if error is not None:
            return error
        assert session is not None
        updates: dict[str, Any] = {}
        if body.summary is not None:
            updates["summary"] = body.summary.strip()[:500]
        if body.visible_clients is not None:
            allowed = {"web", "miniapp", "wechat_channel"}
            if not isinstance(body.visible_clients, list) or any(
                item not in allowed for item in body.visible_clients
            ):
                return JSONResponse(
                    {"detail": "visible_clients 仅支持 web|miniapp|wechat_channel"},
                    status_code=400,
                )
            updates["visible_clients_json"] = json.dumps(
                list(dict.fromkeys(body.visible_clients)), ensure_ascii=False,
            )
        if body.route_visibility_meta is not None:
            meta = body.route_visibility_meta
            if not isinstance(meta, dict) or len(json.dumps(meta, ensure_ascii=False)) > 2048:
                return JSONResponse({"detail": "route_visibility_meta 须为不超过 2KB 的对象"},
                                    status_code=400)
            unknown = set(meta.keys()) - {"tier", "capabilities", "route_enabled", "notes", "keywords"}
            if unknown:
                return JSONResponse(
                    {"detail": f"route_visibility_meta 含不支持键：{', '.join(sorted(unknown))}"},
                    status_code=400,
                )
            updates["route_visibility_meta_json"] = json.dumps(meta, ensure_ascii=False)
        if not updates:
            return JSONResponse({"detail": "没有可更新的字段"}, status_code=400)
        rows = db.query(
            "SELECT listing_status, safety_status, active_version_id, published_at, suspended_at, "
            "suspended_reason FROM ops_agent_profile WHERE employee_id = ? LIMIT 1",
            (employee_id,),
        )
        if rows:
            listing, safety, active_version, published_at, suspended_at, suspended_reason = rows[0]
        else:
            listing, safety, active_version, published_at, suspended_at, suspended_reason = (
                "draft", "normal", "", None, None, "",
            )
        now_iso = _iso()
        updates["updated_by"] = session["account"]["username"]
        updates["updated_at"] = now_iso
        sets = ", ".join(f"{key} = ?" for key in updates)
        if rows:
            db.execute(
                f"UPDATE ops_agent_profile SET {sets} WHERE employee_id = ?",
                (*updates.values(), employee_id),
            )
        else:
            db.execute(
                "INSERT INTO ops_agent_profile (employee_id, tenant_id, listing_status, safety_status, "
                "active_version_id, published_at, suspended_at, suspended_reason, created_at, "
                "updated_at, summary, visible_clients_json, route_visibility_meta_json, updated_by) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    employee_id, db.tenant_id, listing, safety, active_version,
                    published_at, suspended_at, suspended_reason, now_iso, now_iso,
                    updates.get("summary", ""),
                    updates.get("visible_clients_json", '["web","miniapp","wechat_channel"]'),
                    updates.get("route_visibility_meta_json", "{}"),
                    updates["updated_by"],
                ),
            )
        _ops_audit(db, request, session, action="ops.agent.profile_update",
                   target_type="agent_profile", target_id=employee_id, reason=reason,
                   after={"changed_fields": sorted(k for k in updates if k not in ("updated_at", "updated_by"))})
        return JSONResponse({"employee_id": employee_id, "updated": True})

    @router.post("/api/ops/agents/{employee_id}/publish-version")
    async def ops_publish_agent_version(employee_id: str, body: AgentProfileIn, request: Request) -> JSONResponse:
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.agent.manage")
        if error is not None:
            return error
        assert session is not None
        profile = db.query("SELECT safety_status FROM ops_agent_profile WHERE employee_id = ?", (employee_id,))
        if profile and profile[0][0] == "emergency_suspended":
            return JSONResponse({"detail": "紧急停用中禁止发布版本"}, status_code=409)
        from cangqing_product.auto_routing import create_agent_version_snapshot

        snapshot = create_agent_version_snapshot(
            db, db.tenant_id, employee_id=employee_id,
            created_by=session["account"]["username"],
        )
        assert snapshot is not None
        version_id = snapshot["version_id"]
        now_iso = _iso()
        db.execute(
            "INSERT INTO ops_agent_profile (employee_id, tenant_id, listing_status, safety_status, "
            "active_version_id, published_at, suspended_at, suspended_reason, created_at, updated_at) "
            "VALUES (?,?,?, 'normal', ?, ?, NULL, '', ?, ?) "
            "ON CONFLICT (employee_id) DO UPDATE SET listing_status = excluded.listing_status, "
            "active_version_id = excluded.active_version_id, published_at = excluded.published_at, "
            "updated_at = excluded.updated_at",
            (employee_id, db.tenant_id, body.listing_status, version_id, now_iso, now_iso, now_iso),
        )
        _ops_audit(db, request, session, action="ops.agent.publish_version",
                   target_type="agent_profile", target_id=employee_id, reason=reason,
                   after={"version_id": version_id, "version_no": snapshot["version_no"],
                          "snapshot_hash": snapshot["snapshot_hash"],
                          "listing_status": body.listing_status})
        return JSONResponse({"employee_id": employee_id, "version_id": version_id,
                             "version_no": snapshot["version_no"],
                             "listing_status": body.listing_status, "safety_status": "normal"})

    @router.post("/api/ops/agents/{employee_id}/emergency-suspend")
    async def ops_emergency_suspend(employee_id: str, body: EmergencyIn, request: Request) -> JSONResponse:
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.agent.emergency_manage")
        if error is not None:
            return error
        assert session is not None
        now_iso = _iso()
        db.execute(
            "INSERT INTO ops_agent_profile (employee_id, tenant_id, listing_status, safety_status, "
            "active_version_id, published_at, suspended_at, suspended_reason, created_at, updated_at) "
            "VALUES (?,?, 'listed', 'emergency_suspended', '', NULL, ?, ?, ?, ?) "
            "ON CONFLICT (employee_id) DO UPDATE SET safety_status = 'emergency_suspended', "
            "suspended_at = excluded.suspended_at, suspended_reason = excluded.suspended_reason, "
            "updated_at = excluded.updated_at",
            (employee_id, db.tenant_id, now_iso, body.reason[:500], now_iso, now_iso),
        )
        _ops_audit(db, request, session, action="ops.agent.emergency_suspend",
                   target_type="agent_profile", target_id=employee_id, reason=reason,
                   after={"safety_status": "emergency_suspended"})
        return JSONResponse({"employee_id": employee_id, "safety_status": "emergency_suspended"})

    @router.post("/api/ops/agents/{employee_id}/emergency-resume")
    async def ops_emergency_resume(employee_id: str, body: EmergencyIn, request: Request) -> JSONResponse:
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.agent.emergency_manage")
        if error is not None:
            return error
        assert session is not None
        now_iso = _iso()
        db.execute(
            "UPDATE ops_agent_profile SET safety_status = 'normal', suspended_at = NULL, "
            "suspended_reason = '', updated_at = ? WHERE employee_id = ?",
            (now_iso, employee_id),
        )
        _ops_audit(db, request, session, action="ops.agent.emergency_resume",
                   target_type="agent_profile", target_id=employee_id, reason=reason,
                   after={"safety_status": "normal"})
        return JSONResponse({"employee_id": employee_id, "safety_status": "normal"})

    # ====================================================== 运营端：B7-2 后台任务治理
    @router.get("/api/ops/background-jobs")
    async def ops_list_jobs(
        request: Request, status: str = "", job_type: str = "",
        page: int = 1, page_size: int = 20,
    ) -> JSONResponse:
        db = _db("default")
        session, error = _ops_guard(db, request, "ops.job.read")
        if error is not None:
            return error
        if status and status not in jobs.JOB_STATUSES:
            return JSONResponse({"detail": "未知任务状态"}, status_code=400)
        return JSONResponse(jobs.list_jobs(db, db.tenant_id, status=status, job_type=job_type,
                                           page=page, page_size=page_size))

    @router.get("/api/ops/background-jobs/{job_id}")
    async def ops_get_job(job_id: str, request: Request) -> JSONResponse:
        db = _db("default")
        session, error = _ops_guard(db, request, "ops.job.read")
        if error is not None:
            return error
        item = jobs.get_job(db, db.tenant_id, job_id)
        if item is None:
            return JSONResponse({"detail": "任务不存在"}, status_code=404)
        return JSONResponse({**item, "events": jobs.job_events(db, job_id, db.tenant_id)})

    @router.post("/api/ops/background-jobs/{job_id}/replay")
    async def ops_replay_job(job_id: str, request: Request) -> JSONResponse:
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.job.manage")
        if error is not None:
            return error
        assert session is not None
        item = jobs.replay_dead_letter_job(db, db.tenant_id, job_id)
        if item is None:
            return JSONResponse({"detail": "仅死信任务可重放"}, status_code=409)
        _ops_audit(db, request, session, action="ops.job.replay",
                   target_type="background_job", target_id=job_id, reason=reason, after=item)
        return JSONResponse(item)

    @router.post("/api/ops/background-jobs/recover")
    async def ops_recover_jobs(request: Request) -> JSONResponse:
        db = _db("default")
        session, reason, error = _ops_write_guard(db, request, "ops.job.manage")
        if error is not None:
            return error
        assert session is not None
        result = jobs.recover_stale_jobs(db.tenant_id, db=db)
        _ops_audit(db, request, session, action="ops.job.recover",
                   target_type="background_job", reason=reason, after=result)
        return JSONResponse(result)

    return router
