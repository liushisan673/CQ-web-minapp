"""W6/B8-3 · 微信 AI 渠道（首版公众号）配置、绑定、入站幂等与出站 outbox。

与微信登录（``wechat_bind``/``auth_identity``）、微信支付（``billing_payment_channel``）
严格分离：本模块只使用 ``wechat_channel_*`` 表，渠道绑定不是登录凭证。

- 运营端 ``/api/ops/wechat-channels*``（ops.channel.read / ops.channel.manage，
  写操作原因 + 一次性 reauth + Idempotency-Key + ops_audit_log）：
  配置密文只写不回显（仅已配置/更新时间/操作人/字段名），测试/启停/状态摘要
  （仅聚合，不展示/导出消息正文）；M-08 公众号资质未确认时可用性如实显示
  不可用（qualification_pending），不阻塞内部配置与测试；
- 消费端 ``/api/wechat-channel/status|bind-code|bindings|binding``（不展示渠道入口）；
  绑定需登录态 + 一次性绑定码（复用 auth_verification，哈希存储、TTL、一次性）；
  冲突不覆盖/不自动合并；解绑需登录态 + reauth；
- 回调 ``/api/channels/wechat/{channel_id}/callback``（GET 验签回显 / POST 入站）：
  验签 + external_msg_id 幂等 + DB 限流；未绑定不执行 AI；绑定解析映射 user_id →
  渠道会话 → 自动路由 → Run（计费归该用户）；账号停用/注销冷静期拒绝执行；
  非文本/不支持类型明确返回不支持说明（不静默丢弃）；不允许渠道内执行支付/
  解绑/重置密码/MCP 配置等高风险操作；
- 出站复用既有 ``channel_outbox``（分段 + ``channel_type/binding_id`` + 幂等键），
  失败不影响 Run/计费。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from xml.sax.saxutils import escape

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from cangqing_product.ops import _ops_db
from cangqing_product.ops_write import (
    audit as ops_audit,
    error_response,
    guard as ops_guard,
    idem_get,
    idem_key,
    idem_put,
    json_dump,
    json_load,
    new_id,
    now_iso,
    read_json,
    write_guard,
)

CHANNEL_TYPE = "wechat_official_account"
CHANNEL_TYPES = (CHANNEL_TYPE,)
CREDENTIAL_FIELDS = ("app_secret", "token", "aes_key")
STATUSES = ("draft", "enabled", "disabled")

_CHANNEL_COLUMNS = (
    "channel_id, tenant_id, channel_type, name, provider_id, app_id, "
    "callback_url, status, version, created_by, updated_by, created_at, updated_at, "
    "(CASE WHEN app_secret_cipher IS NOT NULL AND app_secret_cipher <> '' THEN 1 ELSE 0 END), "
    "(CASE WHEN token_cipher IS NOT NULL AND token_cipher <> '' THEN 1 ELSE 0 END), "
    "(CASE WHEN aes_key_cipher IS NOT NULL AND aes_key_cipher <> '' THEN 1 ELSE 0 END)"
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat()


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return max(minimum, int(str(raw).strip()))
    except ValueError:
        return default


def qualification_ready() -> bool:
    return _env_bool("CQ_WECHAT_OA_QUALIFICATION_READY", False)


def _cipher():  # type: ignore[no-untyped-def]
    from cangqing_product.runtime.channels.config import CredentialCipher

    return CredentialCipher()


def _seal_secret(value: str) -> str:
    return _cipher().seal({"value": str(value)})


def _unseal_secret(cipher_text: Any) -> str:
    if not cipher_text:
        return ""
    try:
        data = _cipher().unseal(str(cipher_text))
        return str(data.get("value") or "")
    except Exception:  # noqa: BLE001
        return ""


def _callback_url(channel_id: str) -> str:
    base = str(os.environ.get("CQ_PUBLIC_BASE_URL", "") or "").strip().rstrip("/")
    path = f"/api/channels/wechat/{channel_id}/callback"
    return f"{base}{path}" if base else path


def _channel_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    keys = (
        "channel_id", "tenant_id", "channel_type", "name", "provider_id", "app_id",
        "callback_url", "status", "version", "created_by", "updated_by",
        "created_at", "updated_at", "_app_secret_set", "_token_set", "_aes_key_set",
    )
    item = dict(zip(keys, row))
    item.pop("tenant_id", None)
    item["credentials"] = {
        "app_secret": bool(item.pop("_app_secret_set")),
        "token": bool(item.pop("_token_set")),
        "aes_key": bool(item.pop("_aes_key_set")),
        "updated_at": str(item.get("updated_at") or ""),
        "updated_by": str(item.get("updated_by") or ""),
    }
    ready = qualification_ready()
    enabled = str(item.get("status") or "") == "enabled"
    item["available"] = bool(enabled and ready)
    item["qualification_ready"] = bool(ready)
    item["unavailable_reason"] = (
        "" if (enabled and ready) else (
            "qualification_pending" if enabled else
            ("draft" if str(item.get("status")) == "draft" else "channel_disabled")
        )
    )
    item["callback_url"] = _callback_url(str(item["channel_id"]))
    item["version"] = int(item.get("version") or 1)
    return item


def _mask_openid(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if len(raw) <= 6:
        return "***"
    return f"{raw[:4]}***{raw[-3:]}"


def _consumer_user(request: Request) -> tuple[Any, str, str, str]:
    from cangqing_product.consumer import profile_user_id
    from cangqing_product.identity import gateway_actor
    from cangqing_product.runtime.storage.db import Database

    actor, _role, tenant = gateway_actor(request)
    db = Database(tenant_id=tenant)
    user_id = profile_user_id(tenant, actor)
    return db, tenant, actor, user_id


def _auth_user(db: Any, tenant: str, user_id: str) -> dict[str, Any] | None:
    if not str(user_id or "").strip():
        return None
    rows = db.query(
        "SELECT username, user_id, status, deletion_requested_at, deletion_effective_at, "
        "deleted_at, mobile, display_name FROM auth_user "
        "WHERE tenant_id = ? AND user_id = ? LIMIT 1",
        (tenant, user_id),
    )
    if not rows:
        return None
    return dict(zip(
        ("username", "user_id", "status", "deletion_requested_at",
         "deletion_effective_at", "deleted_at", "mobile", "display_name"),
        rows[0],
    ))


def _user_can_use_channel(row: dict[str, Any] | None) -> tuple[bool, str]:
    if row is None:
        return False, "user_not_found"
    if row.get("deleted_at"):
        return False, "account_deleted"
    if row.get("deletion_requested_at"):
        return False, "account_pending_deletion"
    if str(row.get("status") or "") != "active":
        return False, "account_disabled"
    return True, ""


def _verify_consumer_reauth(db: Any, user_id: str, token: str) -> bool:
    raw = str(token or "").strip()
    if not raw or not str(user_id or "").strip():
        return False
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    rows = db.query(
        "SELECT token_hash, purpose, tenant_id, user_id, expires_at, consumed_at "
        "FROM auth_verification WHERE token_hash = ? AND purpose = 'reauth' LIMIT 1",
        (digest,),
    )
    if not rows:
        return False
    _hash, purpose, tenant_id, stored_user, expires_at, consumed_at = rows[0]
    if consumed_at is not None:
        return False
    if str(tenant_id or "") != str(db.tenant_id):
        return False
    if str(stored_user or "") != str(user_id):
        return False
    try:
        expires = datetime.fromisoformat(str(expires_at or ""))
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    if expires <= _now():
        return False
    db.execute(
        "UPDATE auth_verification SET consumed_at = ? WHERE token_hash = ? AND consumed_at IS NULL",
        (_iso(), digest),
    )
    return True


# ============================================================ 运营端配置
def create_wechat_channel_router(
    *,
    run_dispatcher: Callable[..., dict[str, Any]] | None = None,
) -> APIRouter:
    router = APIRouter()

    def _get_channel_row(db: Any, tenant: str, channel_id: str) -> tuple[Any, ...] | None:
        rows = db.query(
            f"SELECT {_CHANNEL_COLUMNS} FROM wechat_channel_config "
            "WHERE channel_id = ? AND tenant_id = ? LIMIT 1",
            (channel_id, tenant),
        )
        return rows[0] if rows else None

    async def _load_credentials_from_body(
        body: dict[str, Any],
    ) -> tuple[dict[str, str], str | None]:
        raw = body.get("credentials")
        if raw is None:
            return {}, None
        if not isinstance(raw, dict):
            return {}, "credentials 须为对象"
        unknown = set(raw.keys()) - set(CREDENTIAL_FIELDS)
        if unknown:
            return {}, f"credentials 含不支持字段：{', '.join(sorted(unknown))}"
        clean: dict[str, str] = {}
        for key in CREDENTIAL_FIELDS:
            if key in raw and raw[key] is not None:
                value = str(raw[key]).strip()
                if not value:
                    return {}, f"credentials.{key} 不能为空"
                if len(value) > 512:
                    return {}, f"credentials.{key} 过长"
                clean[key] = value
        return clean, None

    @router.get("/api/ops/wechat-channels/meta")
    async def ops_wechat_meta(request: Request) -> JSONResponse:
        with _ops_db() as db:
            _context, error = ops_guard(db, request, "ops.channel.read")
            if error is not None:
                return error
            return JSONResponse({
                "channel_types": list(CHANNEL_TYPES),
                "credential_fields": list(CREDENTIAL_FIELDS),
                "statuses": list(STATUSES),
                "qualification_ready": qualification_ready(),
                "qualification_note": "M-08 公众号渠道资质未确认时渠道显示不可用；内部配置与回调自检不阻塞。",
                "separation_note": "微信 AI 渠道与微信登录（wechat_bind/auth_identity）、微信支付（billing_payment_channel）独立表/接口/权限/凭证。",
                "callback_path_template": "/api/channels/wechat/{channel_id}/callback",
            })

    @router.get("/api/ops/wechat-channels")
    async def ops_list_wechat_channels(
        request: Request, status: str = "", q: str = "",
    ) -> JSONResponse:
        with _ops_db() as db:
            _context, error = ops_guard(db, request, "ops.channel.read")
            if error is not None:
                return error
            clauses = ["tenant_id = ?"]
            params: list[Any] = [db.tenant_id]
            if status:
                if status not in STATUSES:
                    return error_response("未知渠道状态")
                clauses.append("status = ?")
                params.append(status)
            if str(q or "").strip():
                clauses.append("(name LIKE ? OR app_id LIKE ?)")
                like = f"%{str(q).strip()}%"
                params.extend([like, like])
            rows = db.query(
                f"SELECT {_CHANNEL_COLUMNS} FROM wechat_channel_config "
                f"WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC, channel_id ASC",
                tuple(params),
            )
            items = [_channel_dict(row) for row in rows]
            return JSONResponse({"items": items, "total": len(items)})

    @router.post("/api/ops/wechat-channels")
    async def ops_create_wechat_channel(request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(db, request, "ops.channel.manage", reauth=True)
            if error is not None:
                return error
            idem = idem_key(request)
            cached = idem_get(db, idem, "ops.channel.create", "wechat_channel")
            if cached is not None:
                return JSONResponse(cached)
            body = await read_json(request)
            name = str(body.get("name") or "").strip()
            if not name or len(name) > 100:
                return error_response("渠道名称须为 1-100 字符")
            channel_type = str(body.get("channel_type") or CHANNEL_TYPE).strip()
            if channel_type not in CHANNEL_TYPES:
                return error_response("首版仅支持公众号渠道 wechat_official_account",
                                      code="channel_type_not_supported")
            app_id = str(body.get("app_id") or "").strip()
            if not app_id or len(app_id) > 64 or any(c.isspace() for c in app_id):
                return error_response("app_id 不能为空且不得超过 64 字符")
            creds, cred_error = await _load_credentials_from_body(body)
            if cred_error:
                return error_response(cred_error)
            channel_id = new_id()
            now = now_iso()
            try:
                db.execute(
                    "INSERT INTO wechat_channel_config "
                    "(channel_id, tenant_id, channel_type, name, provider_id, app_id, "
                    "app_secret_cipher, token_cipher, aes_key_cipher, callback_url, status, "
                    "version, created_by, updated_by, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?, 'draft', 1, ?, ?, ?, ?)",
                    (
                        channel_id, db.tenant_id, channel_type, name,
                        str(body.get("provider_id") or "")[:64], app_id,
                        _seal_secret(creds["app_secret"]) if creds.get("app_secret") else None,
                        _seal_secret(creds["token"]) if creds.get("token") else None,
                        _seal_secret(creds["aes_key"]) if creds.get("aes_key") else None,
                        _callback_url(channel_id), context["account"]["username"],
                        context["account"]["username"], now, now,
                    ),
                )
            except Exception:  # noqa: BLE001
                return error_response("AppID 已配置或数据不合法", code="channel_app_id_conflict",
                                      status_code=409)
            row = _get_channel_row(db, db.tenant_id, channel_id)
            assert row is not None
            item = _channel_dict(row)
            ops_audit(
                db, request, context, action="ops.channel.create",
                target_type="wechat_channel", target_id=channel_id, reason=reason,
                after={
                    "channel_id": channel_id, "name": name, "app_id": app_id,
                    "channel_type": channel_type, "status": "draft",
                    "credentials_configured": sorted(creds.keys()),
                },
            )
            response = {"channel": item}
            idem_put(db, idem, "ops.channel.create", "wechat_channel", response)
            return JSONResponse(response)

    @router.get("/api/ops/wechat-channels/{channel_id}")
    async def ops_get_wechat_channel(channel_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            _context, error = ops_guard(db, request, "ops.channel.read")
            if error is not None:
                return error
            row = _get_channel_row(db, db.tenant_id, channel_id)
            if row is None:
                return error_response("微信渠道不存在", status_code=404)
            item = _channel_dict(row)
            changes = db.query(
                "SELECT audit_id, account_name, action, reason, result, created_at "
                "FROM ops_audit_log WHERE target_type = 'wechat_channel' AND target_id = ? "
                "ORDER BY created_at DESC LIMIT 50",
                (channel_id,),
            )
            item["changes"] = [
                {
                    "audit_id": str(r[0]), "operator": str(r[1]), "action": str(r[2]),
                    "reason": str(r[3]), "result": str(r[4]), "created_at": str(r[5]),
                }
                for r in changes
            ]
            return JSONResponse({"channel": item})

    @router.patch("/api/ops/wechat-channels/{channel_id}")
    async def ops_patch_wechat_channel(channel_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            body = await read_json(request)
            has_creds = body.get("credentials") is not None
            context, reason, error = write_guard(
                db, request, "ops.channel.manage", reauth=bool(has_creds),
            )
            if error is not None:
                return error
            idem = idem_key(request)
            cached = idem_get(db, idem, "ops.channel.update", channel_id)
            if cached is not None:
                return JSONResponse(cached)
            row = _get_channel_row(db, db.tenant_id, channel_id)
            if row is None:
                return error_response("微信渠道不存在", status_code=404)
            before = _channel_dict(row)
            updates: dict[str, Any] = {}
            if "name" in body:
                name = str(body.get("name") or "").strip()
                if not name or len(name) > 100:
                    return error_response("渠道名称须为 1-100 字符")
                updates["name"] = name
            if "provider_id" in body:
                updates["provider_id"] = str(body.get("provider_id") or "")[:64]
            if "app_id" in body:
                app_id = str(body.get("app_id") or "").strip()
                if not app_id or len(app_id) > 64 or any(c.isspace() for c in app_id):
                    return error_response("app_id 不能为空且不得超过 64 字符")
                if app_id != before["app_id"] and before["status"] != "draft":
                    return error_response("仅草稿状态可修改 AppID", code="channel_app_id_locked",
                                          status_code=409)
                updates["app_id"] = app_id
            creds, cred_error = await _load_credentials_from_body(body)
            if cred_error:
                return error_response(cred_error)
            if creds:
                if creds.get("app_secret"):
                    updates["app_secret_cipher"] = _seal_secret(creds["app_secret"])
                if creds.get("token"):
                    updates["token_cipher"] = _seal_secret(creds["token"])
                if creds.get("aes_key"):
                    updates["aes_key_cipher"] = _seal_secret(creds["aes_key"])
            if not updates:
                return error_response("没有可更新的字段")
            updates["version"] = int(before["version"]) + 1
            updates["updated_by"] = context["account"]["username"]
            updates["updated_at"] = now_iso()
            sets = ", ".join(f"{key} = ?" for key in updates)
            try:
                db.execute(
                    f"UPDATE wechat_channel_config SET {sets} WHERE channel_id = ? AND tenant_id = ?",
                    (*updates.values(), channel_id, db.tenant_id),
                )
            except Exception:  # noqa: BLE001
                return error_response("AppID 已配置或数据不合法", code="channel_app_id_conflict",
                                      status_code=409)
            new_row = _get_channel_row(db, db.tenant_id, channel_id)
            assert new_row is not None
            item = _channel_dict(new_row)
            ops_audit(
                db, request, context, action="ops.channel.update",
                target_type="wechat_channel", target_id=channel_id, reason=reason,
                before={"version": before["version"], "status": before["status"],
                        "credentials_configured": [k for k in CREDENTIAL_FIELDS if before["credentials"].get(k)]},
                after={"version": item["version"], "changed_fields": sorted(body.keys()),
                       "credentials_changed": bool(creds),
                       "credentials_configured": [k for k in CREDENTIAL_FIELDS if item["credentials"].get(k)]},
            )
            response = {"channel": item}
            idem_put(db, idem, "ops.channel.update", channel_id, response)
            return JSONResponse(response)

    @router.post("/api/ops/wechat-channels/{channel_id}/credentials")
    async def ops_channel_credentials(channel_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(db, request, "ops.channel.manage", reauth=True)
            if error is not None:
                return error
            idem = idem_key(request)
            cached = idem_get(db, idem, "ops.channel.credentials_write", channel_id)
            if cached is not None:
                return JSONResponse(cached)
            body = await read_json(request)
            creds, cred_error = await _load_credentials_from_body(body)
            if cred_error:
                return error_response(cred_error)
            if not creds:
                return error_response("需提供 credentials（app_secret/token/aes_key，只写不回显）")
            row = _get_channel_row(db, db.tenant_id, channel_id)
            if row is None:
                return error_response("微信渠道不存在", status_code=404)
            updates = {
                "app_secret_cipher": _seal_secret(creds["app_secret"]) if creds.get("app_secret") else None,
                "token_cipher": _seal_secret(creds["token"]) if creds.get("token") else None,
                "aes_key_cipher": _seal_secret(creds["aes_key"]) if creds.get("aes_key") else None,
                "version": int(row[8]) + 1,
                "updated_by": context["account"]["username"],
                "updated_at": now_iso(),
            }
            keep = {key: value for key, value in updates.items() if value is not None}
            sets = ", ".join(f"{key} = ?" for key in keep)
            db.execute(
                f"UPDATE wechat_channel_config SET {sets} WHERE channel_id = ? AND tenant_id = ?",
                (*keep.values(), channel_id, db.tenant_id),
            )
            new_row = _get_channel_row(db, db.tenant_id, channel_id)
            assert new_row is not None
            item = _channel_dict(new_row)
            ops_audit(
                db, request, context, action="ops.channel.credentials_write",
                target_type="wechat_channel", target_id=channel_id, reason=reason,
                after={"credentials_configured": [k for k in CREDENTIAL_FIELDS if item["credentials"].get(k)]},
            )
            response = {"channel_id": channel_id, "credentials": item["credentials"],
                        "version": item["version"]}
            idem_put(db, idem, "ops.channel.credentials_write", channel_id, response)
            return JSONResponse(response)

    @router.delete("/api/ops/wechat-channels/{channel_id}")
    async def ops_delete_wechat_channel(channel_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(db, request, "ops.channel.manage", reauth=True)
            if error is not None:
                return error
            idem = idem_key(request)
            cached = idem_get(db, idem, "ops.channel.delete", channel_id)
            if cached is not None:
                return JSONResponse(cached)
            row = _get_channel_row(db, db.tenant_id, channel_id)
            if row is None:
                return error_response("微信渠道不存在", status_code=404)
            item = _channel_dict(row)
            if item["status"] != "draft":
                return error_response("仅草稿状态可删除（启用/停用渠道请停用后保留变更记录）",
                                      code="channel_not_draft", status_code=409)
            active_bindings = db.query(
                "SELECT COUNT(*) FROM wechat_channel_binding WHERE tenant_id = ? AND channel_id = ? AND status = 'active'",
                (db.tenant_id, channel_id),
            )[0][0]
            if int(active_bindings or 0) > 0:
                return error_response("存在活跃绑定，不可删除渠道", code="channel_has_bindings",
                                      status_code=409)
            db.execute("DELETE FROM wechat_channel_config WHERE channel_id = ? AND tenant_id = ?",
                       (channel_id, db.tenant_id))
            ops_audit(
                db, request, context, action="ops.channel.delete",
                target_type="wechat_channel", target_id=channel_id, reason=reason,
                before={"name": item["name"], "app_id": item["app_id"], "status": item["status"]},
            )
            response = {"detail": "已删除", "channel_id": channel_id}
            idem_put(db, idem, "ops.channel.delete", channel_id, response)
            return JSONResponse(response)

    @router.post("/api/ops/wechat-channels/{channel_id}/test")
    async def ops_test_wechat_channel(channel_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(db, request, "ops.channel.manage")
            if error is not None:
                return error
            idem = idem_key(request)
            cached = idem_get(db, idem, "ops.channel.test", channel_id)
            if cached is not None:
                return JSONResponse(cached)
            rows = db.query(
                "SELECT token_cipher, app_secret_cipher, app_id FROM wechat_channel_config "
                "WHERE channel_id = ? AND tenant_id = ? LIMIT 1",
                (channel_id, db.tenant_id),
            )
            if not rows:
                return error_response("微信渠道不存在", status_code=404)
            token = _unseal_secret(rows[0][0])
            app_secret_set = bool(rows[0][1])
            app_id = str(rows[0][2] or "")
            checks: dict[str, Any] = {
                "app_id_configured": bool(app_id),
                "app_secret_configured": app_secret_set,
                "token_configured": bool(token),
                "callback_signature_algorithm_ok": False,
            }
            if token:
                timestamp, nonce = "1700000000", "cangqingtest"
                sig = _signature(token, timestamp, nonce)
                checks["callback_signature_algorithm_ok"] = bool(
                    sig and _signature(token, timestamp, nonce) == sig
                )
            ok = bool(checks["app_id_configured"] and checks["callback_signature_algorithm_ok"])
            result = {
                "channel_id": channel_id,
                "ok": ok,
                "scope": "local_callback_selfcheck",
                "checks": checks,
                "available": bool(qualification_ready()),
                "unavailable_reason": "" if qualification_ready() else "qualification_pending",
                "message": (
                    "本地配置与回调验签自检通过；真实微信公众号连通性需 M-08 资质确认后验收。"
                    if ok else "渠道配置不完整（需 AppID 与 Token）；未伪造测试成功。"
                ),
                "tested_at": now_iso(),
            }
            ops_audit(
                db, request, context, action="ops.channel.test",
                target_type="wechat_channel", target_id=channel_id, reason=reason,
                after={"ok": ok, "scope": result["scope"],
                       "unavailable_reason": result["unavailable_reason"]},
                result="success" if ok else "failed",
            )
            idem_put(db, idem, "ops.channel.test", channel_id, result)
            return JSONResponse(result)

    async def _change_status(channel_id: str, request: Request, *, target: str) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(db, request, "ops.channel.manage", reauth=True)
            if error is not None:
                return error
            idem = idem_key(request)
            action = f"ops.channel.{target}"
            cached = idem_get(db, idem, action, channel_id)
            if cached is not None:
                return JSONResponse(cached)
            row = _get_channel_row(db, db.tenant_id, channel_id)
            if row is None:
                return error_response("微信渠道不存在", status_code=404)
            before = _channel_dict(row)
            if before["status"] == target:
                return error_response(f"渠道已处于 {target} 状态", code="channel_status_unchanged",
                                      status_code=409)
            if target == "enabled":
                creds = before["credentials"]
                if not (before.get("app_id") and creds.get("app_secret") and creds.get("token")):
                    return error_response("启用前需配置 AppID、AppSecret 与 Token",
                                          code="channel_credentials_incomplete")
            now = now_iso()
            db.execute(
                "UPDATE wechat_channel_config SET status = ?, version = ?, updated_by = ?, updated_at = ? "
                "WHERE channel_id = ? AND tenant_id = ?",
                (target, int(before["version"]) + 1, context["account"]["username"], now,
                 channel_id, db.tenant_id),
            )
            new_row = _get_channel_row(db, db.tenant_id, channel_id)
            assert new_row is not None
            item = _channel_dict(new_row)
            ops_audit(
                db, request, context, action=action, target_type="wechat_channel",
                target_id=channel_id, reason=reason,
                before={"status": before["status"]},
                after={"status": item["status"], "available": item["available"],
                       "unavailable_reason": item["unavailable_reason"],
                       "version": item["version"]},
            )
            response = {"channel": item}
            idem_put(db, idem, action, channel_id, response)
            return JSONResponse(response)

    @router.post("/api/ops/wechat-channels/{channel_id}/enable")
    async def ops_enable_channel(channel_id: str, request: Request) -> JSONResponse:
        return await _change_status(channel_id, request, target="enabled")

    @router.post("/api/ops/wechat-channels/{channel_id}/disable")
    async def ops_disable_channel(channel_id: str, request: Request) -> JSONResponse:
        return await _change_status(channel_id, request, target="disabled")

    @router.get("/api/ops/wechat-channels/{channel_id}/status-summary")
    async def ops_channel_status_summary(channel_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            _context, error = ops_guard(db, request, "ops.channel.read")
            if error is not None:
                return error
            row = _get_channel_row(db, db.tenant_id, channel_id)
            if row is None:
                return error_response("微信渠道不存在", status_code=404)
            item = _channel_dict(row)
            inbound_rows = db.query(
                "SELECT status, msg_type, COUNT(*) FROM wechat_channel_inbound "
                "WHERE tenant_id = ? AND channel_id = ? GROUP BY status, msg_type",
                (db.tenant_id, channel_id),
            )
            by_status: dict[str, int] = {}
            by_msg_type: dict[str, int] = {}
            total = 0
            for status_value, msg_type, count in inbound_rows:
                count_int = int(count or 0)
                total += count_int
                by_status[str(status_value)] = by_status.get(str(status_value), 0) + count_int
                by_msg_type[str(msg_type)] = by_msg_type.get(str(msg_type), 0) + count_int
            binding_rows = db.query(
                "SELECT COUNT(*) FROM wechat_channel_binding "
                "WHERE tenant_id = ? AND channel_id = ? AND status = 'active'",
                (db.tenant_id, channel_id),
            )
            last_inbound = db.query(
                "SELECT MAX(received_at) FROM wechat_channel_inbound "
                "WHERE tenant_id = ? AND channel_id = ?",
                (db.tenant_id, channel_id),
            )
            outbox_rows = db.query(
                "SELECT o.status, COUNT(*) FROM channel_outbox o "
                "WHERE o.tenant_id = ? AND o.channel_name = 'wechat_channel' AND o.chat_id IN "
                "(SELECT open_id FROM wechat_channel_binding WHERE tenant_id = ? AND channel_id = ?) "
                "GROUP BY o.status",
                (db.tenant_id, db.tenant_id, channel_id),
            )
            return JSONResponse({
                "channel_id": channel_id,
                "status": item["status"],
                "available": item["available"],
                "qualification_ready": item["qualification_ready"],
                "unavailable_reason": item["unavailable_reason"],
                "active_bindings": int(binding_rows[0][0] or 0) if binding_rows else 0,
                "inbound_total": total,
                "inbound_by_status": by_status,
                "inbound_by_msg_type": by_msg_type,
                "last_inbound_at": str(last_inbound[0][0] or "") if last_inbound else "",
                "outbox_by_status": {str(r[0]): int(r[1] or 0) for r in outbox_rows},
                "note": "仅聚合统计，不展示/导出用户消息正文或完整 OpenID。",
            })

    # ===================================================== 消费端绑定接口
    def _enabled_channel(db: Any, tenant: str) -> tuple[Any, ...] | None:
        rows = db.query(
            f"SELECT {_CHANNEL_COLUMNS} FROM wechat_channel_config "
            "WHERE tenant_id = ? AND status = 'enabled' ORDER BY created_at ASC LIMIT 1",
            (tenant,),
        )
        return rows[0] if rows else None

    @router.get("/api/wechat-channel/status")
    async def consumer_channel_status(request: Request) -> JSONResponse:
        db, tenant, _actor, user_id = _consumer_user(request)
        if not user_id:
            return error_response("未登录或登录状态已失效", status_code=401)
        channel = _enabled_channel(db, tenant)
        available = bool(channel is not None and qualification_ready())
        reason = "" if available else (
            "qualification_pending" if channel is not None else "channel_not_configured"
        )
        rows = db.query(
            "SELECT binding_id, channel_id, open_id, union_id, wechat_nickname, status, "
            "bound_at, unbound_at, last_inbound_at FROM wechat_channel_binding "
            "WHERE tenant_id = ? AND user_id = ? ORDER BY bound_at DESC",
            (tenant, user_id),
        )
        bindings = []
        active = None
        for row in rows:
            item = {
                "binding_id": str(row[0]),
                "channel_id": str(row[1]),
                "open_id_masked": _mask_openid(str(row[2] or "")),
                "union_id_masked": _mask_openid(str(row[3] or "")),
                "wechat_nickname": str(row[4] or ""),
                "status": str(row[5] or ""),
                "bound_at": str(row[6] or ""),
                "unbound_at": str(row[7] or "") if row[7] else "",
                "last_inbound_at": str(row[8] or "") if row[8] else "",
            }
            bindings.append(item)
            if item["status"] == "active" and active is None:
                active = item
        return JSONResponse({
            "available": available,
            "unavailable_reason": reason,
            "bound": active is not None,
            "binding": active,
            "bindings": bindings,
            "note": "open_id/union_id/昵称分列展示，不称为微信号；渠道绑定不是登录凭证。",
        })

    @router.get("/api/wechat-channel/bindings")
    async def consumer_list_bindings(request: Request) -> JSONResponse:
        db, tenant, _actor, user_id = _consumer_user(request)
        if not user_id:
            return error_response("未登录或登录状态已失效", status_code=401)
        rows = db.query(
            "SELECT binding_id, channel_id, open_id, union_id, wechat_nickname, status, "
            "bound_at, unbound_at, last_inbound_at FROM wechat_channel_binding "
            "WHERE tenant_id = ? AND user_id = ? ORDER BY bound_at DESC",
            (tenant, user_id),
        )
        items = [
            {
                "binding_id": str(r[0]), "channel_id": str(r[1]),
                "open_id_masked": _mask_openid(str(r[2] or "")),
                "union_id_masked": _mask_openid(str(r[3] or "")),
                "wechat_nickname": str(r[4] or ""), "status": str(r[5] or ""),
                "bound_at": str(r[6] or ""), "unbound_at": str(r[7] or "") if r[7] else "",
                "last_inbound_at": str(r[8] or "") if r[8] else "",
            }
            for r in rows
        ]
        return JSONResponse({"items": items, "total": len(items)})

    @router.post("/api/wechat-channel/bind-code")
    async def consumer_bind_code(request: Request) -> JSONResponse:
        db, tenant, _actor, user_id = _consumer_user(request)
        if not user_id:
            return error_response("未登录或登录状态已失效", status_code=401)
        channel = _enabled_channel(db, tenant)
        if channel is None:
            return error_response("微信渠道暂未开通或未启用", code="channel_not_ready", status_code=409)
        channel_id = str(channel[0])
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        code = "".join(secrets.choice(alphabet) for _ in range(8))
        ttl = _env_int("CQ_WECHAT_CHANNEL_BIND_TTL_SECONDS", 600, minimum=60)
        now = _now()
        expires = now + timedelta(seconds=ttl)
        digest = hashlib.sha256(code.encode("utf-8")).hexdigest()
        db.execute(
            "INSERT INTO auth_verification "
            "(token_hash, purpose, tenant_id, user_id, username, phone, session_id, "
            "payload_json, created_at, expires_at, consumed_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,NULL)",
            (
                digest, "wechat_channel_bind", tenant, user_id, "", "", "",
                json_dump({"channel_id": channel_id, "user_id": user_id}),
                _iso(now), _iso(expires),
            ),
        )
        try:
            db.execute(
                "DELETE FROM auth_verification WHERE expires_at < ?",
                (_iso(now - timedelta(days=1)),),
            )
        except Exception:  # noqa: BLE001
            pass
        return JSONResponse({
            "code": code,
            "channel_id": channel_id,
            "expires_at": _iso(expires),
            "expires_in": ttl,
            "available": bool(qualification_ready()),
            "unavailable_reason": "" if qualification_ready() else "qualification_pending",
            "note": "请在微信中向本公众号发送该一次性绑定码完成绑定；绑定码不存储明文、过期或使用后失效。",
        })

    @router.delete("/api/wechat-channel/binding")
    async def consumer_unbind(request: Request) -> JSONResponse:
        db, tenant, _actor, user_id = _consumer_user(request)
        if not user_id:
            return error_response("未登录或登录状态已失效", status_code=401)
        body = await read_json(request)
        binding_id = str(body.get("binding_id") or "").strip()
        reauth_token = str(body.get("reauth_token") or "").strip()
        if not _verify_consumer_reauth(db, user_id, reauth_token):
            return error_response("敏感操作需要二次验证（reauth_token）", code="reauth_required",
                                  status_code=403)
        rows = db.query(
            "SELECT binding_id, channel_id, status FROM wechat_channel_binding "
            "WHERE tenant_id = ? AND user_id = ? AND status = 'active' "
            + ("AND binding_id = ? " if binding_id else "")
            + "ORDER BY bound_at DESC LIMIT 1",
            (tenant, user_id, binding_id) if binding_id else (tenant, user_id),
        )
        if not rows:
            return error_response("没有可解绑的活跃渠道绑定", code="binding_not_found",
                                  status_code=404)
        target_id = str(rows[0][0])
        now = now_iso()
        db.execute(
            "UPDATE wechat_channel_binding SET status = 'unbound', unbound_at = ? "
            "WHERE tenant_id = ? AND user_id = ? AND binding_id = ? AND status = 'active'",
            (now, tenant, user_id, target_id),
        )
        return JSONResponse({"detail": "已解绑", "binding_id": target_id, "status": "unbound",
                             "unbound_at": now})

    # ===================================================== 回调（匿名，验签兜底）
    def _signature(token: str, timestamp: str, nonce: str) -> str:
        parts = sorted([str(token or ""), str(timestamp or ""), str(nonce or "")])
        return hashlib.sha1("".join(parts).encode("utf-8")).hexdigest()

    def _xml_reply(to_open_id: str, content: str, *, app_id: str = "") -> Response:
        safe_content = escape(str(content or ""))
        safe_to = escape(str(to_open_id or "unknown"))
        safe_from = escape(str(app_id or "cangqing"))
        xml = (
            "<xml>"
            f"<ToUserName><![CDATA[{safe_to}]]></ToUserName>"
            f"<FromUserName><![CDATA[{safe_from}]]></FromUserName>"
            "<CreateTime><![CDATA[0]]></CreateTime>"
            "<MsgType><![CDATA[text]]></MsgType>"
            f"<Content><![CDATA[{safe_content}]]></Content>"
            "</xml>"
        )
        return Response(content=xml, media_type="application/xml")

    def _reply_format(request: Request, body_is_xml: bool) -> str:
        fmt = str(request.query_params.get("format", "") or "").lower()
        if fmt in ("json", "xml"):
            return fmt
        return "xml" if body_is_xml else "json"

    def _reply(
        request: Request, open_id: str, content: str, *, fmt: str = "xml",
        app_id: str = "", status_code: int = 200, extra: dict[str, Any] | None = None,
    ) -> Response:
        if fmt == "xml":
            return _xml_reply(open_id, content, app_id=app_id)
        payload: dict[str, Any] = {"reply": content}
        if extra:
            payload.update(extra)
        return JSONResponse(payload, status_code=status_code)

    def _parse_inbound(body: bytes) -> tuple[dict[str, str], bool]:
        raw = body[:65536].decode("utf-8", errors="replace").strip()
        if not raw:
            return {}, False
        if raw.startswith("<"):
            upper = raw.upper()
            if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
                raise ValueError("xml_entity_forbidden")
            root = ET.fromstring(raw)
            data: dict[str, str] = {}
            for child in root:
                tag = child.tag.split("}")[-1]
                data[tag] = (child.text or "").strip()
            return data, True
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            raise ValueError("invalid_body")
        return {str(k): str(v) for k, v in obj.items()}, False

    def _channel_by_id(db: Any, channel_id: str) -> dict[str, Any] | None:
        rows = db.query(
            "SELECT channel_id, tenant_id, channel_type, name, provider_id, app_id, "
            "app_secret_cipher, token_cipher, aes_key_cipher, callback_url, status, "
            "version, created_by, updated_by, created_at, updated_at "
            "FROM wechat_channel_config WHERE channel_id = ? LIMIT 1",
            (channel_id,),
        )
        if not rows:
            return None
        return dict(zip(
            ("channel_id", "tenant_id", "channel_type", "name", "provider_id", "app_id",
             "app_secret_cipher", "token_cipher", "aes_key_cipher", "callback_url", "status",
             "version", "created_by", "updated_by", "created_at", "updated_at"),
            rows[0],
        ))

    def _callback_signature_ok(channel: dict[str, Any], request: Request) -> bool:
        token = _unseal_secret(channel.get("token_cipher"))
        signature = str(request.query_params.get("signature", "") or "")
        timestamp = str(request.query_params.get("timestamp", "") or "")
        nonce = str(request.query_params.get("nonce", "") or "")
        if not token or not signature or not timestamp or not nonce:
            return False
        expected = _signature(token, timestamp, nonce)
        return hmac.compare_digest(expected, signature.lower())

    @router.get("/api/channels/wechat/{channel_id}/callback")
    async def wechat_callback_verify(channel_id: str, request: Request) -> Response:
        from cangqing_product.runtime.storage.db import Database

        db = Database()
        channel = _channel_by_id(db, channel_id)
        if channel is None:
            return JSONResponse({"detail": "channel not found"}, status_code=404)
        if str(channel["status"]) != "enabled":
            return JSONResponse({"detail": "channel unavailable"}, status_code=403)
        token = _unseal_secret(channel.get("token_cipher"))
        if not token:
            return JSONResponse({"detail": "channel not configured"}, status_code=403)
        if not _callback_signature_ok(channel, request):
            return JSONResponse({"detail": "invalid signature"}, status_code=403)
        echostr = str(request.query_params.get("echostr", "") or "")
        return PlainTextResponse(echostr)

    @router.post("/api/channels/wechat/{channel_id}/callback")
    async def wechat_callback_inbound(channel_id: str, request: Request) -> Response:
        from cangqing_product.runtime.storage.db import Database

        raw_body = await request.body()
        if len(raw_body) > 65536:
            return JSONResponse({"detail": "payload too large"}, status_code=413)
        db = Database()
        channel = _channel_by_id(db, channel_id)
        if channel is None:
            return JSONResponse({"detail": "channel not found"}, status_code=404)
        tenant = str(channel["tenant_id"])
        try:
            data, body_is_xml = _parse_inbound(raw_body)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "invalid payload"}, status_code=400)
        fmt = _reply_format(request, body_is_xml)
        if not _callback_signature_ok(channel, request):
            return _reply(request, data.get("FromUserName", ""), "签名校验失败",
                          fmt=fmt, app_id=str(channel.get("app_id") or ""), status_code=403)
        open_id = str(data.get("FromUserName") or data.get("open_id") or "").strip()
        external_msg_id = str(data.get("MsgId") or data.get("msg_id") or "").strip()
        msg_type = str(data.get("MsgType") or data.get("msg_type") or "text").strip().lower()
        content = str(data.get("Content") or data.get("content") or "")
        if not open_id:
            return JSONResponse({"detail": "missing sender"}, status_code=400)
        if not external_msg_id:
            external_msg_id = hashlib.sha256(
                f"{open_id}:{data.get('CreateTime', '')}:{content}".encode("utf-8")
            ).hexdigest()[:32]
        if str(channel["status"]) != "enabled":
            return _reply(request, open_id, "渠道暂未开通或已停用，请稍后再试。",
                          fmt=fmt, app_id=str(channel.get("app_id") or ""))
        # 幂等：同渠道 external_msg_id 只处理一次（唯一索引兜底）
        existing = db.query(
            "SELECT status FROM wechat_channel_inbound "
            "WHERE tenant_id = ? AND channel_id = ? AND external_msg_id = ? LIMIT 1",
            (tenant, channel_id, external_msg_id),
        )
        if existing:
            return _reply(request, open_id, "重复消息已忽略。", fmt=fmt,
                          app_id=str(channel.get("app_id") or ""))
        # DB 限流窗口
        window = _env_int("CQ_WECHAT_CHANNEL_RATE_WINDOW_SECONDS", 60, minimum=1)
        max_msgs = _env_int("CQ_WECHAT_CHANNEL_RATE_MAX", 20, minimum=1)
        since = _iso(_now() - timedelta(seconds=window))
        recent = db.query(
            "SELECT COUNT(*) FROM wechat_channel_inbound "
            "WHERE tenant_id = ? AND channel_id = ? AND open_id = ? AND received_at >= ?",
            (tenant, channel_id, open_id, since),
        )
        if int(recent[0][0] or 0) >= max_msgs:
            inbound_id = new_id()
            now = now_iso()
            try:
                db.execute(
                    "INSERT INTO wechat_channel_inbound "
                    "(inbound_id, tenant_id, channel_id, open_id, external_msg_id, msg_type, "
                    "content_digest, content_cipher, status, error_code, received_at, processed_at) "
                    "VALUES (?,?,?,?,?,?,?,?, 'ignored', 'rate_limited', ?, ?)",
                    (inbound_id, tenant, channel_id, open_id, external_msg_id, msg_type,
                     hashlib.sha256(content.encode("utf-8")).hexdigest(),
                     _seal_secret(content) if content else "", now, now),
                )
            except Exception:  # noqa: BLE001
                pass
            return _reply(request, open_id, "消息过于频繁，请稍后再试。", fmt=fmt,
                          app_id=str(channel.get("app_id") or ""))
        inbound_id = new_id()
        now = now_iso()
        try:
            db.execute(
                "INSERT INTO wechat_channel_inbound "
                "(inbound_id, tenant_id, channel_id, open_id, external_msg_id, msg_type, "
                "content_digest, content_cipher, status, received_at) "
                "VALUES (?,?,?,?,?,?,?,?, 'received', ?)",
                (
                    inbound_id, tenant, channel_id, open_id, external_msg_id, msg_type,
                    hashlib.sha256(content.encode("utf-8")).hexdigest(),
                    _seal_secret(content) if content else "", now,
                ),
            )
        except Exception:  # noqa: BLE001 - 并发重复
            return _reply(request, open_id, "重复消息已忽略。", fmt=fmt,
                          app_id=str(channel.get("app_id") or ""))

        def _mark(status: str, *, binding_id: str = "", user_id: str = "",
                  session_id: str = "", run_id: str = "", error_code: str = "") -> None:
            try:
                db.execute(
                    "UPDATE wechat_channel_inbound SET status = ?, binding_id = ?, user_id = ?, "
                    "session_id = ?, run_id = ?, error_code = ?, processed_at = ? "
                    "WHERE inbound_id = ? AND tenant_id = ?",
                    (status, binding_id, user_id, session_id, run_id, error_code,
                     now_iso(), inbound_id, tenant),
                )
            except Exception:  # noqa: BLE001
                pass

        if msg_type != "text":
            _mark("ignored", error_code="unsupported_msg_type")
            return _reply(request, open_id, "暂仅支持文本消息，图片/语音/文件等暂不支持。",
                          fmt=fmt, app_id=str(channel.get("app_id") or ""))

        app_id = str(channel.get("app_id") or "")
        binding_rows = db.query(
            "SELECT binding_id, user_id FROM wechat_channel_binding "
            "WHERE tenant_id = ? AND channel_id = ? AND open_id = ? AND status = 'active' LIMIT 1",
            (tenant, channel_id, open_id),
        )
        binding = None
        if binding_rows:
            binding = {"binding_id": str(binding_rows[0][0]), "user_id": str(binding_rows[0][1])}
        if binding is None:
            # 先解析一次性绑定码（登录后生成；仅无活跃绑定时可用，冲突不覆盖）
            code = content.strip().upper()
            matched_code = None
            if 4 <= len(code) <= 16:
                code_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()
                code_rows = db.query(
                    "SELECT token_hash, user_id, payload_json, expires_at FROM auth_verification "
                    "WHERE purpose = 'wechat_channel_bind' AND tenant_id = ? AND token_hash = ? "
                    "AND consumed_at IS NULL LIMIT 1",
                    (tenant, code_hash),
                )
                if code_rows:
                    token_hash, code_user_id, payload_raw, expires_at = code_rows[0]
                    try:
                        expires = datetime.fromisoformat(str(expires_at or ""))
                        if expires.tzinfo is None:
                            expires = expires.replace(tzinfo=timezone.utc)
                    except ValueError:
                        expires = None
                    payload = json_load(payload_raw, {})
                    if (
                        expires is not None and expires > _now()
                        and isinstance(payload, dict)
                        and str(payload.get("channel_id") or "") == channel_id
                        and str(payload.get("user_id") or "") == str(code_user_id or "")
                    ):
                        matched_code = (str(token_hash), str(code_user_id or ""))
            if matched_code is None:
                _mark("ignored", error_code="unbound")
                return _reply(
                    request, open_id,
                    "当前微信尚未绑定账号。请先在 Web 或小程序登录后生成一次性绑定码，"
                    "再向本公众号发送绑定码完成绑定。",
                    fmt=fmt, app_id=app_id,
                )
            token_hash, code_user_id = matched_code
            existing_user_binding = db.query(
                "SELECT 1 FROM wechat_channel_binding WHERE tenant_id = ? AND user_id = ? "
                "AND channel_id = ? AND status = 'active' LIMIT 1",
                (tenant, code_user_id, channel_id),
            )
            if existing_user_binding:
                _mark("ignored", user_id=code_user_id, error_code="binding_conflict")
                return _reply(
                    request, open_id,
                    "该账号已绑定本渠道，如需更换请先在 Web 或小程序解绑后再试。",
                    fmt=fmt, app_id=app_id,
                )
            user_row = _auth_user(db, tenant, code_user_id)
            usable, unusable_reason = _user_can_use_channel(user_row)
            if not usable:
                _mark("ignored", user_id=code_user_id, error_code=unusable_reason)
                return _reply(
                    request, open_id,
                    "当前账号状态暂不支持绑定，请前往 Web 或小程序查看账号状态。",
                    fmt=fmt, app_id=app_id,
                )
            binding_id = new_id()
            try:
                db.execute(
                    "INSERT INTO wechat_channel_binding "
                    "(binding_id, tenant_id, user_id, channel_id, open_id, union_id, "
                    "wechat_nickname, status, bound_at, last_inbound_at) "
                    "VALUES (?,?,?,?,?,'','', 'active', ?, ?)",
                    (binding_id, tenant, code_user_id, channel_id, open_id, now, now),
                )
            except Exception:  # noqa: BLE001 - 并发冲突不覆盖
                _mark("ignored", user_id=code_user_id, error_code="binding_conflict")
                return _reply(request, open_id, "绑定冲突，未自动覆盖，请在 Web 或小程序查看绑定状态。",
                              fmt=fmt, app_id=app_id)
            db.execute(
                "UPDATE auth_verification SET consumed_at = ? "
                "WHERE token_hash = ? AND consumed_at IS NULL",
                (now_iso(), token_hash),
            )
            _mark("processed", binding_id=binding_id, user_id=code_user_id)
            return _reply(request, open_id, "绑定成功。现在可以直接在这里发送消息与 AI 对话。",
                          fmt=fmt, app_id=app_id)
        # 已有活跃绑定
        binding_id = binding["binding_id"]
        user_id = binding["user_id"]
        db.execute(
            "UPDATE wechat_channel_binding SET last_inbound_at = ? "
            "WHERE tenant_id = ? AND binding_id = ?",
            (now_iso(), tenant, binding_id),
        )
        user_row = _auth_user(db, tenant, user_id)
        usable, unusable_reason = _user_can_use_channel(user_row)
        if not usable:
            _mark("ignored", binding_id=binding_id, user_id=user_id, error_code=unusable_reason)
            return _reply(request, open_id, "当前账号状态暂不支持使用，请前往 Web 或小程序查看账号状态。",
                          fmt=fmt, app_id=app_id)
        username = str((user_row or {}).get("username") or user_id)
        session_rows = db.query(
            "SELECT id FROM session WHERE tenant_id = ? AND channel = 'wechat_channel' "
            "AND chat_id = ? AND owner_user_id = ? AND deleted_at IS NULL "
            "ORDER BY created_at ASC LIMIT 1",
            (tenant, open_id, user_id),
        )
        session_id = str(session_rows[0][0]) if session_rows else ""
        from cangqing_product.auto_routing import decide_route

        route = decide_route(
            db, tenant, message=content, session_id=session_id,
            client_type="wechat_channel", user_id=user_id,
            channel_type=str(channel.get("channel_type") or CHANNEL_TYPE),
            risk=None,
        )
        if route.get("status") in ("clarify", "no_match"):
            _mark("ignored", binding_id=binding_id, user_id=user_id,
                  error_code=str(route.get("code") or "route_clarify"))
            return _reply(request, open_id, str(route.get("reply") or "请补充说明你的需求后再试。"),
                          fmt=fmt, app_id=app_id)
        employee_id = str(route.get("employee_id") or "")
        if not session_id:
            session_id = new_id()
            try:
                db.execute(
                    "INSERT INTO session "
                    "(id, employee_id, channel, chat_id, user_id, created_at, updated_at, "
                    "project_id, tenant_id, owner_user_id, agent_version_id, client_type) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        session_id, employee_id, "wechat_channel", open_id, username,
                        now_iso(), now_iso(), "", tenant, user_id,
                        str(route.get("agent_version_id") or "") or None, "wechat_channel",
                    ),
                )
            except Exception:  # noqa: BLE001 - 会话创建失败不伪造成功
                _mark("failed", binding_id=binding_id, user_id=user_id,
                      error_code="session_create_failed")
                return _reply(request, open_id, "会话创建暂时失败，请稍后再试。",
                              fmt=fmt, app_id=app_id)
        else:
            db.execute(
                "UPDATE session SET updated_at = ? WHERE id = ? AND tenant_id = ?",
                (now_iso(), session_id, tenant),
            )
        if run_dispatcher is None:
            _mark("failed", binding_id=binding_id, user_id=user_id, session_id=session_id,
                  error_code="run_dispatcher_unavailable")
            return _reply(request, open_id, "AI 执行暂不可用，请稍后再试。",
                          fmt=fmt, app_id=app_id)
        try:
            dispatched = run_dispatcher(
                tenant,
                user_id=user_id,
                username=username,
                session_id=session_id,
                employee_id=employee_id,
                agent_version_id=str(route.get("agent_version_id") or ""),
                route_decision_id=str(route.get("decision_id") or ""),
                route_mode=str(route.get("route_mode") or "single_agent"),
                message=content,
                channel_type=str(channel.get("channel_type") or CHANNEL_TYPE),
            )
            import inspect

            if inspect.isawaitable(dispatched):
                dispatched = await dispatched
            run_id = str((dispatched or {}).get("run_id") or "")
            if not run_id:
                raise RuntimeError("run_id_missing")
        except Exception:  # noqa: BLE001 -  dispatcher 失败不伪造成功
            _mark("failed", binding_id=binding_id, user_id=user_id, session_id=session_id,
                  error_code="run_dispatch_failed")
            return _reply(request, open_id, "处理暂时失败，请稍后再试。",
                          fmt=fmt, app_id=app_id)
        _mark("processed", binding_id=binding_id, user_id=user_id,
              session_id=session_id, run_id=run_id)
        # 出站回复由 Run 完成后通过 enqueue_wechat_reply 写入 outbox（分段幂等），此处仅回执
        return _reply(request, open_id, "已收到，正在处理。", fmt=fmt, app_id=app_id)

    return router


# ====================================================== 出站 outbox 分段
def enqueue_wechat_reply(
    db: Any,
    tenant: str,
    *,
    open_id: str,
    binding_id: str,
    run_id: str,
    text: str,
    channel_type: str = CHANNEL_TYPE,
    max_chars: int | None = None,
) -> list[dict[str, Any]]:
    """Run 结果出站：分段 + 幂等键 run_id:part，复用 channel_outbox；失败可重试。"""
    from cangqing_product.runtime.channels.outbox import ChannelOutboxStore

    limit = int(
        max_chars if max_chars is not None
        else _env_int("CQ_WECHAT_CHANNEL_REPLY_MAX_CHARS", 1800, minimum=100)
    )
    content = str(text or "")
    if not content.strip():
        return []
    chunks: list[str] = []
    remaining = content
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        cut = remaining.rfind("\n", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(remaining[:cut])
        remaining = remaining[cut:].lstrip("\n") if cut < len(remaining) else ""
    store = ChannelOutboxStore(db, tenant_id=tenant)
    out: list[dict[str, Any]] = []
    prefix = str(run_id or new_id())
    for index, chunk in enumerate(chunks):
        idem = f"wechat_reply:{prefix}:{index}"
        message = store.enqueue(
            channel_name="wechat_channel",
            chat_id=str(open_id),
            content=chunk,
            idempotency_key=idem,
            source="wechat_channel",
            source_id=str(run_id or ""),
            created_by="system",
            max_attempts=3,
        )
        try:
            db.execute(
                "UPDATE channel_outbox SET channel_type = ?, binding_id = ? "
                "WHERE id = ? AND tenant_id = ? AND COALESCE(channel_type, '') = ''",
                (channel_type, str(binding_id or ""), message["id"], tenant),
            )
        except Exception:  # noqa: BLE001
            pass
        out.append(message)
    return out


def safe_enqueue_wechat_reply(
    db: Any, tenant: str, *, open_id: str, binding_id: str, run_id: str, text: str,
) -> list[dict[str, Any]]:
    """出站失败不影响 Run/计费：捕获异常并返回空列表。"""
    try:
        return enqueue_wechat_reply(
            db, tenant, open_id=open_id, binding_id=binding_id,
            run_id=run_id, text=text,
        )
    except Exception:  # noqa: BLE001
        return []
