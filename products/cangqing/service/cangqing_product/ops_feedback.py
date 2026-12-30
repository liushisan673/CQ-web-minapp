"""W5/B6 收尾 · 用户反馈状态流转/乐观锁与补偿联动（migration 081）。

消费端（真实写库，供后续 Web/小程序接入，本波不新增前端入口）：
- ``POST /api/feedback``、``GET /api/feedback``（仅本人，脱敏）

运营端（O2 用户反馈）：
- ``GET /api/ops/feedback``（状态/分类/客户端/时间筛选 + 服务端分页）
- ``GET /api/ops/feedback/{feedback_id}``
- ``PATCH /api/ops/feedback/{feedback_id}``（状态流转/备注/乐观锁 version 冲突 409/
  补偿联动走 B5-1 ``grant_credits`` 并回写 ``compensation_tx_id``/留审计）

边界：不把私人会话正文/文件内容扩散到反馈页；补偿联动需 ``billing.account.adjust``
且计费模式非 ``off``，未就绪明确拒绝不伪造成功；所有写操作需运营会话+权限+原因+
一次性 reauth+幂等键+``ops_audit_log``。
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from cangqing_product.ops import (
    _audit,
    _current_session,
    _forbidden,
    _ops_db,
    _password_change_required,
    _role_permissions,
    _storage_unavailable,
)
from cangqing_product.ops_center import _consume_reauth, _decode_reason, _reauth_required

FEEDBACK_CATEGORIES = ("other", "bug", "suggestion", "complaint", "content", "account")
FEEDBACK_STATUSES = ("pending", "in_progress", "resolved", "rejected")
STATUS_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "pending": ("in_progress", "resolved", "rejected"),
    "in_progress": ("resolved", "rejected"),
    "resolved": (),
    "rejected": (),
}
_FEEDBACK_COLUMNS = (
    "feedback_id, tenant_id, user_id, client_type, category, content, contact_masked, "
    "status, version, assignee_id, handling_note, compensation_tx_id, created_at, "
    "updated_at, handled_at"
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat()


def _mask_contact(value: str) -> str:
    text = str(value or "").strip()[:120]
    if not text:
        return ""
    if "@" in text:
        name, _, domain = text.partition("@")
        return f"{name[:2]}***@{domain}" if len(name) > 2 else f"***@{domain}"
    digits = re.sub(r"\D", "", text)
    if len(digits) >= 7:
        return f"{digits[:3]}****{digits[-4:]}"
    return "***"


def _feedback_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    return dict(zip(
        ("feedback_id", "tenant_id", "user_id", "client_type", "category", "content",
         "contact_masked", "status", "version", "assignee_id", "handling_note",
         "compensation_tx_id", "created_at", "updated_at", "handled_at"),
        row,
    ))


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
        (idem, action, target_id, json.dumps(response, ensure_ascii=False, default=str), _iso()),
    )


class FeedbackSubmitIn(BaseModel):
    category: str = Field(default="other", pattern="^(other|bug|suggestion|complaint|content|account)$")
    content: str = Field(min_length=1, max_length=1000)
    contact: str | None = Field(default=None, max_length=120)
    client_type: str = Field(default="web", pattern="^(web|miniapp)$")


class FeedbackPatchIn(BaseModel):
    version: int = Field(ge=1)
    status: str | None = Field(default=None, pattern="^(pending|in_progress|resolved|rejected)$")
    handling_note: str | None = Field(default=None, max_length=1000)
    compensation_micro: int | None = Field(default=None, ge=1)
    compensation_reason: str | None = Field(default=None, max_length=500)


def create_ops_feedback_router() -> APIRouter:
    router = APIRouter()

    # ---------------------------------------------------- 消费端：提交/查询本人反馈
    @router.post("/api/feedback", status_code=201)
    async def consumer_feedback_submit(body: FeedbackSubmitIn, request: Request) -> JSONResponse:
        from cangqing_product.consumer import profile_user_id
        from cangqing_product.identity import gateway_actor

        try:
            actor, _role, tenant = gateway_actor(request)
            user_id = profile_user_id(tenant, actor)
            if not user_id:
                return JSONResponse({"detail": "未登录"}, status_code=401)
            now = _iso()
            feedback_id = uuid.uuid4().hex
            with _ops_db() as db:
                db.execute(
                    "INSERT INTO ops_feedback "
                    "(feedback_id, tenant_id, user_id, client_type, category, content, contact_masked, "
                    "status, version, assignee_id, handling_note, compensation_tx_id, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?, 'pending', 1, '', '', '', ?, ?)",
                    (feedback_id, tenant, user_id, body.client_type, body.category,
                     body.content.strip(), _mask_contact(body.contact or ""), now, now),
                )
            return JSONResponse({"feedback_id": feedback_id, "status": "pending", "version": 1}, status_code=201)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/feedback")
    async def consumer_feedback_list(request: Request) -> JSONResponse:
        from cangqing_product.consumer import profile_user_id
        from cangqing_product.identity import gateway_actor

        try:
            actor, _role, tenant = gateway_actor(request)
            user_id = profile_user_id(tenant, actor)
            if not user_id:
                return JSONResponse({"detail": "未登录"}, status_code=401)
            with _ops_db() as db:
                rows = db.query(
                    f"SELECT {_FEEDBACK_COLUMNS} FROM ops_feedback WHERE tenant_id = ? AND user_id = ? "
                    "ORDER BY created_at DESC LIMIT 50",
                    (tenant, user_id),
                )
                items = [{k: v for k, v in _feedback_dict(r).items()
                          if k in ("feedback_id", "category", "content", "status", "version",
                                   "handling_note", "created_at", "updated_at", "handled_at")}
                         for r in rows]
                return JSONResponse({"items": items})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ---------------------------------------------------- 运营端：反馈列表/详情
    @router.get("/api/ops/feedback")
    async def ops_feedback_list(request: Request) -> JSONResponse:
        from cangqing_product.consumer_auth import consumer_tenant

        try:
            with _ops_db() as db:
                _ctx, error = _guard(db, request, ("ops.feedback.read",))
                if error is not None:
                    return error
                q = str(request.query_params.get("q") or "").strip()[:64]
                status = str(request.query_params.get("status") or "").strip()
                category = str(request.query_params.get("category") or "").strip()
                client = str(request.query_params.get("client") or "").strip()
                created_from = str(request.query_params.get("created_from") or "").strip()
                created_to = str(request.query_params.get("created_to") or "").strip()
                page = max(1, int(request.query_params.get("page") or 1))
                page_size = max(1, min(int(request.query_params.get("page_size") or 20), 100))
                where = ["tenant_id = ?"]
                params: list[Any] = [consumer_tenant()]
                if q:
                    where.append("(feedback_id LIKE ? OR user_id LIKE ? OR content LIKE ?)")
                    params.extend([f"%{q}%"] * 3)
                if status in FEEDBACK_STATUSES:
                    where.append("status = ?")
                    params.append(status)
                if category in FEEDBACK_CATEGORIES:
                    where.append("category = ?")
                    params.append(category)
                if client in ("web", "miniapp", "wechat_channel"):
                    where.append("client_type = ?")
                    params.append(client)
                if created_from:
                    where.append("created_at >= ?")
                    params.append(created_from)
                if created_to:
                    where.append("created_at <= ?")
                    params.append(created_to)
                clause = " AND ".join(where)
                total = db.query(f"SELECT COUNT(*) FROM ops_feedback WHERE {clause}", tuple(params))
                rows = db.query(
                    f"SELECT {_FEEDBACK_COLUMNS} FROM ops_feedback WHERE {clause} "
                    "ORDER BY created_at DESC LIMIT ? OFFSET ?",
                    tuple(params + [page_size, (page - 1) * page_size]),
                )
                return JSONResponse({
                    "total": int(total[0][0] or 0) if total else 0,
                    "page": page, "page_size": page_size,
                    "statuses": FEEDBACK_STATUSES, "categories": FEEDBACK_CATEGORIES,
                    "items": [_feedback_dict(r) for r in rows],
                })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/ops/feedback/{feedback_id}")
    async def ops_feedback_detail(feedback_id: str, request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                _ctx, error = _guard(db, request, ("ops.feedback.read",))
                if error is not None:
                    return error
                rows = db.query(
                    f"SELECT {_FEEDBACK_COLUMNS} FROM ops_feedback WHERE feedback_id = ? LIMIT 1",
                    (feedback_id,),
                )
                if not rows:
                    return JSONResponse({"detail": "反馈不存在"}, status_code=404)
                item = _feedback_dict(rows[0])
                item["allowed_transitions"] = list(STATUS_TRANSITIONS.get(item["status"], ()))
                return JSONResponse(item)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ---------------------------------------------------- 运营端：状态流转/乐观锁/补偿联动
    @router.patch("/api/ops/feedback/{feedback_id}")
    async def ops_feedback_patch(feedback_id: str, body: FeedbackPatchIn, request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, error = _guard(db, request, ("ops.feedback.manage",))
                if error is not None:
                    return error
                assert context is not None
                actor = context["account"]
                _role_name, granted = _role_permissions(db, actor["role_id"])
                reason = _decode_reason(request)
                if not reason:
                    return JSONResponse({"detail": "写操作需提供 X-Ops-Reason 原因"}, status_code=400)
                idem = str(request.headers.get("idempotency-key", "") or "").strip()[:128]
                if not idem:
                    return JSONResponse({"detail": "写操作需提供 Idempotency-Key"}, status_code=400)
                cached = _idem_get(db, idem, "feedback_patch", feedback_id)
                if cached is not None:
                    return JSONResponse({**cached, "duplicate": True})
                if not _consume_reauth(db, request, actor["account_id"]):
                    return _reauth_required()
                rows = db.query(
                    f"SELECT {_FEEDBACK_COLUMNS} FROM ops_feedback WHERE feedback_id = ? LIMIT 1",
                    (feedback_id,),
                )
                if not rows:
                    return JSONResponse({"detail": "反馈不存在"}, status_code=404)
                current = _feedback_dict(rows[0])
                if int(current["version"]) != body.version:
                    return JSONResponse(
                        {"detail": "反馈已被他人处理，请刷新后重试", "code": "feedback_version_conflict",
                         "current_version": current["version"], "current_status": current["status"],
                         "current_assignee": current["assignee_id"]},
                        status_code=409,
                    )
                target_status = body.status or current["status"]
                if target_status != current["status"]:
                    if target_status not in STATUS_TRANSITIONS.get(current["status"], ()):
                        return JSONResponse(
                            {"detail": f"不允许从 {current['status']} 流转到 {target_status}",
                             "code": "invalid_status_transition"},
                            status_code=400,
                        )
                compensation = None
                if body.compensation_micro is not None:
                    if "billing.account.adjust" not in granted:
                        return JSONResponse({"detail": "缺少权限码：billing.account.adjust"}, status_code=403)
                    from cangqing_product.billing import billing_mode, billing_audit, grant_credits

                    if billing_mode() == "off":
                        return JSONResponse(
                            {"detail": "补偿联动依赖计费/未开通（当前计费模式 off）",
                             "code": "billing_not_available"},
                            status_code=409,
                        )
                    compensation = grant_credits(
                        db, user_id=current["user_id"], amount_micro=body.compensation_micro,
                        source="ADJUST_COMPENSATION", source_ref=f"feedback:{feedback_id}",
                        reason=str(body.compensation_reason or reason),
                        actor=actor["username"],
                        idempotency_key=f"feedback-comp:{feedback_id}:{idem}",
                        tenant_id=current["tenant_id"],
                    )
                    if compensation["status"] in ("frozen", "invalid"):
                        return JSONResponse(
                            {"detail": compensation.get("detail", "补偿发放被拒绝"), **compensation},
                            status_code=409,
                        )
                    billing_audit(
                        db, request, action="billing.account.feedback_compensation",
                        target_type="ops_feedback", target_id=feedback_id,
                        actor_account_id=actor["account_id"], actor_name=actor["username"],
                        reason=reason, after=compensation,
                    )

                now = _iso()
                compensation_tx_id = current["compensation_tx_id"] or (
                    str(compensation.get("lot_id") or "") if compensation else ""
                )
                handling_note = body.handling_note if body.handling_note is not None else current["handling_note"]
                # 乐观锁条件更新（WHERE version = ?），并发竞争时拒绝并提示
                cur = db.execute(
                    "UPDATE ops_feedback SET status = ?, version = version + 1, assignee_id = ?, "
                    "handling_note = ?, compensation_tx_id = ?, updated_at = ?, "
                    "handled_at = CASE WHEN ? IN ('resolved','rejected') THEN ? ELSE handled_at END "
                    "WHERE feedback_id = ? AND version = ?",
                    (target_status, actor["account_id"], handling_note, compensation_tx_id,
                     now, target_status, now, feedback_id, body.version),
                )
                if getattr(cur, "rowcount", 1) != 1:
                    return JSONResponse(
                        {"detail": "反馈已被他人处理，请刷新后重试", "code": "feedback_version_conflict"},
                        status_code=409,
                    )
                rows = db.query(
                    f"SELECT {_FEEDBACK_COLUMNS} FROM ops_feedback WHERE feedback_id = ? LIMIT 1",
                    (feedback_id,),
                )
                updated = _feedback_dict(rows[0])
                response = {"detail": "反馈已处理", "feedback": updated,
                            "compensation": compensation, "allowed_transitions": list(
                                STATUS_TRANSITIONS.get(updated["status"], ())
                            )}
                _idem_put(db, idem, "feedback_patch", feedback_id, response)
                _audit(
                    db, request, account_id=actor["account_id"], account_name=actor["username"],
                    action="ops.feedback.update", target_type="ops_feedback", target_id=feedback_id,
                    before={"status": current["status"], "version": current["version"]},
                    after={"status": updated["status"], "version": updated["version"],
                           "compensation_tx_id": updated["compensation_tx_id"]},
                    reason=reason,
                )
                return JSONResponse(response)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    return router
