"""知题 AI 消费端认证：手机号验证码注册/登录 + 微信扫码登录（migration 071）。

设计要点（与用户确认口径一致）：
- 注册 = 手机号 + 短信验证码 + 年级必选（密码可选设置）；``username`` 直接使用
  手机号；数据库用户全局标识沿用 ``auth_user.user_id``（uuid4 hex，不对外展示），
  Web 与小程序共用同一 user_id 账号体系。
- 登录 = 手机号验证码为主；用户名/手机号 + 密码沿用现有 ``/api/auth/login`` 兼容；
  微信扫码登录走开放平台网站应用 OAuth（snsapi_login），凭据未配置时
  ``/api/auth/wechat/status`` 返回 ``enabled=false``，前端入口显示「暂未开通」。
- 短信凭据统一走环境变量（``CQ_SMS_*``），不写死；未配置凭据时为 dev 模式，
  验证码直接回显在发送响应中（仅限本地开发），生产配置服务商后切换真实发送。
- 会话 Cookie 与控制台网关同一套（``cq_session``，同密钥），登录后 ``/api/auth/me``
  由网关统一返回。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import APIRouter, Body, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from cangqing_product.consumer import grade_is_valid, set_consumer_grade

logger = logging.getLogger(__name__)

PHONE_RE = re.compile(r"^1[3-9]\d{9}$")
OTP_TTL_MINUTES = 10
OTP_MAX_ATTEMPTS = 5
OTP_SEND_INTERVAL_SECONDS = 60
OTP_DAILY_LIMIT = 10
REAUTH_TTL_SECONDS = 300
LOGIN_TICKET_TTL_SECONDS = 600
DELETION_COOLING_OFF_DAYS = 30

OTP_PURPOSES = (
    "register", "login", "reset_password", "bind_phone", "wechat_bind",
    "change_phone_new", "reauth",
)
OTP_PURPOSE_PATTERN = "^(" + "|".join(OTP_PURPOSES) + ")$"


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return max(minimum, int(raw)) if raw else default
    except ValueError:
        return default


def consumer_tenant() -> str:
    """固定产品租户（参数化，服务端配置，前端不传租户参数）。"""
    return (
        os.environ.get("CQ_PRODUCT_TENANT")
        or os.environ.get("CQ_CONSUMER_TENANT")
        or "default"
    ).strip() or "default"


def _mask_phone(phone: str) -> str:
    value = str(phone or "").strip()
    if len(value) >= 7:
        return f"{value[:3]}****{value[-4:]}"
    return ""


def _token_hash(token: str) -> str:
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def _wechat_identity_id(openid: str) -> str:
    return "wx_" + hashlib.sha256(str(openid or "").encode("utf-8")).hexdigest()[:16]


def _mask_openid(openid: str) -> str:
    value = str(openid or "")
    if not value:
        return ""
    if len(value) <= 8:
        return "****" + value[-4:]
    prefix = value.split(":", 1)[0] + ":" if ":" in value else ""
    tail = value[-4:]
    return f"{prefix}****{tail}"


def _wechat_provider_type(openid: str) -> str:
    value = str(openid or "")
    if value.startswith("mp:") or value.startswith("dev:"):
        return "miniapp"
    return "web"


def _account_columns() -> str:
    return (
        "username, role, tenant_id, user_id, display_name, status, mobile, password_hash, "
        "COALESCE(password_usable, 0), phone_verified_at, deletion_requested_at, "
        "deletion_effective_at, deleted_at"
    )


def _load_account_row(db: Any, username: str) -> dict[str, Any] | None:
    try:
        rows = db.query(
            f"SELECT {_account_columns()} FROM auth_user "
            "WHERE tenant_id = ? AND username = ? LIMIT 1",
            (db.tenant_id, username),
        )
    except Exception:  # noqa: BLE001 - 074 尚未迁移时退回基础列
        rows = db.query(
            "SELECT username, role, tenant_id, user_id, display_name, status, mobile, "
            "password_hash, 0, '', '', '', '' FROM auth_user "
            "WHERE tenant_id = ? AND username = ? LIMIT 1",
            (db.tenant_id, username),
        )
    if not rows:
        return None
    return dict(zip(
        (
            "username", "role", "tenant_id", "user_id", "display_name", "status",
            "mobile", "password_hash", "password_usable", "phone_verified_at",
            "deletion_requested_at", "deletion_effective_at", "deleted_at",
        ),
        rows[0],
    ))


def _wechat_bind_rows(db: Any, user_id: str) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT openid, unionid, user_id, username, nickname, avatar_url, bound_at "
        "FROM wechat_bind WHERE tenant_id = ? AND user_id = ? ORDER BY bound_at ASC",
        (db.tenant_id, user_id),
    )
    return [
        dict(zip(
            ("openid", "unionid", "user_id", "username", "nickname", "avatar_url", "bound_at"),
            row,
        ))
        for row in rows
    ]


def _identity_item(bind: dict[str, Any], *, can_unbind: bool) -> dict[str, Any]:
    openid = str(bind.get("openid") or "")
    return {
        "identity_id": _wechat_identity_id(openid),
        "provider": "wechat",
        "provider_type": _wechat_provider_type(openid),
        "nickname": str(bind.get("nickname") or ""),
        "avatar_url": str(bind.get("avatar_url") or ""),
        "openid_masked": _mask_openid(openid),
        "bound_at": str(bind.get("bound_at") or ""),
        "can_unbind": can_unbind,
    }


def _account_fields_from_row(db: Any, row: dict[str, Any]) -> dict[str, Any]:
    user_id = str(row.get("user_id") or "")
    binds: list[dict[str, Any]] = []
    if user_id:
        try:
            binds = _wechat_bind_rows(db, user_id)
        except Exception:  # noqa: BLE001 - 071 未迁移时按未绑定处理
            binds = []
    mobile = str(row.get("mobile") or "")
    requested = str(row.get("deletion_requested_at") or "")
    effective = str(row.get("deletion_effective_at") or "")
    return {
        "masked_phone": _mask_phone(mobile),
        "phone_bound": bool(mobile and str(row.get("phone_verified_at") or "")),
        "password_usable": bool(int(row.get("password_usable") or 0)),
        "wechat_bound": bool(binds),
        "wechat_identity_count": len(binds),
        "deletion_pending": bool(requested and effective and not row.get("deleted_at")),
        "deletion_requested_at": requested or None,
        "deletion_effective_at": effective or None,
        "account_status": str(row.get("status") or "active"),
    }


def account_public_fields(tenant_id: str, username: str) -> dict[str, Any]:
    """当前账号安全扩展字段（供 /api/auth/me 等响应使用）。"""
    try:
        from cangqing_product.runtime.storage.db import Database

        db = Database(tenant_id=tenant_id)
        row = _load_account_row(db, username)
        if row is None:
            return {}
        return _account_fields_from_row(db, row)
    except Exception:  # noqa: BLE001
        return {}


def consumer_deletion_pending(tenant_id: str, username: str) -> bool:
    """账号是否处于注销冷静期（供网关写操作闸门使用）。"""
    try:
        from cangqing_product.runtime.storage.db import Database

        db = Database(tenant_id=tenant_id)
        row = _load_account_row(db, username)
        if not row:
            return False
        return bool(
            row.get("deletion_requested_at")
            and row.get("deletion_effective_at")
            and not row.get("deleted_at")
        )
    except Exception:  # noqa: BLE001
        return False

#: 微信开放平台网站应用 OAuth 端点
WECHAT_QRCODE_URL = "https://open.weixin.qq.com/connect/qrconnect"
WECHAT_TOKEN_URL = "https://api.weixin.qq.com/sns/oauth2/access_token"
WECHAT_USERINFO_URL = "https://api.weixin.qq.com/sns/userinfo"

#: 微信小程序登录端点（jscode2session / 接口调用凭证 / 手机号快速验证）
WECHAT_MINIAPP_SESSION_URL = "https://api.weixin.qq.com/sns/jscode2session"
WECHAT_MINIAPP_TOKEN_URL = "https://api.weixin.qq.com/cgi-bin/token"
WECHAT_MINIAPP_PHONE_URL = "https://api.weixin.qq.com/wxa/business/getuserphonenumber"

#: 与控制台网关一致的临时 state Cookie（防止 OAuth CSRF）
WECHAT_STATE_COOKIE = "cq_wechat_state"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _normalize_phone(phone: str) -> str:
    value = str(phone or "").strip()
    if not PHONE_RE.fullmatch(value):
        raise ValueError("请输入正确的中国大陆手机号")
    return value


def _sms_config() -> dict[str, str]:
    """短信服务商配置位：统一环境变量，不写死凭据。

    支持的服务商占位：``aliyun`` / ``tencent``；为空或 ``dev`` 时进入 dev 模式
    （验证码回显响应 + 写日志）。真实服务商对接时在此分派。
    """

    return {
        "provider": (os.environ.get("CQ_SMS_PROVIDER") or "dev").strip().lower(),
        "access_key_id": os.environ.get("CQ_SMS_ACCESS_KEY_ID", ""),
        "access_key_secret": os.environ.get("CQ_SMS_ACCESS_KEY_SECRET", ""),
        "sign_name": os.environ.get("CQ_SMS_SIGN_NAME", ""),
        "template_code": os.environ.get("CQ_SMS_TEMPLATE_CODE", ""),
    }


def _sms_enabled() -> bool:
    cfg = _sms_config()
    return bool(cfg["access_key_id"] and cfg["access_key_secret"] and cfg["sign_name"])


def _send_sms(phone: str, code: str) -> None:
    cfg = _sms_config()
    if cfg["provider"] in {"", "dev", "none"}:
        # 审计脱敏：日志不输出明文验证码与完整手机号（dev 回显仅在响应体）。
        logger.warning(
            "知题 AI 短信验证码（dev 模式，未配置短信服务商）: %s", _mask_phone(phone),
        )
        return
    # 真实服务商对接（aliyun/tencent）需要 AccessKey 等凭据与签名实现；
    # 凭据未配置时在此拒绝发送，避免伪造发送成功。
    raise ValueError("短信服务商尚未对接，请先配置 CQ_SMS_* 环境变量")


class PhoneCodeIn(BaseModel):
    phone: str = Field(min_length=1, max_length=20)
    purpose: str = Field(default="register", pattern=OTP_PURPOSE_PATTERN)


class PhoneRegisterIn(BaseModel):
    phone: str = Field(min_length=1, max_length=20)
    code: str = Field(min_length=4, max_length=8)
    grade: str = Field(min_length=1, max_length=32)
    password: str | None = Field(default=None, min_length=6, max_length=128)
    display_name: str | None = Field(default=None, max_length=64)
    client: str = Field(default="web", pattern="^(web|miniapp)$")


class PhoneLoginIn(BaseModel):
    phone: str = Field(min_length=1, max_length=20)
    code: str = Field(min_length=4, max_length=8)
    # 客户端类型：web（默认，签发 Cookie 会话）/ miniapp（返回 Bearer access/refresh token）
    client: str = Field(default="web", pattern="^(web|miniapp)$")


class MiniappSessionIn(BaseModel):
    code: str = Field(min_length=1, max_length=256)
    phone_code: str | None = Field(default=None, max_length=256)
    nickname: str | None = Field(default=None, max_length=64)
    avatar_url: str | None = Field(default=None, max_length=512)
    # 仅开发环境：本地未配置微信小程序凭据时，前端传入联调手机号完成一键登录
    dev_phone: str | None = Field(default=None, max_length=20)


class MiniappRefreshIn(BaseModel):
    refresh_token: str = Field(min_length=1, max_length=4096)


class ReauthVerifyIn(BaseModel):
    code: str | None = Field(default=None, min_length=4, max_length=8)
    password: str | None = Field(default=None, min_length=1, max_length=128)


class ReauthTokenIn(BaseModel):
    reauth_token: str | None = Field(default=None, max_length=4096)


class PasswordSetIn(BaseModel):
    password: str = Field(min_length=6, max_length=128)
    reauth_token: str = Field(min_length=1, max_length=4096)


class PasswordResetIn(BaseModel):
    phone: str = Field(min_length=1, max_length=20)
    code: str = Field(min_length=4, max_length=8)
    new_password: str = Field(min_length=6, max_length=128)


class PasswordLoginIn(BaseModel):
    phone: str = Field(min_length=1, max_length=20)
    password: str = Field(min_length=1, max_length=128)
    client: str = Field(default="web", pattern="^(web|miniapp)$")


class PhoneChangeIn(BaseModel):
    new_phone: str = Field(min_length=1, max_length=20)
    code: str = Field(min_length=4, max_length=8)
    reauth_token: str = Field(min_length=1, max_length=4096)


class DeleteRequestIn(BaseModel):
    reauth_token: str = Field(min_length=1, max_length=4096)
    reason: str | None = Field(default=None, max_length=200)


class MiniappBindIn(BaseModel):
    code: str | None = Field(default=None, max_length=256)
    nickname: str | None = Field(default=None, max_length=64)
    avatar_url: str | None = Field(default=None, max_length=512)


class MiniappPhoneCompleteIn(BaseModel):
    login_ticket: str = Field(min_length=1, max_length=4096)
    phone: str = Field(min_length=1, max_length=20)
    code: str = Field(min_length=4, max_length=8)
    purpose: str = Field(default="login", pattern="^(login|register)$")


class MiniappPhoneRegisterIn(BaseModel):
    phone: str = Field(min_length=1, max_length=20)
    code: str = Field(min_length=4, max_length=8)
    display_name: str | None = Field(default=None, max_length=64)
    grade: str | None = Field(default=None, max_length=32)


class MiniappPhoneLoginIn(BaseModel):
    phone: str = Field(min_length=1, max_length=20)
    code: str = Field(min_length=4, max_length=8)


def _account_dict(row: Any) -> dict[str, Any]:
    return dict(zip(
        (
            "username", "role", "tenant_id", "user_id", "display_name", "status",
            "mobile", "password_hash", "password_usable", "phone_verified_at",
            "deletion_requested_at", "deletion_effective_at", "deleted_at",
        ),
        row,
    ))


def _find_user_by_phone_or_username(db: Any, tenant: str, value: str) -> dict[str, Any] | None:
    try:
        rows = db.query(
            f"SELECT {_account_columns()} FROM auth_user WHERE tenant_id = ? "
            "AND (mobile = ? OR (username = ? AND (mobile IS NULL OR mobile = ''))) LIMIT 1",
            (tenant, value, value),
        )
    except Exception:  # noqa: BLE001 - 074 尚未迁移
        rows = db.query(
            "SELECT username, role, tenant_id, user_id, display_name, status, mobile, "
            "password_hash, 0, '', '', '', '' FROM auth_user WHERE tenant_id = ? "
            "AND (mobile = ? OR (username = ? AND (mobile IS NULL OR mobile = ''))) LIMIT 1",
            (tenant, value, value),
        )
    if not rows:
        return None
    return _account_dict(rows[0])


def _find_account_by_mobile(db: Any, phone: str) -> dict[str, Any] | None:
    rows = db.query(
        f"SELECT {_account_columns()} FROM auth_user WHERE tenant_id = ? AND mobile = ? LIMIT 1",
        (db.tenant_id, phone),
    )
    return _account_dict(rows[0]) if rows else None


async def _miniapp_openid_from_code(code: str) -> tuple[str, str]:
    app_id, app_secret = _miniapp_creds()
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(
            WECHAT_MINIAPP_SESSION_URL,
            params={
                "appid": app_id, "secret": app_secret,
                "js_code": code, "grant_type": "authorization_code",
            },
        )
        data = resp.json()
    openid = str(data.get("openid") or "")
    unionid = str(data.get("unionid") or "")
    if not openid:
        raise ValueError(str(data.get("errmsg") or "微信授权失败，请重试"))
    return openid, unionid


async def _miniapp_phone_from_code(phone_code: str) -> str:
    app_id, app_secret = _miniapp_creds()
    async with httpx.AsyncClient(timeout=10) as client:
        token_resp = await client.get(
            WECHAT_MINIAPP_TOKEN_URL,
            params={
                "grant_type": "client_credential",
                "appid": app_id, "secret": app_secret,
            },
        )
        token_data = token_resp.json()
        access_token = str(token_data.get("access_token") or "")
        if not access_token:
            raise ValueError(str(token_data.get("errmsg") or "微信接口凭证获取失败"))
        phone_resp = await client.post(
            WECHAT_MINIAPP_PHONE_URL,
            params={"access_token": access_token},
            json={"code": phone_code},
        )
        phone_data = phone_resp.json()
    if int(phone_data.get("errcode") or 0) != 0:
        raise ValueError(str(phone_data.get("errmsg") or "手机号授权校验失败"))
    phone_info = phone_data.get("phone_info") or {}
    pure = str(phone_info.get("purePhoneNumber") or "").strip()
    if not PHONE_RE.fullmatch(pure):
        raise ValueError("未能获取有效手机号，请重试")
    return pure


def _miniapp_creds() -> tuple[str, str]:
    app_id = os.environ.get("CQ_WECHAT_MINIAPP_APP_ID", "").strip()
    app_secret = os.environ.get("CQ_WECHAT_MINIAPP_APP_SECRET", "").strip()
    return app_id, app_secret


def _miniapp_ttl(name: str, default: int, minimum: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return max(minimum, int(raw)) if raw else default
    except ValueError:
        return default


def _issue_miniapp_tokens(
    user: Any, session_id: str | None, *, db: Any = None,
) -> dict[str, Any]:
    """签发小程序 Bearer 令牌：短期 access + 长期 refresh（复用服务端会话 jti）。"""
    from cangqing_product.runtime.services.auth import issue_token

    access_ttl = _miniapp_ttl("CQ_MINIAPP_ACCESS_TTL", 1800, 300)
    refresh_ttl = _miniapp_ttl("CQ_MINIAPP_REFRESH_TTL", 30 * 86400, 3600)
    refresh_token = issue_token(
        user, refresh_ttl, session_id=session_id, token_type="refresh",
    )
    if db is not None and session_id:
        try:
            db.execute(
                "UPDATE auth_session SET refresh_token_hash = ?, refresh_expires_at = ? "
                "WHERE id = ? AND tenant_id = ? AND username = ?",
                (
                    _token_hash(refresh_token),
                    _iso(_utcnow() + timedelta(seconds=refresh_ttl)),
                    session_id, user.tenant_id, user.username,
                ),
            )
        except Exception:  # noqa: BLE001 - 074 尚未迁移时保持兼容
            pass
    return {
        "access_token": issue_token(user, access_ttl, session_id=session_id),
        "refresh_token": refresh_token,
        "expires_in": access_ttl,
        "token_type": "Bearer",
    }


def _create_verification(
    db: Any, purpose: str, *, user_id: str = "", username: str = "", phone: str = "",
    session_id: str = "", payload: dict[str, Any] | None = None, ttl_seconds: int,
) -> str:
    raw = secrets.token_urlsafe(32)
    now = _utcnow()
    db.execute(
        "INSERT INTO auth_verification (token_hash, purpose, tenant_id, user_id, username, "
        "phone, session_id, payload_json, created_at, expires_at, consumed_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,NULL)",
        (
            _token_hash(raw), purpose, db.tenant_id, user_id, username, phone, session_id,
            json.dumps(payload or {}, ensure_ascii=False),
            _iso(now), _iso(now + timedelta(seconds=ttl_seconds)),
        ),
    )
    try:
        db.execute(
            "DELETE FROM auth_verification WHERE expires_at < ?",
            (_iso(now - timedelta(days=1)),),
        )
    except Exception:  # noqa: BLE001
        pass
    return raw


def _get_verification(
    db: Any, token: str, purpose: str, *, user_id: str | None = None,
) -> dict[str, Any] | None:
    rows = db.query(
        "SELECT token_hash, purpose, tenant_id, user_id, username, phone, session_id, "
        "payload_json, created_at, expires_at, consumed_at "
        "FROM auth_verification WHERE token_hash = ? AND purpose = ? LIMIT 1",
        (_token_hash(token), purpose),
    )
    if not rows:
        return None
    item = dict(zip(
        (
            "token_hash", "purpose", "tenant_id", "user_id", "username", "phone",
            "session_id", "payload_json", "created_at", "expires_at", "consumed_at",
        ),
        rows[0],
    ))
    if item.get("consumed_at"):
        return None
    if str(item.get("tenant_id") or "") != str(db.tenant_id):
        return None
    if user_id is not None and str(item.get("user_id") or "") != str(user_id):
        return None
    try:
        expires = datetime.fromisoformat(str(item.get("expires_at") or ""))
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if _utcnow() > expires:
            return None
    except ValueError:
        return None
    try:
        item["payload"] = json.loads(str(item.get("payload_json") or "{}"))
        if not isinstance(item["payload"], dict):
            item["payload"] = {}
    except (TypeError, ValueError):
        item["payload"] = {}
    return item


def _consume_verification(db: Any, token_hash: str) -> bool:
    cur = db.execute(
        "UPDATE auth_verification SET consumed_at = ? "
        "WHERE token_hash = ? AND consumed_at IS NULL",
        (_iso(_utcnow()), token_hash),
    )
    return int(getattr(cur, "rowcount", 0) or 0) > 0


def _reauth_ttl() -> int:
    return _env_int("CQ_REAUTH_TTL_SECONDS", REAUTH_TTL_SECONDS, minimum=60)


def _login_ticket_ttl() -> int:
    return _env_int("CQ_LOGIN_TICKET_TTL_SECONDS", LOGIN_TICKET_TTL_SECONDS, minimum=60)


def _deletion_cooling_days() -> int:
    raw = (os.environ.get("CQ_ACCOUNT_DELETION_COOLING_OFF_DAYS") or "").strip()
    try:
        return max(1, int(raw)) if raw else DELETION_COOLING_OFF_DAYS
    except ValueError:
        return DELETION_COOLING_OFF_DAYS


def _otp_store_ok(db: Any) -> bool:
    try:
        db.query("SELECT 1 FROM phone_otp LIMIT 1")
        return True
    except Exception:  # noqa: BLE001 - 表未迁移/库不可用
        return False


def _recent_otp(db: Any, tenant: str, phone: str, purpose: str) -> dict[str, Any] | None:
    rows = db.query(
        "SELECT id, code, expires_at, attempts, used_at, created_at FROM phone_otp "
        "WHERE tenant_id = ? AND phone = ? AND purpose = ? "
        "ORDER BY created_at DESC LIMIT 1",
        (tenant, phone, purpose),
    )
    if not rows:
        return None
    return dict(zip(
        ("id", "code", "expires_at", "attempts", "used_at", "created_at"), rows[0],
    ))


def _otp_daily_count(db: Any, tenant: str, phone: str) -> int:
    since = _iso(_utcnow() - timedelta(days=1))
    rows = db.query(
        "SELECT COUNT(*) FROM phone_otp WHERE tenant_id = ? AND phone = ? "
        "AND created_at >= ?",
        (tenant, phone, since),
    )
    return int(rows[0][0]) if rows else 0


def create_consumer_auth_router() -> APIRouter:
    router = APIRouter()

    def _send_otp(db: Any, phone: str, purpose: str) -> tuple[dict[str, Any] | None, JSONResponse | None]:
        if not _otp_store_ok(db):
            return None, JSONResponse(
                {"detail": "验证码存储不可用，请确认已执行 migration 071"}, status_code=503,
            )
        latest = _recent_otp(db, db.tenant_id, phone, purpose)
        if latest:
            created = latest.get("created_at") or ""
            try:
                last = datetime.fromisoformat(created)
                if last.tzinfo is None:
                    last = last.replace(tzinfo=timezone.utc)
                elapsed = (_utcnow() - last).total_seconds()
                if elapsed < OTP_SEND_INTERVAL_SECONDS:
                    wait = int(OTP_SEND_INTERVAL_SECONDS - elapsed)
                    return None, JSONResponse(
                        {"detail": f"发送过于频繁，请 {max(wait, 1)} 秒后再试"},
                        status_code=429,
                        headers={"Retry-After": str(max(wait, 1))},
                    )
            except ValueError:
                pass
        if _otp_daily_count(db, db.tenant_id, phone) >= OTP_DAILY_LIMIT:
            return None, JSONResponse(
                {"detail": "今日验证码发送次数已达上限，请明天再试"}, status_code=429,
            )
        code = f"{secrets.randbelow(900000) + 100000:06d}"
        cfg = _sms_config()
        try:
            _send_sms(phone, code)
        except ValueError as exc:
            return None, JSONResponse({"detail": str(exc)}, status_code=503)
        try:
            db.execute(
                "INSERT INTO phone_otp (id, tenant_id, phone, code, purpose, expires_at, "
                "attempts, used_at, created_at) VALUES (?,?,?,?,?,?,0,'',?)",
                (
                    uuid.uuid4().hex, db.tenant_id, phone, code, purpose,
                    _iso(_utcnow() + timedelta(minutes=OTP_TTL_MINUTES)), _iso(_utcnow()),
                ),
            )
        except Exception:  # noqa: BLE001 - 存储故障不得伪造成发送成功
            return None, JSONResponse(
                {"detail": "验证码存储失败，请稍后重试"}, status_code=503,
            )
        payload: dict[str, Any] = {"detail": "ok", "ttl_minutes": OTP_TTL_MINUTES}
        if cfg["provider"] in {"", "dev", "none"} or not _sms_enabled():
            # dev 模式回显：仅本地开发使用；生产配置服务商凭据后不再回显。
            payload["dev_code"] = code
        return payload, None

    def _authed(request: Request) -> tuple[Any, str, str, dict[str, Any]]:
        """已登录消费端账号（网关注入身份头 → auth_user 当前行）。"""
        from cangqing_product.identity import gateway_actor
        from cangqing_product.runtime.storage.db import Database

        actor, _role, tenant = gateway_actor(request)
        db = Database(tenant_id=tenant)
        row = _load_account_row(db, actor)
        if row is None:
            raise HTTPException(status_code=401, detail="未登录或登录状态已失效，请重新登录")
        if str(row.get("status") or "active") != "active":
            raise HTTPException(status_code=403, detail="该账号已被停用，请联系管理员")
        return db, tenant, actor, row

    def _session_id(request: Request) -> str:
        return str(request.headers.get("x-cq-session-id") or "").strip()

    def _user_key(row: dict[str, Any]) -> str:
        return str(row.get("user_id") or row.get("username") or "")

    def _user_payload(db: Any, row: dict[str, Any]) -> dict[str, Any]:
        from cangqing_product.consumer import get_consumer_grade, grade_label

        user_id = str(row.get("user_id") or "")
        grade = ""
        if user_id:
            grade = get_consumer_grade(str(row.get("tenant_id") or db.tenant_id), user_id)
        payload: dict[str, Any] = {
            "username": str(row.get("username") or ""),
            "display_name": str(row.get("display_name") or row.get("username") or ""),
            "role": str(row.get("role") or "member"),
            "tenant_id": str(row.get("tenant_id") or db.tenant_id),
            "user_id": user_id,
            "grade": grade,
            "grade_label": grade_label(grade) if grade else "",
            "grade_bound": bool(grade),
        }
        payload.update(_account_fields_from_row(db, row))
        return payload

    def _issue_reauth(db: Any, row: dict[str, Any], session_id: str = "") -> str:
        return _create_verification(
            db, "reauth", user_id=_user_key(row), username=str(row.get("username") or ""),
            phone=str(row.get("mobile") or ""), session_id=session_id,
            payload={"username": str(row.get("username") or "")},
            ttl_seconds=_reauth_ttl(),
        )

    def _verify_reauth_token(db: Any, row: dict[str, Any], token: str) -> bool:
        if not str(token or "").strip():
            return False
        try:
            item = _get_verification(
                db, token, "reauth", user_id=_user_key(row),
            )
        except Exception:  # noqa: BLE001 - 074 未迁移
            return False
        return item is not None

    def _consume_reauth(db: Any, token: str) -> None:
        try:
            db.execute(
                "UPDATE auth_verification SET consumed_at = ? "
                "WHERE token_hash = ? AND consumed_at IS NULL",
                (_iso(_utcnow()), _token_hash(token)),
            )
        except Exception:  # noqa: BLE001
            pass

    def _reauth_error() -> JSONResponse:
        return JSONResponse(
            {"detail": "敏感操作需要二次验证，请重新验证", "code": "reauth_required"},
            status_code=403,
        )

    def _record_event(username: str, action: str, tenant: str, detail: dict[str, Any] | None = None) -> None:
        from cangqing_product.runtime.services.auth import record_auth_event

        safe = dict(detail or {})
        for secret_key in ("code", "password", "token", "reauth_token", "dev_code"):
            safe.pop(secret_key, None)
        actor_name = _mask_phone(username) if PHONE_RE.fullmatch(username) else username
        try:
            record_auth_event(actor_name, action, tenant_id=tenant, detail=safe)
        except Exception:  # noqa: BLE001 - 审计失败不阻断主流程
            pass

    @router.post("/api/auth/phone/send-code")
    async def phone_send_code(body: PhoneCodeIn, request: Request) -> JSONResponse:
        """发送手机验证码；dev 模式（未配置短信凭据）在响应中回显。"""

        try:
            phone = _normalize_phone(body.phone)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        from cangqing_product.runtime.storage.db import Database

        db = Database(tenant_id=consumer_tenant())
        payload, error = _send_otp(db, phone, body.purpose)
        if error is not None:
            return error
        _record_event(
            f"phone:{_mask_phone(phone)}", "auth_otp_send", db.tenant_id,
            {"purpose": body.purpose},
        )
        return JSONResponse(payload or {})

    def _consume_otp(db: Any, phone: str, purpose: str, code: str) -> str | None:
        """校验并消费验证码；成功返回 None，失败返回中文错误。"""

        latest = _recent_otp(db, db.tenant_id, phone, purpose)
        if latest is None:
            return "请先获取验证码"
        if latest.get("used_at"):
            return "验证码已使用，请重新获取"
        if int(latest.get("attempts") or 0) >= OTP_MAX_ATTEMPTS:
            return "验证码错误次数过多，请重新获取"
        try:
            expires = datetime.fromisoformat(str(latest.get("expires_at") or ""))
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            if _utcnow() > expires:
                return "验证码已过期，请重新获取"
        except ValueError:
            return "验证码状态异常，请重新获取"
        if str(code).strip() != str(latest.get("code") or ""):
            db.execute(
                "UPDATE phone_otp SET attempts = attempts + 1 WHERE id = ?",
                (latest["id"],),
            )
            return "验证码错误，请重新输入"
        db.execute(
            "UPDATE phone_otp SET used_at = ? WHERE id = ?",
            (_iso(_utcnow()), latest["id"]),
        )
        return None

    def _create_session_response(
        request: Request,
        row: dict[str, Any],
        event: str,
        *,
        client_type: str = "web",
        db: Any = None,
        extra: dict[str, Any] | None = None,
        source: str | None = None,
    ) -> JSONResponse:
        from cangqing_product.runtime.services.auth import (
            ConsoleUser,
            create_session,
            set_session_cookie,
        )
        from cangqing_product.runtime.storage.db import Database

        if db is None:
            db = Database(tenant_id=str(row.get("tenant_id") or consumer_tenant()))
        user = ConsoleUser(
            username=str(row["username"]),
            role=str(row.get("role") or "member"),
            tenant_id=str(row.get("tenant_id") or db.tenant_id),
            user_id=str(row.get("user_id") or ""),
            display_name=str(row.get("display_name") or row["username"]),
        )
        source_key = request.client.host if request.client else "unknown"
        ua = request.headers.get("user-agent", "")
        session_id = create_session(
            user, source_key=source_key, user_agent=ua,
            client_type=client_type, device_info=ua[:120],
            device_key=request.headers.get("x-device-key", ""),
        )
        user_data = _user_payload(db, row)
        payload: dict[str, Any] = {
            "detail": "ok",
            "user": user_data,
            "needs_grade": not bool(user_data.get("grade")),
        }
        if extra:
            payload.update(extra)
        if client_type == "miniapp":
            if session_id is None:
                return JSONResponse(
                    {"detail": "会话存储不可用，请确认已执行 migration 042"}, status_code=503,
                )
            payload.update(_issue_miniapp_tokens(user, session_id, db=db))
            _record_event(
                user.username, event, user.tenant_id,
                {"source": source or "miniapp_phone", "client": "miniapp"},
            )
            return JSONResponse(payload)
        response = JSONResponse(payload)
        set_session_cookie(response, user, session_id)
        _record_event(
            user.username, event, user.tenant_id,
            {"source": source or "phone", "client": "web"},
        )
        return response

    @router.post("/api/auth/phone/register")
    async def phone_register(body: PhoneRegisterIn, request: Request) -> JSONResponse:
        """手机号 + 验证码 + 年级注册；username 即手机号，密码可选。"""

        try:
            phone = _normalize_phone(body.phone)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        if not grade_is_valid(body.grade):
            return JSONResponse({"detail": "请选择有效的年级"}, status_code=400)
        from cangqing_product.runtime.services.auth import hash_password
        from cangqing_product.runtime.storage.org import new_user_id
        from cangqing_product.runtime.storage.db import Database

        tenant = consumer_tenant()
        db = Database(tenant_id=tenant)
        if not _otp_store_ok(db):
            return JSONResponse(
                {"detail": "验证码存储不可用，请确认已执行 migration 071"}, status_code=503,
            )
        error = _consume_otp(db, phone, "register", body.code)
        if error:
            return JSONResponse({"detail": error}, status_code=400)
        try:
            existing = _find_user_by_phone_or_username(db, db.tenant_id, phone)
        except Exception:  # noqa: BLE001 - 用户目录未迁移
            return JSONResponse(
                {"detail": "用户目录不可用，请确认已执行 migration 038/053"}, status_code=503,
            )
        if existing:
            return JSONResponse(
                {"detail": "该手机号已注册，请直接登录"}, status_code=409,
            )
        password_hash = hash_password(
            body.password if body.password else secrets.token_urlsafe(32),
        )
        display_name = str(body.display_name or "").strip() or f"用户{phone[-4:]}"
        now = _iso(_utcnow())
        user_id = new_user_id()
        password_usable = 1 if body.password else 0
        try:
            db.execute(
                "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
                "created_at, updated_at, user_id, display_name, email, mobile, title, source, "
                "phone_verified_at, password_usable) "
                "VALUES (?,?,?, 'member', 'active', ?, ?, ?, ?, '', ?, '', 'phone', ?, ?)",
                (
                    db.tenant_id, phone, password_hash, now, now, user_id,
                    display_name, phone, now, password_usable,
                ),
            )
            set_consumer_grade(db.tenant_id, user_id, body.grade, db=db)
            from cangqing_product.billing_commerce import apply_register_grant

            apply_register_grant(db, user_id, tenant_id=db.tenant_id)
        except Exception as exc:  # noqa: BLE001
            message = str(exc)
            if "UNIQUE" in message.upper() or "duplicate" in message.lower():
                return JSONResponse({"detail": "该手机号已注册，请直接登录"}, status_code=409)
            return JSONResponse(
                {"detail": "注册失败：用户目录或个人资料存储不可用"}, status_code=503,
            )
        row = _load_account_row(db, phone) or {
            "username": phone, "role": "member", "tenant_id": db.tenant_id,
            "user_id": user_id, "display_name": display_name, "mobile": phone,
            "status": "active", "password_usable": password_usable,
            "phone_verified_at": now,
        }
        return _create_session_response(
            request, row, "register", client_type=body.client, db=db,
            extra={"is_new_user": True}, source="phone",
        )

    @router.post("/api/auth/phone/login")
    async def phone_login(body: PhoneLoginIn, request: Request) -> JSONResponse:
        """手机号 + 验证码登录（已注册用户）。"""

        try:
            phone = _normalize_phone(body.phone)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        from cangqing_product.runtime.storage.db import Database

        tenant = consumer_tenant()
        db = Database(tenant_id=tenant)
        if not _otp_store_ok(db):
            return JSONResponse(
                {"detail": "验证码存储不可用，请确认已执行 migration 071"}, status_code=503,
            )
        error = _consume_otp(db, phone, "login", body.code)
        if error:
            return JSONResponse({"detail": error}, status_code=400)
        try:
            row = _find_user_by_phone_or_username(db, db.tenant_id, phone)
        except Exception:  # noqa: BLE001 - 用户目录未迁移
            return JSONResponse(
                {"detail": "用户目录不可用，请确认已执行 migration 038/053"}, status_code=503,
            )
        if row is None:
            return JSONResponse(
                {"detail": "该手机号尚未注册，请先注册"}, status_code=404,
            )
        if str(row.get("status") or "active") != "active":
            return JSONResponse({"detail": "该账号已被停用，请联系管理员"}, status_code=403)
        # 通过 OTP 登录成功的手机号视为已验证
        if str(row.get("mobile") or "") == phone and not row.get("phone_verified_at"):
            now = _iso(_utcnow())
            db.execute(
                "UPDATE auth_user SET phone_verified_at = ?, updated_at = ? "
                "WHERE tenant_id = ? AND username = ?",
                (now, now, db.tenant_id, row["username"]),
            )
            row["phone_verified_at"] = now
        return _create_session_response(
            request, row, "login", client_type=body.client, db=db, source="phone",
        )

    # ------------------------------------------------ 微信小程序一键登录（Bearer Token）
    @router.post("/api/auth/miniapp/session")
    async def miniapp_session(body: MiniappSessionIn, request: Request) -> JSONResponse:
        """微信小程序一键登录/注册（头像 + 微信昵称 + 手机号 → 绑定统一 user_id）。

        - 配置了 ``CQ_WECHAT_MINIAPP_APP_ID/SECRET``：``wx.login`` code → openid；
          ``getPhoneNumber`` phone_code → 手机号（真实微信校验）；未授权手机号时下发
          一次性 ``login_ticket``，由 ``/api/auth/miniapp/phone/complete`` 完成 OTP 绑定；
        - 未配置凭据（本地开发）：接受前端开发环境传入的 ``dev_phone`` 作为联调手机号，
          以 ``mp:dev:{phone}`` 作为稳定 openid 绑定；生产不得使用该分支。
        """
        from cangqing_product.runtime.services.auth import ConsoleUser, create_session
        from cangqing_product.runtime.storage.db import Database
        from cangqing_product.runtime.storage.org import new_user_id

        app_id, app_secret = _miniapp_creds()
        wechat_configured = bool(app_id and app_secret)
        unionid = ""
        db = Database(tenant_id=consumer_tenant())
        if wechat_configured:
            try:
                openid, unionid = await _miniapp_openid_from_code(body.code)
            except (httpx.HTTPError, ValueError) as exc:
                return JSONResponse({"detail": f"微信登录失败：{exc}"}, status_code=400)
            if not body.phone_code:
                try:
                    ticket = _create_verification(
                        db, "wechat_miniapp_login_bind",
                        payload={
                            "openid": openid, "unionid": unionid, "app_id": app_id,
                            "nickname": str(body.nickname or ""),
                            "avatar_url": str(body.avatar_url or ""),
                        },
                        ttl_seconds=_login_ticket_ttl(),
                    )
                except Exception:  # noqa: BLE001 - 074 未迁移
                    return JSONResponse(
                        {"detail": "登录票据存储不可用，请确认已执行 migration 074"},
                        status_code=503,
                    )
                return JSONResponse({
                    "detail": "请完成手机号验证后继续登录",
                    "code": "need_phone_verification",
                    "need_phone_verification": True,
                    "login_ticket": ticket,
                    "expires_in": _login_ticket_ttl(),
                })
            try:
                phone = await _miniapp_phone_from_code(body.phone_code)
            except (httpx.HTTPError, ValueError) as exc:
                return JSONResponse({"detail": f"手机号验证失败：{exc}"}, status_code=400)
        else:
            # 本地开发（未配置微信小程序凭据）：用联调手机号代替微信授权结果
            dev_phone = str(body.dev_phone or "").strip()
            if not PHONE_RE.fullmatch(dev_phone):
                return JSONResponse(
                    {
                        "detail": "微信小程序登录暂未配置，请在开发环境填写联调手机号",
                        "code": "miniapp_login_unavailable",
                    },
                    status_code=503,
                )
            phone = dev_phone
            openid = f"dev:{phone}"
            logger.warning(
                "知题 AI 小程序登录（本地开发模式，未配置微信凭据）: phone=%s",
                _mask_phone(phone),
            )

        bind_key = f"mp:{openid}"
        row: dict[str, Any] | None = None
        # 1) 手机号优先：与 Web 同手机号即同一 user_id（跨端共享账号）
        row = _find_user_by_phone_or_username(db, db.tenant_id, phone)
        # 2) 已绑定小程序 openid（历史兜底）
        existing_bind = None
        try:
            binds = db.query(
                "SELECT user_id, username FROM wechat_bind WHERE openid = ? LIMIT 1",
                (bind_key,),
            )
            if binds:
                existing_bind = (str(binds[0][0] or ""), str(binds[0][1] or ""))
        except Exception:  # noqa: BLE001 - 表未迁移
            return JSONResponse(
                {"detail": "微信登录存储不可用，请确认已执行 migration 071"},
                status_code=503,
            )
        if row is None and existing_bind:
            row = _load_account_row(db, existing_bind[1]) if existing_bind[1] else None
        if (
            row is not None and existing_bind and existing_bind[0]
            and str(row.get("user_id") or "") != existing_bind[0]
        ):
            return JSONResponse(
                {
                    "detail": "该微信已绑定其他账号，请先解绑或使用原账号登录",
                    "code": "wechat_identity_conflict",
                },
                status_code=409,
            )
        if row is not None and str(row.get("status") or "active") != "active":
            return JSONResponse({"detail": "该账号已被停用，请联系管理员"}, status_code=403)
        created = False
        if row is None:
            username = phone
            user_id = new_user_id()
            now = _iso(_utcnow())
            display_name = str(body.nickname or "").strip() or f"用户{phone[-4:]}"
            try:
                db.execute(
                    "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
                    "created_at, updated_at, user_id, display_name, email, mobile, title, source, "
                    "phone_verified_at, password_usable) "
                    "VALUES (?,?,?, 'member', 'active', ?,?,?,?, '', ?, '', 'wechat_miniapp', ?, 0)",
                    (
                        db.tenant_id, username, secrets.token_urlsafe(32),
                        now, now, user_id, display_name, phone, now,
                    ),
                )
                created = True
                row = _load_account_row(db, username) or {
                    "username": username, "role": "member", "tenant_id": db.tenant_id,
                    "user_id": user_id, "display_name": display_name, "status": "active",
                    "mobile": phone, "phone_verified_at": now, "password_usable": 0,
                }
            except Exception as exc:  # noqa: BLE001 - 并发建号 / 存储异常
                if "UNIQUE" in str(exc).upper() or "duplicate" in str(exc).lower():
                    row = _find_user_by_phone_or_username(db, db.tenant_id, username)
                if row is None:
                    return JSONResponse({"detail": "创建账号失败，请稍后重试"}, status_code=503)
        if row is not None and not created:
            # 微信手机号已校验：补齐手机号与验证时间
            now = _iso(_utcnow())
            try:
                if not str(row.get("mobile") or ""):
                    db.execute(
                        "UPDATE auth_user SET mobile = ?, phone_verified_at = ?, updated_at = ? "
                        "WHERE tenant_id = ? AND username = ?",
                        (phone, now, now, db.tenant_id, row["username"]),
                    )
                    row["mobile"] = phone
                    row["phone_verified_at"] = row.get("phone_verified_at") or now
                elif not row.get("phone_verified_at"):
                    db.execute(
                        "UPDATE auth_user SET phone_verified_at = ?, updated_at = ? "
                        "WHERE tenant_id = ? AND username = ?",
                        (now, now, db.tenant_id, row["username"]),
                    )
                    row["phone_verified_at"] = now
            except Exception:  # noqa: BLE001
                pass
        if created and row is not None:
            from cangqing_product.billing_commerce import apply_register_grant

            apply_register_grant(db, str(row.get("user_id") or ""), tenant_id=db.tenant_id)
        # 绑定微信身份（openid / 昵称 / 头像 → user_id）；冲突已在上方拦截
        try:
            db.execute(
                "INSERT INTO wechat_bind (tenant_id, openid, unionid, user_id, username, "
                "nickname, avatar_url, bound_at) VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(openid) DO UPDATE SET unionid = excluded.unionid, "
                "nickname = excluded.nickname, avatar_url = excluded.avatar_url, "
                "bound_at = excluded.bound_at",
                (
                    db.tenant_id, bind_key, unionid, row.get("user_id") or "",
                    str(row["username"]), str(body.nickname or ""),
                    str(body.avatar_url or "")[:512], _iso(_utcnow()),
                ),
            )
        except Exception:  # noqa: BLE001 - 迁移前无 avatar_url 列时退回原字段
            try:
                db.execute(
                    "INSERT INTO wechat_bind (tenant_id, openid, unionid, user_id, username, "
                    "nickname, bound_at) VALUES (?,?,?,?,?,?,?) "
                    "ON CONFLICT(openid) DO UPDATE SET unionid = excluded.unionid, "
                    "nickname = excluded.nickname, bound_at = excluded.bound_at",
                    (
                        db.tenant_id, bind_key, unionid, row.get("user_id") or "",
                        str(row["username"]), str(body.nickname or ""), _iso(_utcnow()),
                    ),
                )
            except Exception:  # noqa: BLE001 - 绑定失败不阻断已建账号登录
                logger.exception("wechat_bind 写入失败 openid=%s", bind_key[:12])
        if created and row is not None:
            row = _load_account_row(db, phone) or row
        user = ConsoleUser(
            username=str(row["username"]),
            role=str(row.get("role") or "member"),
            tenant_id=str(row.get("tenant_id") or db.tenant_id),
            user_id=str(row.get("user_id") or ""),
            display_name=str(row.get("display_name") or row["username"]),
        )
        ua = request.headers.get("user-agent", "")
        source_key = request.client.host if request.client else "unknown"
        session_id = create_session(
            user, source_key=source_key, user_agent=ua,
            client_type="miniapp", device_info=ua[:120],
            device_key=request.headers.get("x-device-key", ""),
        )
        if session_id is None:
            return JSONResponse(
                {"detail": "会话存储不可用，请确认已执行 migration 042"}, status_code=503,
            )
        user_data = _user_payload(db, row)
        _record_event(
            user.username, "login", user.tenant_id,
            {
                "source": "wechat_miniapp" if wechat_configured else "miniapp_dev",
                "created": created,
            },
        )
        payload: dict[str, Any] = {
            "detail": "ok",
            "user": user_data,
            "needs_grade": not bool(user_data.get("grade")),
            "is_new_user": created,
        }
        payload.update(_issue_miniapp_tokens(user, session_id, db=db))
        return JSONResponse(payload)

    @router.post("/api/auth/miniapp/refresh")
    async def miniapp_refresh(body: MiniappRefreshIn) -> JSONResponse:
        """刷新小程序访问令牌（校验 refresh 签名/过期 + 服务端会话 + 轮换检测）。"""
        from cangqing_product.runtime.services.auth import (
            _active_user,
            session_active,
            verify_refresh_token,
        )
        from cangqing_product.runtime.storage.db import Database

        token_user = verify_refresh_token(body.refresh_token)
        if token_user is None:
            return JSONResponse(
                {"detail": "登录状态已失效，请重新登录", "code": "unauthorized"},
                status_code=401,
            )
        if token_user.session_id and not session_active(
            token_user.session_id, token_user.username, token_user.tenant_id,
        ):
            return JSONResponse(
                {"detail": "登录状态已失效，请重新登录", "code": "unauthorized"},
                status_code=401,
            )
        db = Database(tenant_id=token_user.tenant_id)
        if token_user.session_id:
            try:
                rows = db.query(
                    "SELECT refresh_token_hash FROM auth_session "
                    "WHERE id = ? AND tenant_id = ? AND username = ?",
                    (token_user.session_id, token_user.tenant_id, token_user.username),
                )
                if rows and str(rows[0][0] or ""):
                    if str(rows[0][0]) != _token_hash(body.refresh_token):
                        return JSONResponse(
                            {
                                "detail": "登录状态已失效，请重新登录",
                                "code": "refresh_reused",
                            },
                            status_code=401,
                        )
            except Exception:  # noqa: BLE001 - 074 尚未迁移时兼容
                pass
        user = _active_user(token_user.username, token_user.tenant_id)
        if user is None:
            return JSONResponse(
                {"detail": "登录状态已失效，请重新登录", "code": "unauthorized"},
                status_code=401,
            )
        row = _load_account_row(db, user.username)
        user_data = _user_payload(db, row) if row else {
            "username": user.username, "display_name": user.display_name,
            "role": user.role, "tenant_id": user.tenant_id, "user_id": user.user_id,
        }
        payload: dict[str, Any] = {"detail": "ok", "user": user_data}
        payload.update(_issue_miniapp_tokens(user, token_user.session_id, db=db))
        return JSONResponse(payload)

    # ------------------------------------------------ B1 账号安全与注销
    @router.post("/api/auth/password/login")
    async def password_login(body: PasswordLoginIn, request: Request) -> JSONResponse:
        from cangqing_product.runtime.services.auth import verify_password
        from cangqing_product.runtime.storage.db import Database

        try:
            phone = _normalize_phone(body.phone)
        except ValueError:
            phone = str(body.phone or "").strip()
        db = Database(tenant_id=consumer_tenant())
        row = _find_user_by_phone_or_username(db, db.tenant_id, phone)
        if (
            row is None
            or not int(row.get("password_usable") or 0)
            or not verify_password(body.password, str(row.get("password_hash") or ""))
        ):
            return JSONResponse(
                {"detail": "手机号或密码错误", "code": "phone_or_password_invalid"},
                status_code=401,
            )
        if str(row.get("status") or "active") != "active":
            return JSONResponse(
                {"detail": "该账号已被停用，请联系管理员", "code": "account_disabled"},
                status_code=403,
            )
        return _create_session_response(
            request, row, "login", client_type=body.client, db=db, source="password",
        )

    @router.post("/api/auth/password/reset")
    async def password_reset(body: PasswordResetIn, request: Request) -> JSONResponse:
        from cangqing_product.runtime.services.auth import hash_password, revoke_user_sessions
        from cangqing_product.runtime.storage.db import Database

        try:
            phone = _normalize_phone(body.phone)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        db = Database(tenant_id=consumer_tenant())
        error = _consume_otp(db, phone, "reset_password", body.code)
        if error:
            return JSONResponse({"detail": error, "code": "code_invalid"}, status_code=400)
        row = _find_account_by_mobile(db, phone)
        if row is None:
            # 不泄露账号是否存在
            return JSONResponse(
                {"detail": "手机号或验证码不正确", "code": "phone_or_code_invalid"},
                status_code=400,
            )
        now = _iso(_utcnow())
        db.execute(
            "UPDATE auth_user SET password_hash = ?, password_usable = 1, updated_at = ? "
            "WHERE tenant_id = ? AND username = ?",
            (hash_password(body.new_password), now, db.tenant_id, row["username"]),
        )
        revoke_user_sessions(
            tenant_id=db.tenant_id, username=str(row["username"]),
            revoked_by=str(row["username"]), reason="password_reset",
        )
        _record_event(
            str(row["username"]), "auth_password_reset", db.tenant_id,
            {"phone": _mask_phone(phone)},
        )
        return JSONResponse({"detail": "密码已重置，请重新登录"})

    @router.post("/api/auth/reauth/send-code")
    async def reauth_send_code(request: Request) -> JSONResponse:
        db, _tenant, _actor, row = _authed(request)
        phone = str(row.get("mobile") or "")
        if not PHONE_RE.fullmatch(phone):
            return JSONResponse(
                {"detail": "当前账号尚未绑定手机号，无法发送验证码", "code": "phone_not_bound"},
                status_code=400,
            )
        payload, error = _send_otp(db, phone, "reauth")
        if error is not None:
            return error
        _record_event(
            str(row["username"]), "auth_reauth_code_send", db.tenant_id,
            {"phone": _mask_phone(phone)},
        )
        return JSONResponse(payload or {})

    @router.post("/api/auth/reauth/verify")
    async def reauth_verify(body: ReauthVerifyIn, request: Request) -> JSONResponse:
        from cangqing_product.runtime.services.auth import verify_password

        db, _tenant, _actor, row = _authed(request)
        code = str(body.code or "").strip()
        password = str(body.password or "")
        if not code and not password:
            return JSONResponse(
                {"detail": "请提供验证码或密码完成二次验证", "code": "reauth_invalid"},
                status_code=400,
            )
        if code:
            phone = str(row.get("mobile") or "")
            if not PHONE_RE.fullmatch(phone):
                return JSONResponse(
                    {"detail": "当前账号尚未绑定手机号", "code": "phone_not_bound"},
                    status_code=400,
                )
            error = _consume_otp(db, phone, "reauth", code)
            if error:
                return JSONResponse(
                    {"detail": error, "code": "reauth_invalid"}, status_code=400,
                )
        else:
            if not int(row.get("password_usable") or 0) or not verify_password(
                password, str(row.get("password_hash") or ""),
            ):
                return JSONResponse(
                    {"detail": "密码不正确", "code": "reauth_invalid"}, status_code=400,
                )
        try:
            token = _issue_reauth(db, row, session_id=_session_id(request))
        except Exception:  # noqa: BLE001 - 074 未迁移
            return JSONResponse(
                {"detail": "二次验证存储不可用，请确认已执行 migration 074"},
                status_code=503,
            )
        _record_event(
            str(row["username"]), "auth_reauth_ok", db.tenant_id,
            {"method": "phone_code" if code else "password"},
        )
        return JSONResponse({
            "detail": "ok", "reauth_token": token, "expires_in": _reauth_ttl(),
        })

    @router.post("/api/auth/password/set")
    async def password_set(body: PasswordSetIn, request: Request) -> JSONResponse:
        from cangqing_product.runtime.services.auth import hash_password, revoke_other_sessions

        db, _tenant, actor, row = _authed(request)
        if not _verify_reauth_token(db, row, body.reauth_token):
            return _reauth_error()
        _consume_reauth(db, body.reauth_token)
        now = _iso(_utcnow())
        db.execute(
            "UPDATE auth_user SET password_hash = ?, password_usable = 1, updated_at = ? "
            "WHERE tenant_id = ? AND username = ?",
            (hash_password(body.password), now, db.tenant_id, row["username"]),
        )
        revoke_other_sessions(
            tenant_id=db.tenant_id, username=str(row["username"]),
            keep_jti=_session_id(request) or None, revoked_by=actor,
            reason="password_change",
        )
        _record_event(
            str(row["username"]), "auth_password_set", db.tenant_id,
            {"phone": _mask_phone(str(row.get("mobile") or ""))},
        )
        return JSONResponse({"detail": "密码已更新"})

    @router.get("/api/auth/identities")
    async def identities(request: Request) -> JSONResponse:
        db, _tenant, _actor, row = _authed(request)
        binds = _wechat_bind_rows(db, str(row.get("user_id") or ""))
        can_unbind = bool(str(row.get("mobile") or ""))
        return JSONResponse({
            "items": [_identity_item(bind, can_unbind=can_unbind) for bind in binds],
        })

    @router.delete("/api/auth/identities/{identity_id}")
    async def unbind_identity(
        identity_id: str, request: Request, body: ReauthTokenIn | None = Body(default=None),
    ) -> JSONResponse:
        db, _tenant, actor, row = _authed(request)
        token = (body.reauth_token if body else None) or request.headers.get("x-reauth-token") or ""
        if not _verify_reauth_token(db, row, token):
            return _reauth_error()
        binds = _wechat_bind_rows(db, str(row.get("user_id") or ""))
        target = next(
            (bind for bind in binds if _wechat_identity_id(str(bind.get("openid") or "")) == identity_id),
            None,
        )
        if target is None:
            return JSONResponse({"detail": "绑定记录不存在"}, status_code=404)
        if not str(row.get("mobile") or ""):
            return JSONResponse(
                {
                    "detail": "该微信是当前唯一登录方式，请先绑定手机号再解绑",
                    "code": "last_login_method",
                },
                status_code=400,
            )
        _consume_reauth(db, token)
        db.execute(
            "DELETE FROM wechat_bind WHERE tenant_id = ? AND openid = ? AND user_id = ?",
            (db.tenant_id, str(target.get("openid") or ""), str(row.get("user_id") or "")),
        )
        _record_event(
            str(row["username"]), "auth_wechat_unbind", db.tenant_id,
            {"identity_id": identity_id},
        )
        return JSONResponse({"detail": "已解绑"})

    @router.post("/api/auth/phone/change")
    async def phone_change(body: PhoneChangeIn, request: Request) -> JSONResponse:
        from cangqing_product.runtime.services.auth import revoke_other_sessions

        db, _tenant, actor, row = _authed(request)
        try:
            new_phone = _normalize_phone(body.new_phone)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        if not _verify_reauth_token(db, row, body.reauth_token):
            return _reauth_error()
        error = _consume_otp(db, new_phone, "change_phone_new", body.code)
        if error:
            return JSONResponse({"detail": error, "code": "code_invalid"}, status_code=400)
        # 冲突检查：新手机号不能已被其他账号占用（mobile 或 username）
        try:
            conflict = db.query(
                "SELECT username FROM auth_user WHERE tenant_id = ? AND username <> ? "
                "AND (mobile = ? OR username = ?) LIMIT 1",
                (db.tenant_id, row["username"], new_phone, new_phone),
            )
        except Exception:  # noqa: BLE001
            conflict = []
        if conflict:
            return JSONResponse(
                {"detail": "该手机号已被其他账号绑定", "code": "phone_conflict"},
                status_code=409,
            )
        _consume_reauth(db, body.reauth_token)
        old_username = str(row["username"])
        old_mobile = str(row.get("mobile") or "")
        now = _iso(_utcnow())
        try:
            # username 保持不可变（会话/票据/审计以 username 关联）；手机号凭证以 mobile 为准，
            # 旧手机号因账号 mobile 非空而无法再匹配登录。
            db.execute(
                "UPDATE auth_user SET mobile = ?, phone_verified_at = ?, updated_at = ? "
                "WHERE tenant_id = ? AND username = ?",
                (new_phone, now, now, db.tenant_id, old_username),
            )
        except Exception as exc:  # noqa: BLE001
            if "UNIQUE" in str(exc).upper() or "duplicate" in str(exc).lower():
                return JSONResponse(
                    {"detail": "该手机号已被其他账号绑定", "code": "phone_conflict"},
                    status_code=409,
                )
            logger.exception("换绑手机号写入失败")
            return JSONResponse({"detail": "换绑失败，请稍后重试"}, status_code=503)
        revoke_other_sessions(
            tenant_id=db.tenant_id, username=old_username,
            keep_jti=_session_id(request) or None, revoked_by=actor,
            reason="phone_change",
        )
        _record_event(
            actor, "auth_phone_change", db.tenant_id,
            {"old_phone": _mask_phone(old_mobile), "new_phone": _mask_phone(new_phone)},
        )
        return JSONResponse({
            "detail": "手机号已更换，其他设备已下线",
            "masked_phone": _mask_phone(new_phone),
        })

    def _perform_delete_request(
        request: Request, body: DeleteRequestIn, action: str,
    ) -> JSONResponse:
        from cangqing_product.runtime.services.auth import (
            SESSION_COOKIE,
            revoke_user_sessions,
        )

        db, _tenant, actor, row = _authed(request)
        # 已在冷静期：幂等返回当前状态
        if row.get("deletion_requested_at") and row.get("deletion_effective_at"):
            return JSONResponse({
                "detail": "注销申请已提交，冷静期中",
                "deletion_requested_at": str(row.get("deletion_requested_at")),
                "deletion_effective_at": str(row.get("deletion_effective_at")),
                "cooling_off_days": _deletion_cooling_days(),
                "status": "pending_deletion",
            })
        if not _verify_reauth_token(db, row, body.reauth_token):
            return _reauth_error()
        _consume_reauth(db, body.reauth_token)
        now_dt = _utcnow()
        now = _iso(now_dt)
        days = _deletion_cooling_days()
        effective = _iso(now_dt + timedelta(days=days))
        db.execute(
            "UPDATE auth_user SET deletion_requested_at = ?, deletion_effective_at = ?, "
            "updated_at = ? WHERE tenant_id = ? AND username = ?",
            (now, effective, now, db.tenant_id, row["username"]),
        )
        revoke_user_sessions(
            tenant_id=db.tenant_id, username=str(row["username"]),
            revoked_by=actor, reason="account_delete_request",
        )
        _record_event(
            str(row["username"]), action, db.tenant_id,
            {"cooling_off_days": days, "reason": str(body.reason or "")[:120]},
        )
        response = JSONResponse({
            "detail": "已提交注销申请，冷静期内可重新登录撤销",
            "deletion_requested_at": now,
            "deletion_effective_at": effective,
            "cooling_off_days": days,
            "status": "pending_deletion",
        })
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    @router.post("/api/auth/account/delete/request")
    async def account_delete_request(body: DeleteRequestIn, request: Request) -> JSONResponse:
        return _perform_delete_request(request, body, "auth_account_delete_request")

    @router.post("/api/auth/account/delete/confirm")
    async def account_delete_confirm(request: Request) -> JSONResponse:
        """注销期满完成入口：冷静期未到拒绝；期满清理依赖 B5-1 保持关闭，不伪造完成。"""
        db, _tenant, _actor, row = _authed(request)
        requested = str(row.get("deletion_requested_at") or "")
        effective_raw = str(row.get("deletion_effective_at") or "")
        if row.get("deleted_at") or not requested or not effective_raw:
            return JSONResponse(
                {"detail": "当前没有待完成的注销申请", "code": "no_deletion_request"},
                status_code=400,
            )
        try:
            effective_dt = datetime.fromisoformat(effective_raw.replace("Z", "+00:00"))
            if effective_dt.tzinfo is None:
                effective_dt = effective_dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return JSONResponse(
                {"detail": "注销状态异常，请联系支持", "code": "deletion_state_invalid"},
                status_code=400,
            )
        now_dt = _utcnow()
        if now_dt < effective_dt:
            remaining = max(0, int((effective_dt - now_dt).total_seconds()))
            return JSONResponse(
                {
                    "detail": "注销冷静期尚未结束，期满前不可完成注销",
                    "code": "deletion_cooling_off",
                    "status": "pending_deletion",
                    "deletion_effective_at": effective_raw,
                    "remaining_seconds": remaining,
                },
                status_code=409,
            )
        # 期满清理：停用并匿名化账号/释放手机号/解绑微信/清理消费端个人数据/
        # 计费账户 closed 保留财务关联；Core 数据保持不变（T-14）。
        from cangqing_product.billing_commerce import complete_account_deletion

        cleaned = complete_account_deletion(db, row, actor=str(_actor or "system:deletion"))
        _record_event(
            str(row.get("username") or _actor), "auth_account_delete_completed", db.tenant_id,
            {"cleaned": cleaned},
        )
        from cangqing_product.runtime.services.auth import SESSION_COOKIE

        response = JSONResponse({
            "detail": "账号注销已完成，财务与审计记录按伪名保留",
            "code": "account_deletion_completed",
            "status": "deleted",
            "deletion_effective_at": effective_raw,
            "cleaned": cleaned,
        })
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    @router.post("/api/auth/account/delete/withdraw")
    async def account_delete_withdraw(request: Request) -> JSONResponse:
        db, _tenant, actor, row = _authed(request)
        if not row.get("deletion_requested_at"):
            return JSONResponse(
                {"detail": "当前没有待撤销的注销申请", "code": "no_deletion_request"},
                status_code=400,
            )
        now = _iso(_utcnow())
        db.execute(
            "UPDATE auth_user SET deletion_requested_at = NULL, deletion_effective_at = NULL, "
            "updated_at = ? WHERE tenant_id = ? AND username = ?",
            (now, db.tenant_id, row["username"]),
        )
        _record_event(
            str(row["username"]), "auth_account_delete_withdraw", db.tenant_id, {"actor": actor},
        )
        return JSONResponse({"detail": "已撤销注销申请", "status": "active"})

    # ------------------------------------------------ 小程序账号安全
    @router.post("/api/auth/miniapp/logout")
    async def miniapp_logout(request: Request) -> JSONResponse:
        from cangqing_product.runtime.services.auth import revoke_session, revoke_user_sessions

        db, _tenant, actor, row = _authed(request)
        session_id = _session_id(request)
        if session_id:
            revoked = revoke_session(
                session_id, tenant_id=db.tenant_id, username=str(row["username"]),
                revoked_by=actor, reason="logout",
            )
            count = 1 if revoked else 0
        else:
            count = revoke_user_sessions(
                tenant_id=db.tenant_id, username=str(row["username"]),
                revoked_by=actor, reason="logout",
            )
        _record_event(
            str(row["username"]), "logout", db.tenant_id,
            {"source": "miniapp", "revoked": count},
        )
        return JSONResponse({"detail": "ok", "revoked": count})

    @router.post("/api/auth/miniapp/bind")
    async def miniapp_bind(body: MiniappBindIn, request: Request) -> JSONResponse:
        db, _tenant, _actor, row = _authed(request)
        app_id, app_secret = _miniapp_creds()
        if app_id and app_secret:
            if not body.code:
                return JSONResponse(
                    {"detail": "请先完成微信授权", "code": "wechat_code_rejected"},
                    status_code=400,
                )
            try:
                openid, unionid = await _miniapp_openid_from_code(body.code)
            except (httpx.HTTPError, ValueError) as exc:
                return JSONResponse({"detail": f"微信绑定失败：{exc}"}, status_code=400)
        else:
            phone = str(row.get("mobile") or "")
            if not PHONE_RE.fullmatch(phone):
                return JSONResponse(
                    {"detail": "当前账号尚未绑定手机号，无法完成微信绑定", "code": "phone_not_bound"},
                    status_code=400,
                )
            openid = f"dev:{phone}"
            unionid = ""
        bind_key = f"mp:{openid}"
        binds = db.query(
            "SELECT user_id, username FROM wechat_bind WHERE openid = ? LIMIT 1",
            (bind_key,),
        )
        if binds and str(binds[0][0] or "") not in ("", str(row.get("user_id") or "")):
            return JSONResponse(
                {
                    "detail": "该微信已绑定其他账号，请先解绑或使用原账号登录",
                    "code": "wechat_identity_conflict",
                },
                status_code=409,
            )
        try:
            db.execute(
                "INSERT INTO wechat_bind (tenant_id, openid, unionid, user_id, username, "
                "nickname, avatar_url, bound_at) VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(openid) DO UPDATE SET unionid = excluded.unionid, "
                "nickname = excluded.nickname, avatar_url = excluded.avatar_url, "
                "bound_at = excluded.bound_at",
                (
                    db.tenant_id, bind_key, unionid, row.get("user_id") or "",
                    str(row["username"]), str(body.nickname or ""),
                    str(body.avatar_url or "")[:512], _iso(_utcnow()),
                ),
            )
        except Exception:  # noqa: BLE001 - 073 之前无 avatar_url 列
            db.execute(
                "INSERT INTO wechat_bind (tenant_id, openid, unionid, user_id, username, "
                "nickname, bound_at) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(openid) DO UPDATE SET unionid = excluded.unionid, "
                "nickname = excluded.nickname, bound_at = excluded.bound_at",
                (
                    db.tenant_id, bind_key, unionid, row.get("user_id") or "",
                    str(row["username"]), str(body.nickname or ""), _iso(_utcnow()),
                ),
            )
        _record_event(str(row["username"]), "auth_wechat_bind", db.tenant_id, {"provider": "miniapp"})
        bind = {
            "openid": bind_key, "nickname": str(body.nickname or ""),
            "avatar_url": str(body.avatar_url or ""), "bound_at": _iso(_utcnow()),
        }
        return JSONResponse({
            "detail": "已绑定当前微信",
            "identity": _identity_item(bind, can_unbind=bool(str(row.get("mobile") or ""))),
        })

    @router.post("/api/auth/miniapp/phone/complete")
    async def miniapp_phone_complete(
        body: MiniappPhoneCompleteIn, request: Request,
    ) -> JSONResponse:
        from cangqing_product.runtime.storage.db import Database
        from cangqing_product.runtime.storage.org import new_user_id

        try:
            phone = _normalize_phone(body.phone)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        db = Database(tenant_id=consumer_tenant())
        try:
            ticket = _get_verification(db, body.login_ticket, "wechat_miniapp_login_bind")
        except Exception:  # noqa: BLE001 - 074 未迁移
            return JSONResponse(
                {"detail": "登录票据存储不可用，请确认已执行 migration 074"},
                status_code=503,
            )
        if ticket is None:
            return JSONResponse(
                {"detail": "登录票据已失效，请重新发起微信登录", "code": "login_ticket_invalid"},
                status_code=400,
            )
        error = _consume_otp(db, phone, body.purpose, body.code)
        if error:
            return JSONResponse({"detail": error, "code": "code_invalid"}, status_code=400)
        payload = ticket.get("payload") or {}
        openid = str(payload.get("openid") or "")
        unionid = str(payload.get("unionid") or "")
        if not openid:
            return JSONResponse({"detail": "登录票据信息不完整，请重新发起"}, status_code=400)
        row = _find_user_by_phone_or_username(db, db.tenant_id, phone)
        created = False
        now = _iso(_utcnow())
        if row is None:
            username = phone
            user_id = new_user_id()
            display_name = str(payload.get("nickname") or "").strip() or f"用户{phone[-4:]}"
            try:
                db.execute(
                    "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
                    "created_at, updated_at, user_id, display_name, email, mobile, title, source, "
                    "phone_verified_at, password_usable) "
                    "VALUES (?,?,?, 'member', 'active', ?,?,?,?, '', ?, '', 'wechat_miniapp', ?, 0)",
                    (
                        db.tenant_id, username, secrets.token_urlsafe(32),
                        now, now, user_id, display_name, phone, now,
                    ),
                )
                created = True
            except Exception as exc:  # noqa: BLE001
                if "UNIQUE" in str(exc).upper() or "duplicate" in str(exc).lower():
                    row = _find_user_by_phone_or_username(db, db.tenant_id, username)
                if row is None:
                    return JSONResponse({"detail": "创建账号失败，请稍后重试"}, status_code=503)
            if row is None:
                row = _load_account_row(db, username)
        if row is None:
            return JSONResponse({"detail": "账号读取失败，请稍后重试"}, status_code=503)
        if created and row is not None:
            from cangqing_product.billing_commerce import apply_register_grant

            apply_register_grant(db, str(row.get("user_id") or ""), tenant_id=db.tenant_id)
        if str(row.get("status") or "active") != "active":
            return JSONResponse({"detail": "该账号已被停用，请联系管理员"}, status_code=403)
        bind_key = f"mp:{openid}"
        binds = db.query(
            "SELECT user_id FROM wechat_bind WHERE openid = ? LIMIT 1", (bind_key,),
        )
        if binds and str(binds[0][0] or "") not in ("", str(row.get("user_id") or "")):
            return JSONResponse(
                {
                    "detail": "该微信已绑定其他账号，请先解绑或使用原账号登录",
                    "code": "wechat_identity_conflict",
                },
                status_code=409,
            )
        db.execute(
            "UPDATE auth_user SET phone_verified_at = COALESCE(phone_verified_at, ?), "
            "updated_at = ? WHERE tenant_id = ? AND username = ?",
            (now, now, db.tenant_id, row["username"]),
        )
        row["phone_verified_at"] = row.get("phone_verified_at") or now
        try:
            db.execute(
                "INSERT INTO wechat_bind (tenant_id, openid, unionid, user_id, username, "
                "nickname, avatar_url, bound_at) VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(openid) DO UPDATE SET unionid = excluded.unionid, "
                "nickname = excluded.nickname, avatar_url = excluded.avatar_url, "
                "bound_at = excluded.bound_at",
                (
                    db.tenant_id, bind_key, unionid, row.get("user_id") or "",
                    str(row["username"]), str(payload.get("nickname") or ""),
                    str(payload.get("avatar_url") or "")[:512], now,
                ),
            )
        except Exception:  # noqa: BLE001
            db.execute(
                "INSERT INTO wechat_bind (tenant_id, openid, unionid, user_id, username, "
                "nickname, bound_at) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(openid) DO UPDATE SET unionid = excluded.unionid, "
                "nickname = excluded.nickname, bound_at = excluded.bound_at",
                (
                    db.tenant_id, bind_key, unionid, row.get("user_id") or "",
                    str(row["username"]), str(payload.get("nickname") or ""), now,
                ),
            )
        _consume_verification(db, str(ticket.get("token_hash") or ""))
        return _create_session_response(
            request, row, "login", client_type="miniapp", db=db,
            extra={"is_new_user": created}, source="wechat_miniapp_phone_complete",
        )

    @router.post("/api/auth/miniapp/phone/login")
    async def miniapp_phone_login(body: MiniappPhoneLoginIn, request: Request) -> JSONResponse:
        from cangqing_product.runtime.storage.db import Database

        try:
            phone = _normalize_phone(body.phone)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        db = Database(tenant_id=consumer_tenant())
        error = _consume_otp(db, phone, "login", body.code)
        if error:
            return JSONResponse({"detail": error, "code": "code_invalid"}, status_code=400)
        row = _find_user_by_phone_or_username(db, db.tenant_id, phone)
        if row is None:
            return JSONResponse(
                {"detail": "手机号或验证码不正确", "code": "phone_or_code_invalid"},
                status_code=400,
            )
        if str(row.get("status") or "active") != "active":
            return JSONResponse({"detail": "该账号已被停用，请联系管理员"}, status_code=403)
        return _create_session_response(
            request, row, "login", client_type="miniapp", db=db, source="miniapp_phone",
        )

    @router.post("/api/auth/miniapp/phone/register")
    async def miniapp_phone_register(body: MiniappPhoneRegisterIn, request: Request) -> JSONResponse:
        from cangqing_product.runtime.services.auth import hash_password
        from cangqing_product.runtime.storage.db import Database
        from cangqing_product.runtime.storage.org import new_user_id

        try:
            phone = _normalize_phone(body.phone)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        if body.grade and not grade_is_valid(body.grade):
            return JSONResponse({"detail": "请选择有效的年级"}, status_code=400)
        db = Database(tenant_id=consumer_tenant())
        if _find_user_by_phone_or_username(db, db.tenant_id, phone):
            return JSONResponse(
                {"detail": "该手机号已注册，请直接登录", "code": "phone_registered"},
                status_code=409,
            )
        error = _consume_otp(db, phone, "register", body.code)
        if error:
            return JSONResponse({"detail": error, "code": "code_invalid"}, status_code=400)
        now = _iso(_utcnow())
        user_id = new_user_id()
        display_name = str(body.display_name or "").strip() or f"用户{phone[-4:]}"
        try:
            db.execute(
                "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
                "created_at, updated_at, user_id, display_name, email, mobile, title, source, "
                "phone_verified_at, password_usable) "
                "VALUES (?,?,?, 'member', 'active', ?,?,?,?, '', ?, '', 'phone', ?, 0)",
                (
                    db.tenant_id, phone, hash_password(secrets.token_urlsafe(32)),
                    now, now, user_id, display_name, phone, now,
                ),
            )
            if body.grade:
                set_consumer_grade(db.tenant_id, user_id, body.grade, db=db)
            from cangqing_product.billing_commerce import apply_register_grant

            apply_register_grant(db, user_id, tenant_id=db.tenant_id)
        except Exception as exc:  # noqa: BLE001
            if "UNIQUE" in str(exc).upper() or "duplicate" in str(exc).lower():
                return JSONResponse(
                    {"detail": "该手机号已注册，请直接登录", "code": "phone_registered"},
                    status_code=409,
                )
            return JSONResponse({"detail": "注册失败，请稍后重试"}, status_code=503)
        row = _load_account_row(db, phone)
        if row is None:
            return JSONResponse({"detail": "账号读取失败，请稍后重试"}, status_code=503)
        return _create_session_response(
            request, row, "register", client_type="miniapp", db=db,
            extra={"is_new_user": True}, source="miniapp_phone",
        )

    @router.get("/api/auth/wechat/status")
    async def wechat_status() -> JSONResponse:
        """微信扫码登录可用性：凭据（AppID/Secret）齐备才可用。"""

        app_id = os.environ.get("CQ_WECHAT_WEB_APP_ID", "").strip()
        app_secret = os.environ.get("CQ_WECHAT_WEB_APP_SECRET", "").strip()
        return JSONResponse({
            "enabled": bool(app_id and app_secret),
            "app_id": app_id or "",
        })

    @router.get("/api/auth/wechat/providers")
    async def wechat_providers() -> JSONResponse:
        """启用的微信登录入口列表（不含 secret）。"""
        app_id = os.environ.get("CQ_WECHAT_WEB_APP_ID", "").strip()
        app_secret = os.environ.get("CQ_WECHAT_WEB_APP_SECRET", "").strip()
        enabled = bool(app_id and app_secret)
        items: list[dict[str, Any]] = [{
            "id": "wechat_web",
            "type": "web",
            "label": "微信扫码登录",
            "enabled": enabled,
            "app_id": app_id or "",
        }]
        mini_id = os.environ.get("CQ_WECHAT_MINIAPP_APP_ID", "").strip()
        mini_secret = os.environ.get("CQ_WECHAT_MINIAPP_APP_SECRET", "").strip()
        items.append({
            "id": "wechat_miniapp",
            "type": "miniapp",
            "label": "微信小程序登录",
            "enabled": bool(mini_id and mini_secret),
            "app_id": mini_id or "",
        })
        return JSONResponse({"items": items, "enabled": enabled})

    def _wechat_creds() -> tuple[str, str]:
        app_id = os.environ.get("CQ_WECHAT_WEB_APP_ID", "").strip()
        app_secret = os.environ.get("CQ_WECHAT_WEB_APP_SECRET", "").strip()
        if not (app_id and app_secret):
            raise ValueError("微信扫码登录暂未开通")
        return app_id, app_secret

    def _frontend_base(request: Request) -> str:
        raw = os.environ.get("CQ_CONSUMER_FRONTEND_URL", "").strip().rstrip("/")
        if raw:
            return raw
        # dev 前端 5176；生产由网关反代同源。
        return f"{request.url.scheme}://{request.url.netloc}".replace(":8101", ":5176")

    @router.get("/api/auth/wechat/login")
    async def wechat_login(request: Request) -> Response:
        """跳转微信开放平台扫码授权页（snsapi_login）。"""

        try:
            app_id, _ = _wechat_creds()
        except ValueError as exc:
            from fastapi import HTTPException

            raise HTTPException(status_code=503, detail=str(exc)) from exc
        state = secrets.token_urlsafe(24)
        redirect_uri = (
            os.environ.get("CQ_WECHAT_WEB_REDIRECT_URI", "").strip()
            or f"{request.url.scheme}://{request.url.netloc}/api/auth/wechat/callback"
        )
        response = RedirectResponse(
            WECHAT_QRCODE_URL
            + f"?appid={app_id}&redirect_uri={urllib.parse.quote(redirect_uri, safe='')}"
            + f"&response_type=code&scope=snsapi_login&state={state}#wechat_redirect",
            status_code=302,
        )
        response.set_cookie(
            WECHAT_STATE_COOKIE, state,
            max_age=600, httponly=True, samesite="lax", path="/api/auth/wechat",
        )
        return response

    def _load_user_row(db: Any, tenant: str, username: str) -> dict[str, Any] | None:
        rows = db.query(
            "SELECT username, role, tenant_id, user_id, display_name, status "
            "FROM auth_user WHERE tenant_id = ? AND username = ? LIMIT 1",
            (tenant, username),
        )
        if not rows:
            return None
        return dict(zip(
            ("username", "role", "tenant_id", "user_id", "display_name", "status"), rows[0],
        ))

    @router.get("/api/auth/wechat/callback")
    async def wechat_callback(request: Request) -> Response:
        """微信回调：code 换 openid → 已绑定直接登录；未绑定自动建号并绑定。"""
        from fastapi import HTTPException

        from cangqing_product.runtime.services.auth import hash_password, record_auth_event
        from cangqing_product.runtime.storage.db import Database
        from cangqing_product.runtime.storage.org import new_user_id

        frontend = _frontend_base(request)

        def _fail(reason: str, message: str) -> RedirectResponse:
            return RedirectResponse(
                f"{frontend}/#/login?sso_error=1&sso_message={urllib.parse.quote(message)}",
                status_code=302,
            )

        state_cookie = request.cookies.get(WECHAT_STATE_COOKIE) or ""
        state_param = request.query_params.get("state") or ""
        code = request.query_params.get("code") or ""
        if not state_cookie or state_cookie != state_param:
            return _fail("state", "微信登录状态校验失败，请重试")
        if not code:
            return _fail("code", "微信未返回授权码，请重试")
        try:
            app_id, app_secret = _wechat_creds()
        except ValueError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                token_resp = await client.get(
                    WECHAT_TOKEN_URL,
                    params={
                        "appid": app_id, "secret": app_secret,
                        "code": code, "grant_type": "authorization_code",
                    },
                )
                token_data = token_resp.json()
            openid = str(token_data.get("openid") or "")
            unionid = str(token_data.get("unionid") or "")
            if not openid:
                return _fail("token", "微信授权失败，请重试")
            nickname = ""
            if token_data.get("access_token"):
                async with httpx.AsyncClient(timeout=10) as client:
                    info_resp = await client.get(
                        WECHAT_USERINFO_URL,
                        params={
                            "access_token": token_data["access_token"],
                            "openid": openid, "lang": "zh_CN",
                        },
                    )
                    try:
                        info = info_resp.json()
                        nickname = str(info.get("nickname") or "")
                    except ValueError:
                        nickname = ""
        except httpx.HTTPError:
            return _fail("network", "微信服务连接失败，请重试")

        tenant = consumer_tenant()
        db = Database(tenant_id=tenant)
        try:
            binds = db.query(
                "SELECT user_id, username FROM wechat_bind WHERE openid = ? LIMIT 1",
                (openid,),
            )
        except Exception:  # noqa: BLE001 - 表未迁移
            return _fail("storage", "微信登录存储不可用，请确认已执行 migration 071")
        row: dict[str, Any] | None = None
        if binds:
            row = _load_user_row(db, db.tenant_id, str(binds[0][1]))
        if row is None:
            # 未绑定：自动建号（username=wx_<openid 12 位>），绑定记录随建号写入。
            username = f"wx_{openid[:12]}"
            existing = db.query(
                "SELECT username, role, tenant_id, user_id, display_name, status "
                "FROM auth_user WHERE tenant_id = ? AND username = ? LIMIT 1",
                (db.tenant_id, username),
            )
            row = (
                dict(zip(
                    ("username", "role", "tenant_id", "user_id", "display_name", "status"),
                    existing[0],
                ))
                if existing else None
            )
            if row is None:
                user_id = new_user_id()
                now = _iso(_utcnow())
                display_name = nickname or "微信用户"
                db.execute(
                    "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
                    "created_at, updated_at, user_id, display_name, email, mobile, title, source) "
                    "VALUES (?,?,?, 'member', 'active', ?,?,?,?,?, '', ?, '', 'wechat')",
                    (
                        db.tenant_id, username,
                        hash_password(secrets.token_urlsafe(32)), now, now,
                        user_id, display_name, "",
                    ),
                )
                row = {
                    "username": username, "role": "member", "tenant_id": db.tenant_id,
                    "user_id": user_id, "display_name": display_name, "status": "active",
                }
                from cangqing_product.billing_commerce import apply_register_grant

                apply_register_grant(db, user_id, tenant_id=db.tenant_id)
            db.execute(
                "INSERT INTO wechat_bind (tenant_id, openid, unionid, user_id, username, "
                "nickname, bound_at) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(openid) DO UPDATE SET unionid = excluded.unionid, "
                "user_id = excluded.user_id, username = excluded.username, "
                "nickname = excluded.nickname, bound_at = excluded.bound_at",
                (
                    db.tenant_id, openid, unionid, row["user_id"], row["username"],
                    nickname, _iso(_utcnow()),
                ),
            )
        if str(row.get("status") or "active") != "active":
            return _fail("disabled", "该账号已被停用，请联系管理员")
        record_auth_event(
            str(row["username"]), "login", tenant_id=db.tenant_id,
            detail={"source": "wechat"},
        )
        from cangqing_product.runtime.services.auth import (
            ConsoleUser,
            create_session,
            record_auth_event,
            set_session_cookie,
        )

        user = ConsoleUser(
            username=str(row["username"]),
            role=str(row.get("role") or "member"),
            tenant_id=str(row.get("tenant_id") or "default"),
            user_id=str(row.get("user_id") or ""),
            display_name=str(row.get("display_name") or row["username"]),
        )
        source_key = request.client.host if request.client else "unknown"
        session_id = create_session(
            user, source_key=source_key,
            user_agent=request.headers.get("user-agent", ""),
            device_key=request.headers.get("x-device-key", ""),
        )
        response = RedirectResponse(f"{frontend}/#/login?wechat=ok", status_code=302)
        set_session_cookie(response, user, session_id)
        response.delete_cookie(WECHAT_STATE_COOKIE, path="/api/auth/wechat")
        return response

    return router
