"""W5/B9-2 · O2 运营用户管理（migration 080）。

提供：
- 用户列表/详情/设备/聚合画像/积分摘要/登录记录/操作记录（只读，按权限裁剪脱敏）；
- 受控状态操作：封禁/解封/强制下线/注销处理/消费端数据清理；
- 全部写操作：运营会话 + 权限码 + 影响预览 + 必填原因 + 一次性 reauth +
  Idempotency-Key 幂等 + ops_audit_log；
- consumer_erase 只创建 ``cleanup_job:consumer_erase`` 清理消费端自身数据，
  不触达 Core/审计/财务，不承诺全链路彻底删除，不绕过注销冷静期。

边界：普通运营看不到私人会话正文/个人文件/Core 数据；完整手机号需
``ops.user.pii.read`` 且每次查看写审计；不提供改绑手机号/解绑第三方/重置密码/
冲突恢复/合并账号入口。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import unquote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cangqing_product.ops import (
    _audit,
    _current_session,
    _forbidden,
    _ops_db,
    _password_change_required,
    _role_permissions,
    _storage_unavailable,
    _to_dt,
)
from cangqing_product.ops_center import _consume_reauth, _decode_reason, _reauth_required

USER_ACTIONS = (
    "disable", "enable", "force_logout", "deletion_process", "erase_consumer_data", "pii_view",
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_dt(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat()


def _mask_phone(phone: str) -> str:
    value = str(phone or "").strip()
    if len(value) >= 7:
        return f"{value[:3]}****{value[-4:]}"
    return ""


def _mask_openid(openid: str) -> str:
    from cangqing_product.consumer_auth import _mask_openid as _mask

    return _mask(openid)


def _account_status(row: dict[str, Any]) -> str:
    if row.get("deleted_at"):
        return "deleted"
    if row.get("deletion_requested_at") and row.get("deletion_effective_at"):
        return "pending_deletion"
    return str(row.get("status") or "active")


def _guard(
    db: Any, request: Request, permissions: tuple[str, ...]
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    context, error = _current_session(db, request)
    if error is not None:
        return None, error
    assert context is not None
    if context["account"]["must_change_password"]:
        return None, _password_change_required()
    _role_name, granted = _role_permissions(db, context["account"]["role_id"])
    if not any(code in granted for code in permissions):
        return None, _forbidden(f"缺少权限码：{' 或 '.join(permissions)}")
    return context, None


def _find_user(db: Any, tenant: str, user_id: str) -> dict[str, Any] | None:
    rows = db.query(
        "SELECT username, user_id, display_name, status, mobile, created_at, updated_at, "
        "phone_verified_at, deletion_requested_at, deletion_effective_at, deleted_at, source "
        "FROM auth_user WHERE tenant_id = ? AND user_id = ? AND deleted_at IS NULL LIMIT 1",
        (tenant, user_id),
    )
    if not rows:
        return None
    return dict(zip(
        ("username", "user_id", "display_name", "status", "mobile", "created_at", "updated_at",
         "phone_verified_at", "deletion_requested_at", "deletion_effective_at", "deleted_at", "source"),
        rows[0],
    ))


def _wechat_summary(db: Any, tenant: str, user_id: str) -> dict[str, Any]:
    try:
        rows = db.query(
            "SELECT openid, unionid, nickname, bound_at FROM wechat_bind "
            "WHERE tenant_id = ? AND user_id = ? ORDER BY bound_at ASC",
            (tenant, user_id),
        )
    except Exception:  # noqa: BLE001
        return {"wechat_bound": False, "open_id_masked": "", "union_id_masked": "",
                "wechat_nickname": "", "provider_type": ""}
    if not rows:
        return {"wechat_bound": False, "open_id_masked": "", "union_id_masked": "",
                "wechat_nickname": "", "provider_type": ""}
    openid, unionid, nickname, bound_at = rows[0]
    provider = "miniapp" if str(openid or "").startswith(("mp:", "dev:")) else "web"
    return {
        "wechat_bound": True,
        "open_id_masked": _mask_openid(str(openid or "")),
        "union_id_masked": _mask_openid(str(unionid or "")),
        "wechat_nickname": str(nickname or ""),
        "provider_type": provider,
        "bound_at": str(bound_at or ""),
    }


def _usage_stats(db: Any, user_id: str) -> dict[str, Any]:
    try:
        rows = db.query(
            "SELECT COUNT(*), COALESCE(SUM(active_seconds),0), COALESCE(SUM(session_count),0), "
            "COALESCE(SUM(message_count),0) FROM user_daily_stat WHERE user_id = ?",
            (user_id,),
        )
        active_days, active_seconds, sessions, messages = (
            int(rows[0][0] or 0), int(rows[0][1] or 0), int(rows[0][2] or 0), int(rows[0][3] or 0)
        )
    except Exception:  # noqa: BLE001
        active_days = active_seconds = sessions = messages = 0
    try:
        preferred = db.query(
            "SELECT client_type, SUM(active_seconds) FROM user_daily_stat "
            "WHERE user_id = ? GROUP BY client_type ORDER BY SUM(active_seconds) DESC LIMIT 1",
            (user_id,),
        )
        preferred_client = str(preferred[0][0] or "") if preferred else ""
    except Exception:  # noqa: BLE001
        preferred_client = ""
    return {
        "active_days": active_days,
        "active_seconds": active_seconds,
        "session_count": sessions,
        "message_count": messages,
        "preferred_client": preferred_client,
        "source": "user_daily_stat（有效活跃事件口径）",
    }


def _credit_summary(db: Any, user_id: str) -> dict[str, Any]:
    try:
        wallet = db.query(
            "SELECT available_micro, frozen_micro, status FROM credit_wallet WHERE user_id = ? LIMIT 1",
            (user_id,),
        )
        available_micro = int(wallet[0][0] or 0) if wallet else 0
        frozen_micro = int(wallet[0][1] or 0) if wallet else 0
        wallet_status = str(wallet[0][2] or "") if wallet else ""
    except Exception:  # noqa: BLE001
        available_micro = frozen_micro = 0
        wallet_status = ""
    try:
        recharge = db.query(
            "SELECT COALESCE(SUM(recharge_cents),0), COALESCE(SUM(refund_cents),0), "
            "COALESCE(SUM(credits_consumed),0) FROM user_daily_stat WHERE user_id = ?",
            (user_id,),
        )
        recharge_cents = int(recharge[0][0] or 0) if recharge else 0
        refund_cents = int(recharge[0][1] or 0) if recharge else 0
        consumed_micro = int(recharge[0][2] or 0) if recharge else 0
    except Exception:  # noqa: BLE001
        recharge_cents = refund_cents = consumed_micro = 0
    return {
        "available_micro": available_micro,
        "frozen_micro": frozen_micro,
        "wallet_status": wallet_status,
        "recharge_cents": recharge_cents,
        "refund_cents": refund_cents,
        "credits_consumed_micro": consumed_micro,
        "source": "credit_wallet + user_daily_stat（T+1 聚合）",
    }


def _last_login(db: Any, tenant: str, user_id: str) -> str | None:
    try:
        rows = db.query(
            "SELECT MAX(COALESCE(last_seen_at, created_at)) FROM auth_session "
            "WHERE user_id = ? OR (tenant_id = ? AND username = (SELECT username FROM auth_user "
            "WHERE tenant_id = ? AND user_id = ? LIMIT 1))",
            (user_id, tenant, tenant, user_id),
        )
        return str(rows[0][0]) if rows and rows[0][0] else None
    except Exception:  # noqa: BLE001
        return None


def _user_item(
    db: Any, row: dict[str, Any], *, show_pii: bool, tenant: str,
    show_credit: bool = False, with_extras: bool = True,
) -> dict[str, Any]:
    user_id = str(row.get("user_id") or "")
    mobile = str(row.get("mobile") or "")
    username_raw = str(row.get("username") or "")
    username_display = username_raw
    if not show_pii and username_raw:
        digits = "".join(ch for ch in username_raw if ch.isdigit())
        username_display = _mask_phone(username_raw) if len(digits) >= 7 else (
            f"{username_raw[:2]}***" if len(username_raw) > 2 else "***"
        )
    wechat = _wechat_summary(db, tenant, user_id)
    usage = _usage_stats(db, user_id) if with_extras else {}
    credit = _credit_summary(db, user_id) if (with_extras and show_credit) else {}
    item: dict[str, Any] = {
        "user_id": user_id,
        "username": username_display,
        "display_name": str(row.get("display_name") or ""),
        "phone_masked": _mask_phone(mobile),
        "phone_full": mobile if show_pii else None,
        "wechat_bound": wechat["wechat_bound"],
        "open_id_masked": wechat["open_id_masked"],
        "union_id_masked": wechat["union_id_masked"],
        "wechat_nickname": wechat["wechat_nickname"],
        "wechat_provider_type": wechat["provider_type"],
        "registered_at": str(row.get("created_at") or ""),
        "last_login_at": _last_login(db, tenant, user_id),
        "status": _account_status(row),
        "deletion_requested_at": row.get("deletion_requested_at"),
        "deletion_effective_at": row.get("deletion_effective_at"),
        "source": str(row.get("source") or ""),
    }
    if with_extras:
        item["usage"] = usage
        item["credit"] = credit if show_credit else {"available": False, "reason": "无权限（需 billing.read）"}
    return item


def _impact_preview(db: Any, tenant: str, user_id: str) -> dict[str, Any]:
    """写操作影响预览：仅统计消费端自身数据，不含 Core/财务/审计。"""
    counts: dict[str, int] = {}
    for label, sql, params in (
        ("sessions", "SELECT COUNT(*) FROM session WHERE tenant_id = ? AND owner_user_id = ?", (tenant, user_id)),
        ("projects", "SELECT COUNT(*) FROM project WHERE tenant_id = ? AND owner_user_id = ?", (tenant, user_id)),
        ("devices", "SELECT COUNT(*) FROM user_device WHERE user_id = ?", (user_id,)),
        ("notifications", "SELECT COUNT(*) FROM notification WHERE user_id = ?", (user_id,)),
        ("activity_events", "SELECT COUNT(*) FROM user_activity_event WHERE user_id = ?", (user_id,)),
        ("active_sessions", "SELECT COUNT(*) FROM auth_session WHERE user_id = ? AND revoked_at IS NULL", (user_id,)),
    ):
        try:
            rows = db.query(sql, params)
            counts[label] = int(rows[0][0] or 0) if rows else 0
        except Exception:  # noqa: BLE001
            counts[label] = 0
    return {
        "consumer_data": counts,
        "core_untouched": True,
        "audit_finance_untouched": True,
        "note": "只清理消费端自身数据；Core 执行数据按现有机制保留，不承诺全链路彻底删除",
    }


def _idem_get(db: Any, idem: str, action: str, target_id: str) -> dict[str, Any] | None:
    rows = db.query(
        "SELECT response_json FROM ops_action_idempotency WHERE idem_key = ? AND action = ? AND target_id = ?",
        (idem, action, target_id),
    )
    if not rows:
        return None
    try:
        return json.loads(str(rows[0][0] or "{}"))
    except (TypeError, ValueError):
        return None


def _idem_put(db: Any, idem: str, action: str, target_id: str, response: dict[str, Any]) -> None:
    db.execute(
        "INSERT INTO ops_action_idempotency (idem_key, action, target_id, response_json, created_at) "
        "VALUES (?,?,?,?,?) ON CONFLICT (idem_key) DO NOTHING",
        (idem, action, target_id, json.dumps(response, ensure_ascii=False, default=str), _iso_dt()),
    )


def _revoke_sessions(db: Any, tenant: str, user_id: str, reason: str) -> int:
    try:
        cur = db.execute(
            "UPDATE auth_session SET revoked_at = ?, revoked_by = ?, revoked_reason = ?, "
            "refresh_token_hash = '', refresh_expires_at = NULL "
            "WHERE user_id = ? AND revoked_at IS NULL",
            (_iso_dt(), "ops", reason[:200], user_id),
        )
        return int(getattr(cur, "rowcount", 0) or 0)
    except Exception:  # noqa: BLE001
        return 0


def create_ops_users_router() -> APIRouter:
    router = APIRouter()

    # ---------------------------------------------------- 用户列表
    @router.get("/api/ops/users")
    async def ops_users_list(request: Request) -> JSONResponse:
        from cangqing_product.consumer_auth import consumer_tenant

        try:
            with _ops_db() as db:
                context, error = _guard(db, request, ("ops.user.read",))
                if error is not None:
                    return error
                assert context is not None
                actor = context["account"]
                _role_name, granted = _role_permissions(db, actor["role_id"])
                show_pii = "ops.user.pii.read" in granted
                tenant = consumer_tenant()
                query = str(request.query_params.get("q") or "").strip()[:64]
                status = str(request.query_params.get("status") or "").strip()
                reg_from = str(request.query_params.get("registered_from") or "").strip()
                reg_to = str(request.query_params.get("registered_to") or "").strip()
                sort = str(request.query_params.get("sort") or "created_at_desc").strip()
                page = max(1, int(request.query_params.get("page") or 1))
                page_size = max(1, min(int(request.query_params.get("page_size") or 20), 100))

                where = ["tenant_id = ?"]
                params: list[Any] = [tenant]
                if query:
                    where.append("(user_id LIKE ? OR username LIKE ? OR mobile LIKE ?)")
                    params.extend([f"%{query}%"] * 3)
                if status in ("active", "disabled", "pending_deletion", "deleted"):
                    if status == "pending_deletion":
                        where.append("deletion_requested_at IS NOT NULL AND deletion_effective_at IS NOT NULL AND deleted_at IS NULL")
                    elif status == "deleted":
                        where.append("deleted_at IS NOT NULL")
                    else:
                        where.append("status = ? AND deleted_at IS NULL AND deletion_requested_at IS NULL")
                        params.append(status)
                else:
                    where.append("deleted_at IS NULL")
                if reg_from:
                    where.append("created_at >= ?")
                    params.append(reg_from)
                if reg_to:
                    where.append("created_at <= ?")
                    params.append(reg_to)
                order_by = {
                    "created_at_desc": "created_at DESC", "created_at_asc": "created_at ASC",
                    "updated_at_desc": "updated_at DESC",
                }.get(sort, "created_at DESC")
                clause = " AND ".join(where)
                total_rows = db.query(f"SELECT COUNT(*) FROM auth_user WHERE {clause}", tuple(params))
                total = int(total_rows[0][0] or 0) if total_rows else 0
                rows = db.query(
                    f"SELECT username, user_id, display_name, status, mobile, created_at, updated_at, "
                    f"phone_verified_at, deletion_requested_at, deletion_effective_at, deleted_at, source "
                    f"FROM auth_user WHERE {clause} ORDER BY {order_by} LIMIT ? OFFSET ?",
                    tuple(params + [page_size, (page - 1) * page_size]),
                )
                columns = ("username", "user_id", "display_name", "status", "mobile", "created_at",
                           "updated_at", "phone_verified_at", "deletion_requested_at",
                           "deletion_effective_at", "deleted_at", "source")
                show_credit = "billing.read" in granted
                items = [_user_item(db, dict(zip(columns, row)), show_pii=show_pii,
                                    show_credit=show_credit, tenant=tenant)
                         for row in rows]
                if show_pii and items:
                    _audit(
                        db, request, account_id=actor["account_id"], account_name=actor["username"],
                        action="ops.user.pii.view", target_type="consumer_user", target_id="",
                        after={"query": query, "rows": len(items)}, reason="用户列表查看完整手机号",
                    )
                return JSONResponse({"total": total, "page": page, "page_size": page_size,
                                     "items": items, "pii_granted": show_pii})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ---------------------------------------------------- 影响预览
    @router.get("/api/ops/users/{user_id}/impact")
    async def ops_user_impact(user_id: str, request: Request) -> JSONResponse:
        from cangqing_product.consumer_auth import consumer_tenant

        try:
            with _ops_db() as db:
                _ctx, error = _guard(db, request, ("ops.user.read", "ops.user.manage", "ops.user.erase"))
                if error is not None:
                    return error
                target = _find_user(db, consumer_tenant(), user_id)
                if target is None:
                    return JSONResponse({"detail": "用户不存在"}, status_code=404)
                return JSONResponse(_impact_preview(db, consumer_tenant(), user_id))
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ---------------------------------------------------- 用户详情
    @router.get("/api/ops/users/{user_id}")
    async def ops_user_detail(user_id: str, request: Request) -> JSONResponse:
        from cangqing_product.consumer_auth import consumer_tenant

        try:
            with _ops_db() as db:
                context, error = _guard(db, request, ("ops.user.read",))
                if error is not None:
                    return error
                assert context is not None
                actor = context["account"]
                _role_name, granted = _role_permissions(db, actor["role_id"])
                show_pii = "ops.user.pii.read" in granted
                tenant = consumer_tenant()
                target = _find_user(db, tenant, user_id)
                if target is None:
                    return JSONResponse({"detail": "用户不存在"}, status_code=404)
                item = _user_item(db, target, show_pii=show_pii,
                                  show_credit="billing.read" in granted, tenant=tenant)
                if show_pii:
                    _audit(
                        db, request, account_id=actor["account_id"], account_name=actor["username"],
                        action="ops.user.pii.view", target_type="consumer_user", target_id=user_id,
                        after={"phone_full": target.get("mobile")}, reason="查看用户详情完整手机号",
                    )
                item["privacy_consents"] = _privacy_consents(db, tenant, user_id) if "ops.privacy.read" in granted else None
                item["credit_summary"] = (
                    {"available": True, "data": _credit_summary(db, user_id)}
                    if "billing.read" in granted else
                    {"available": False, "reason": "无权限（需 billing.read）"}
                )
                item["impact"] = _impact_preview(db, tenant, user_id)
                return JSONResponse(item)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/ops/users/{user_id}/devices")
    async def ops_user_devices(user_id: str, request: Request) -> JSONResponse:
        from cangqing_product.consumer_auth import consumer_tenant

        try:
            with _ops_db() as db:
                _ctx, error = _guard(db, request, ("ops.user.read",))
                if error is not None:
                    return error
                tenant = consumer_tenant()
                if _find_user(db, tenant, user_id) is None:
                    return JSONResponse({"detail": "用户不存在"}, status_code=404)
                try:
                    rows = db.query(
                        "SELECT device_id, client_type, device_type, device_model, os_name, os_version, "
                        "browser_name, browser_version, app_version, first_seen_at, last_seen_at, "
                        "last_ip_masked, status FROM user_device WHERE user_id = ? ORDER BY last_seen_at DESC",
                        (user_id,),
                    )
                except Exception:  # noqa: BLE001
                    rows = []
                items = []
                for row in rows:
                    items.append(dict(zip(
                        ("device_id", "client_type", "device_type", "device_model", "os_name",
                         "os_version", "browser_name", "browser_version", "app_version",
                         "first_seen_at", "last_seen_at", "last_ip_masked", "status"),
                        row,
                    )))
                return JSONResponse({"items": items, "device_key_hash_exposed": False})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/ops/users/{user_id}/stats")
    async def ops_user_stats(user_id: str, request: Request) -> JSONResponse:
        from cangqing_product.consumer_auth import consumer_tenant

        try:
            with _ops_db() as db:
                _ctx, error = _guard(db, request, ("ops.user.read",))
                if error is not None:
                    return error
                if _find_user(db, consumer_tenant(), user_id) is None:
                    return JSONResponse({"detail": "用户不存在"}, status_code=404)
                return JSONResponse(_usage_stats(db, user_id))
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/ops/users/{user_id}/credit-summary")
    async def ops_user_credit_summary(user_id: str, request: Request) -> JSONResponse:
        from cangqing_product.consumer_auth import consumer_tenant

        try:
            with _ops_db() as db:
                context, error = _guard(db, request, ("ops.user.read",))
                if error is not None:
                    return error
                assert context is not None
                _role_name, granted = _role_permissions(db, context["account"]["role_id"])
                if "billing.read" not in granted:
                    return JSONResponse({"available": False, "reason": "无权限（需 billing.read）"})
                if _find_user(db, consumer_tenant(), user_id) is None:
                    return JSONResponse({"detail": "用户不存在"}, status_code=404)
                from cangqing_product.billing import billing_mode

                if billing_mode() == "off":
                    return JSONResponse({"available": False, "reason": "依赖计费/未开通"})
                return JSONResponse({"available": True, "data": _credit_summary(db, user_id)})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/ops/users/{user_id}/login-records")
    async def ops_user_login_records(user_id: str, request: Request) -> JSONResponse:
        from cangqing_product.consumer_auth import consumer_tenant

        try:
            with _ops_db() as db:
                _ctx, error = _guard(db, request, ("ops.user.read",))
                if error is not None:
                    return error
                tenant = consumer_tenant()
                if _find_user(db, tenant, user_id) is None:
                    return JSONResponse({"detail": "用户不存在"}, status_code=404)
                try:
                    rows = db.query(
                        "SELECT id, client_type, device_info, user_agent, created_at, last_seen_at, "
                        "expires_at, revoked_at, revoked_reason FROM auth_session "
                        "WHERE user_id = ? ORDER BY created_at DESC LIMIT 100",
                        (user_id,),
                    )
                except Exception:  # noqa: BLE001
                    rows = []
                items = [{
                    "session_id": str(r[0]), "client_type": str(r[1] or ""),
                    "device_summary": str(r[2] or "")[:120],
                    "user_agent_summary": str(r[3] or "")[:120],
                    "created_at": str(r[4] or ""), "last_seen_at": str(r[5] or ""),
                    "expires_at": str(r[6] or ""), "revoked_at": r[7],
                    "revoked_reason": str(r[8] or ""), "ip_masked": "***",
                } for r in rows]
                return JSONResponse({"items": items})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/ops/users/{user_id}/audit")
    async def ops_user_audit(user_id: str, request: Request) -> JSONResponse:
        from cangqing_product.consumer_auth import consumer_tenant

        try:
            with _ops_db() as db:
                _ctx, error = _guard(db, request, ("ops.user.read",))
                if error is not None:
                    return error
                if _find_user(db, consumer_tenant(), user_id) is None:
                    return JSONResponse({"detail": "用户不存在"}, status_code=404)
                rows = db.query(
                    "SELECT audit_id, action, before_json, after_json, reason, result, created_at "
                    "FROM ops_audit_log WHERE target_type = 'consumer_user' AND target_id = ? "
                    "ORDER BY created_at DESC LIMIT 100",
                    (user_id,),
                )
                items = [{
                    "audit_id": str(r[0]), "action": str(r[1]),
                    "before": _safe_json(r[2]), "after": _safe_json(r[3]),
                    "reason": str(r[4] or ""), "result": str(r[5] or ""),
                    "created_at": str(r[6] or ""),
                } for r in rows]
                return JSONResponse({"items": items})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ---------------------------------------------------- 写操作统一入口
    def _do_action(
        request: Request, user_id: str, action: str, permission: str,
        executor: Any,
    ) -> JSONResponse:
        from cangqing_product.consumer_auth import consumer_tenant

        try:
            with _ops_db() as db:
                context, error = _guard(db, request, (permission,))
                if error is not None:
                    return error
                assert context is not None
                actor = context["account"]
                reason = _decode_reason(request)
                if not reason:
                    return JSONResponse({"detail": "写操作需提供 X-Ops-Reason 原因"}, status_code=400)
                idem = str(request.headers.get("idempotency-key", "") or "").strip()[:128]
                if not idem:
                    return JSONResponse({"detail": "写操作需提供 Idempotency-Key"}, status_code=400)
                cached = _idem_get(db, idem, action, user_id)
                if cached is not None:
                    return JSONResponse({**cached, "duplicate": True})
                if not _consume_reauth(db, request, actor["account_id"]):
                    return _reauth_required()
                tenant = consumer_tenant()
                target = _find_user(db, tenant, user_id)
                if target is None:
                    return JSONResponse({"detail": "用户不存在"}, status_code=404)
                impact = _impact_preview(db, tenant, user_id)
                result = executor(db, tenant, target, actor, reason, impact)
                if isinstance(result, JSONResponse):
                    return result
                response = {"detail": "操作成功", "action": action, "user_id": user_id,
                            "impact": impact, **result}
                _idem_put(db, idem, action, user_id, response)
                _audit(
                    db, request, account_id=actor["account_id"], account_name=actor["username"],
                    action="ops.user." + action, target_type="consumer_user", target_id=user_id,
                    before={"status": _account_status(target), "mobile_masked": _mask_phone(str(target.get("mobile") or ""))},
                    after={k: v for k, v in response.items() if k != "impact"},
                    reason=reason,
                )
                return JSONResponse(response)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    def _disable(db, tenant, target, actor, reason, impact):
        now = _iso_dt()
        db.execute("UPDATE auth_user SET status = 'disabled', updated_at = ? WHERE tenant_id = ? AND user_id = ?",
                   (now, tenant, target["user_id"]))
        revoked = _revoke_sessions(db, tenant, target["user_id"], reason)
        return {"status": "disabled", "sessions_revoked": revoked}

    def _enable(db, tenant, target, actor, reason, impact):
        if target.get("deleted_at"):
            return JSONResponse({"detail": "已注销用户不可解封"}, status_code=409)
        db.execute("UPDATE auth_user SET status = 'active', updated_at = ? WHERE tenant_id = ? AND user_id = ?",
                   (_iso_dt(), tenant, target["user_id"]))
        return {"status": "active", "note": "旧会话不复用，需重新登录"}

    def _force_logout(db, tenant, target, actor, reason, impact):
        revoked = _revoke_sessions(db, tenant, target["user_id"], reason)
        return {"sessions_revoked": revoked, "data_deleted": False}

    def _deletion_process(db, tenant, target, actor, reason, impact):
        """受控注销处理：遵循 30 天冷静期/撤销/期满，不绕过、不伪造立即删除。"""
        requested = _to_dt(target.get("deletion_requested_at"))
        effective = _to_dt(target.get("deletion_effective_at"))
        if requested is None or effective is None:
            return JSONResponse(
                {"detail": "用户未申请注销，运营不可绕过流程直接删除", "code": "no_deletion_request"},
                status_code=400,
            )
        if _now() < effective:
            return JSONResponse(
                {"detail": "注销冷静期内，不可提前完成或撤销运营侧操作", "code": "deletion_cooling_off",
                 "deletion_effective_at": target.get("deletion_effective_at")},
                status_code=409,
            )
        from cangqing_product.billing_commerce import complete_account_deletion

        cleaned = complete_account_deletion(db, target, actor=actor["username"])
        return {"status": "deleted", "cleaned": cleaned, "core_untouched": True}

    def _erase_consumer_data(db, tenant, target, actor, reason, impact):
        """创建 cleanup_job:consumer_erase（只清消费端数据，不触达 Core/审计/财务）。"""
        from cangqing_product.consumer_workspace import _insert_job, _new_job_steps

        user_id = target["user_id"]
        biz_key = f"user:{user_id}"
        job_id = _insert_job(db, tenant, job_type="consumer_erase", biz_key=biz_key, run_at=_iso_dt())
        _new_job_steps(db, tenant, job_id, ["projects_and_recycle", "sessions_and_messages", "profile_devices_notifications"])
        return {"cleanup_job_id": job_id, "job_type": "consumer_erase",
                "status": "pending", "core_untouched": True,
                "note": "只清消费端数据，不改 Core/审计/财务，不承诺全链路彻底删除"}

    @router.post("/api/ops/users/{user_id}/disable")
    async def ops_user_disable(user_id: str, request: Request) -> JSONResponse:
        return _do_action(request, user_id, "disable", "ops.user.manage", _disable)

    @router.post("/api/ops/users/{user_id}/enable")
    async def ops_user_enable(user_id: str, request: Request) -> JSONResponse:
        return _do_action(request, user_id, "enable", "ops.user.manage", _enable)

    @router.post("/api/ops/users/{user_id}/force-logout")
    async def ops_user_force_logout(user_id: str, request: Request) -> JSONResponse:
        return _do_action(request, user_id, "force_logout", "ops.user.manage", _force_logout)

    @router.post("/api/ops/users/{user_id}/deletion/process")
    async def ops_user_deletion_process(user_id: str, request: Request) -> JSONResponse:
        return _do_action(request, user_id, "deletion_process", "ops.user.manage", _deletion_process)

    @router.post("/api/ops/users/{user_id}/erase-consumer-data")
    async def ops_user_erase_consumer_data(user_id: str, request: Request) -> JSONResponse:
        return _do_action(request, user_id, "erase_consumer_data", "ops.user.erase", _erase_consumer_data)

    @router.get("/api/ops/cleanup-jobs/{job_id}")
    async def ops_cleanup_job_status(job_id: str, request: Request) -> JSONResponse:
        from cangqing_product.consumer_auth import consumer_tenant

        try:
            with _ops_db() as db:
                _ctx, error = _guard(db, request, ("ops.user.read", "ops.user.manage", "ops.user.erase"))
                if error is not None:
                    return error
                rows = db.query(
                    "SELECT id, job_type, biz_key, status, attempts, max_attempts, last_error, "
                    "created_at, updated_at FROM cleanup_job WHERE id = ? AND tenant_id = ? LIMIT 1",
                    (job_id, consumer_tenant()),
                )
                if not rows:
                    return JSONResponse({"detail": "清理任务不存在"}, status_code=404)
                job = dict(zip(("job_id", "job_type", "biz_key", "status", "attempts",
                                "max_attempts", "last_error", "created_at", "updated_at"), rows[0]))
                steps = db.query(
                    "SELECT step_no, name, status, detail FROM cleanup_job_step "
                    "WHERE job_id = ? ORDER BY step_no",
                    (job_id,),
                )
                job["steps"] = [{"step_no": s[0], "name": str(s[1]), "status": str(s[2]),
                                 "detail": str(s[3] or "")} for s in steps]
                return JSONResponse(job)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    return router


def _safe_json(raw: Any) -> dict[str, Any]:
    try:
        return json.loads(str(raw or "{}"))
    except (TypeError, ValueError):
        return {}


def _privacy_consents(db: Any, tenant: str, user_id: str) -> list[dict[str, Any]]:
    try:
        rows = db.query(
            "SELECT doc_type, doc_version, client_type, accepted_at FROM privacy_consent_record "
            "WHERE user_id = ? ORDER BY accepted_at DESC LIMIT 50",
            (user_id,),
        )
        return [{"doc_type": str(r[0]), "doc_version": str(r[1]), "client_type": str(r[2]),
                 "accepted_at": str(r[3] or "")} for r in rows]
    except Exception:  # noqa: BLE001
        return []
