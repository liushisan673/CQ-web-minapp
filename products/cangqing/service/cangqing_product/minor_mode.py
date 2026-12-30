"""W5/B6 收尾 · 未成年人模式配置结构与版本化占位（migration 081）。

P-01 未确认前：
- 仅提供可配置结构（``minor_mode_policy`` / ``minor_mode_policy_version``）与未开通态；
- 不硬编码任何受限功能模块/内容范围/使用时长/充值付费限制规则；
- 不提供绕过限制能力，不发布生效版本；
- 配置/发布写操作仍走运营会话 + 权限码 + 原因 + 一次性 reauth + 幂等 + 审计，
  但在 ``p01_confirmed=False`` 时明确拒绝（409 ``minor_mode_rules_pending``）并说明待 P-01。

待 P-01 确认后：规则经运营端配置、版本化发布（差异摘要+原因+二次确认+reauth+幂等+审计），
账号级未成年模式状态在 Web 与小程序两端一致执行，运营端不得绕过；Web 无切换入口。
"""

from __future__ import annotations

import json
from typing import Any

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
)
from cangqing_product.ops_center import _consume_reauth, _decode_reason, _reauth_required

POLICY_ID = "default"
P01_NOTICE = "P-01 未成年人模式细则待确认，当前仅提供可配置结构与未开通态，不硬编码规则、不绕过限制"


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


def _safe_json(raw: Any) -> dict[str, Any]:
    try:
        parsed = json.loads(str(raw or "{}"))
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _policy_dict(db: Any) -> dict[str, Any]:
    rows = db.query(
        "SELECT policy_id, status, rules_json, change_summary, version, p01_confirmed, "
        "created_by, updated_by, created_at, updated_at FROM minor_mode_policy WHERE policy_id = ? LIMIT 1",
        (POLICY_ID,),
    )
    if not rows:
        return {"policy_id": POLICY_ID, "status": "draft", "rules": {}, "change_summary": "",
                "version": 0, "p01_confirmed": False, "available": False, "notice": P01_NOTICE}
    r = rows[0]
    confirmed = bool(int(r[5] or 0))
    return {
        "policy_id": str(r[0]), "status": str(r[1]),
        "rules": _safe_json(r[2]), "change_summary": str(r[3] or ""),
        "version": int(r[4] or 0), "p01_confirmed": confirmed,
        "created_by": str(r[6] or ""), "updated_by": str(r[7] or ""),
        "created_at": str(r[8] or ""), "updated_at": str(r[9] or ""),
        "available": confirmed,
        "notice": "" if confirmed else P01_NOTICE,
        "configurable_fields": ["restricted_modules", "content_scope", "usage_limit", "payment_limit"],
    }


def create_minor_mode_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/ops/minor-mode/policy")
    async def minor_mode_policy(request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                _ctx, error = _guard(db, request, ("ops.minor_mode.read", "ops.minor_mode.manage"))
                if error is not None:
                    return error
                return JSONResponse(_policy_dict(db))
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/ops/minor-mode/versions")
    async def minor_mode_versions(request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                _ctx, error = _guard(db, request, ("ops.minor_mode.read", "ops.minor_mode.manage"))
                if error is not None:
                    return error
                rows = db.query(
                    "SELECT version_id, version, rules_json, change_summary, published_by, published_at "
                    "FROM minor_mode_policy_version WHERE policy_id = ? ORDER BY version DESC LIMIT 100",
                    (POLICY_ID,),
                )
                items = [{
                    "version_id": str(r[0]), "version": int(r[1] or 0),
                    "rules": _safe_json(r[2]), "change_summary": str(r[3] or ""),
                    "published_by": str(r[4] or ""), "published_at": str(r[5] or ""),
                } for r in rows]
                return JSONResponse({"empty": not items, "items": items, "notice": P01_NOTICE})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.patch("/api/ops/minor-mode/policy")
    async def minor_mode_patch(request: Request) -> JSONResponse:
        """P-01 未确认前拒绝任何规则配置写入；确认后按开通流程实现。"""
        try:
            with _ops_db() as db:
                context, error = _guard(db, request, ("ops.minor_mode.manage",))
                if error is not None:
                    return error
                assert context is not None
                actor = context["account"]
                reason = _decode_reason(request)
                if not reason:
                    return JSONResponse({"detail": "写操作需提供 X-Ops-Reason 原因"}, status_code=400)
                if not _consume_reauth(db, request, actor["account_id"]):
                    return _reauth_required()
                policy = _policy_dict(db)
                if not policy["p01_confirmed"]:
                    _audit(
                        db, request, account_id=actor["account_id"], account_name=actor["username"],
                        action="ops.minor_mode.pending", target_type="minor_mode_policy",
                        target_id=POLICY_ID, reason=reason, result="rejected",
                        error_summary="P-01 未确认，拒绝配置写入",
                    )
                    return JSONResponse(
                        {"detail": P01_NOTICE, "code": "minor_mode_rules_pending", "policy": policy},
                        status_code=409,
                    )
                return JSONResponse(
                    {"detail": "P-01 已确认，配置能力待实现", "code": "minor_mode_config_not_implemented"},
                    status_code=501,
                )
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/ops/minor-mode/publish")
    async def minor_mode_publish(request: Request) -> JSONResponse:
        """P-01 未确认前拒绝发布，不生成生效版本、不绕过限制。"""
        try:
            with _ops_db() as db:
                context, error = _guard(db, request, ("ops.minor_mode.manage",))
                if error is not None:
                    return error
                assert context is not None
                actor = context["account"]
                reason = _decode_reason(request)
                if not reason:
                    return JSONResponse({"detail": "写操作需提供 X-Ops-Reason 原因"}, status_code=400)
                if not _consume_reauth(db, request, actor["account_id"]):
                    return _reauth_required()
                policy = _policy_dict(db)
                if not policy["p01_confirmed"]:
                    _audit(
                        db, request, account_id=actor["account_id"], account_name=actor["username"],
                        action="ops.minor_mode.publish_pending", target_type="minor_mode_policy",
                        target_id=POLICY_ID, reason=reason, result="rejected",
                        error_summary="P-01 未确认，拒绝发布",
                    )
                    return JSONResponse(
                        {"detail": P01_NOTICE, "code": "minor_mode_rules_pending", "policy": policy},
                        status_code=409,
                    )
                return JSONResponse(
                    {"detail": "P-01 已确认，发布能力待实现", "code": "minor_mode_publish_not_implemented"},
                    status_code=501,
                )
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    return router
