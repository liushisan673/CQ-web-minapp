"""W6 运营写操作公共辅助（权限 + 原因 + 必要时 reauth + 幂等 + 审计）。

供平台 MCP / 微信渠道 / 文件管理等新模块复用，保持与既有 O2/O4/O5
写保护语义一致（不复用即重复实现，无副作用）。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from cangqing_product.ops import _audit
from cangqing_product.ops_center import (
    _consume_reauth,
    _decode_reason,
    _guard as _ops_guard,
    _reauth_required,
)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def json_load(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError):
        return default


def json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def guard(
    db: Any, request: Request, permission: str | tuple[str, ...],
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    perms = (permission,) if isinstance(permission, str) else tuple(permission)
    context, _granted, error = _ops_guard(db, request, perms)
    return context, error


def write_guard(
    db: Any,
    request: Request,
    permission: str | tuple[str, ...],
    *,
    reauth: bool = False,
    require_reason: bool = True,
    require_idem: bool = True,
) -> tuple[dict[str, Any] | None, str, JSONResponse | None]:
    context, error = guard(db, request, permission)
    if error is not None:
        return None, "", error
    assert context is not None
    reason = _decode_reason(request)
    if require_reason and not reason:
        return None, "", JSONResponse(
            {"detail": "写操作需填写操作原因（X-Ops-Reason）", "code": "reason_required"},
            status_code=400,
        )
    if require_idem and not idem_key(request):
        return None, reason, JSONResponse(
            {"detail": "写操作需提供 Idempotency-Key", "code": "idempotency_key_required"},
            status_code=400,
        )
    if reauth and not _consume_reauth(db, request, context["account"]["account_id"]):
        return None, reason, _reauth_required()
    return context, reason, None


def idem_key(request: Request) -> str:
    return str(request.headers.get("idempotency-key", "") or "").strip()[:128]


def idem_get(db: Any, key: str, action: str, target_id: str) -> dict[str, Any] | None:
    if not key:
        return None
    rows = db.query(
        "SELECT response_json FROM ops_action_idempotency WHERE idem_key = ? AND action = ? AND target_id = ?",
        (key, action, target_id),
    )
    if not rows:
        return None
    return json_load(rows[0][0], None)


def idem_put(db: Any, key: str, action: str, target_id: str, response: dict[str, Any]) -> None:
    if not key:
        return
    db.execute(
        "INSERT INTO ops_action_idempotency (idem_key, action, target_id, response_json, created_at) "
        "VALUES (?,?,?,?,?) ON CONFLICT (idem_key) DO NOTHING",
        (key, action, target_id, json_dump(response), now_iso()),
    )


def audit(
    db: Any,
    request: Request,
    context: dict[str, Any],
    *,
    action: str,
    target_type: str,
    target_id: str,
    reason: str = "",
    before: Any = None,
    after: Any = None,
    result: str = "success",
    error_summary: str = "",
) -> None:
    account = context["account"]
    _audit(
        db,
        request,
        account_id=account["account_id"],
        account_name=account["username"],
        action=action,
        target_type=target_type,
        target_id=target_id,
        before=before,
        after=after,
        reason=reason,
        result=result,
        error_summary=error_summary,
    )


def error_response(detail: str, *, code: str = "", status_code: int = 400) -> JSONResponse:
    payload: dict[str, Any] = {"detail": detail}
    if code:
        payload["code"] = code
    return JSONResponse(payload, status_code=status_code)


async def read_json(request: Request) -> dict[str, Any]:
    try:
        raw = await request.json()
        return raw if isinstance(raw, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def new_id() -> str:
    return uuid.uuid4().hex
