"""控制台认证与角色（P0-3）。

设计取舍（M1 私有化单租户）：
- 不引入第三方 IdP；用户来自环境变量 ``CQ_AUTH_USERS``（JSON），支持
  ``password``（简单场景）或 ``pbkdf2_sha256$...`` 哈希（推荐，见 CLI）。
- 会话 = HMAC-SHA256 签名的 HttpOnly Cookie（默认 8h），密钥 ``CQ_SECRET_KEY``
  （缺省回退 ``CQ_MASTER_KEY``；生产 ``CQ_STRICT_SECRETS=1`` 时强制要求）。
- 角色：``admin``（管理员工/渠道）与 ``member``（对话、检索、只读）。
- ``CQ_AUTH_ENABLED`` 默认 0（保持既有测试/本地开发兼容）；生产 compose 设为 1。
- 网关是唯一对外入口；代理时写入 ``X-CQ-User`` / ``X-CQ-Role`` 供后端管理操作
  留痕；后端可用 ``CQ_REQUIRE_PROXY_AUTH=1`` 拒绝绕过网关的管理请求。

密码哈希生成：
    python -m cangqing_product.runtime.services.auth hash-password '<password>'
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import warnings
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address, ip_network
from typing import Any

from fastapi import Request, Response

SESSION_COOKIE = "cq_session"
ROLE_ADMIN = "admin"
ROLE_MEMBER = "member"
DEFAULT_TTL_SECONDS = 8 * 3600
PBKDF2_ITERATIONS = 210_000
DEFAULT_LOGIN_MAX_FAILURES = 8
DEFAULT_LOGIN_SOURCE_MAX_FAILURES = 30
DEFAULT_LOGIN_RATE_WINDOW_SECONDS = 300
DEFAULT_ACCOUNT_LOCK_SECONDS = 900
DEFAULT_SESSION_TOUCH_SECONDS = 60
SESSION_RETENTION_DAYS = 7

_RUNTIME_SECRET: bytes | None = None


@dataclass(frozen=True)
class ConsoleUser:
    username: str
    role: str = ROLE_MEMBER
    tenant_id: str = "default"
    session_id: str | None = None
    user_id: str = ""
    display_name: str = ""
    department_id: str = ""
    department_name: str = ""
    departments: tuple[dict[str, Any], ...] = ()
    permissions: tuple[str, ...] = ()
    roles: tuple[dict[str, Any], ...] = ()
    managed_departments: tuple[dict[str, Any], ...] = ()

    @property
    def can_manage(self) -> bool:
        return (
            self.role == ROLE_ADMIN
            or "admin.access" in self.permissions
            or "system.manage" in self.permissions
        )

    def public(self) -> dict[str, Any]:
        return {
            "username": self.username, "role": self.role,
            "tenant_id": self.tenant_id, "can_manage": self.can_manage,
            "user_id": self.user_id or self.username,
            "display_name": self.display_name or self.username,
            "department_id": self.department_id,
            "department_name": self.department_name,
            "departments": list(self.departments),
            "permissions": list(self.permissions),
            "roles": list(self.roles),
            "managed_departments": list(self.managed_departments),
        }


# ------------------------------------------------------------------ env bits
def _truthy(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def auth_enabled() -> bool:
    return _truthy("CQ_AUTH_ENABLED", False)


def strict_secrets() -> bool:
    return _truthy("CQ_STRICT_SECRETS", False)


def allow_dev_defaults() -> bool:
    """是否允许在认证开启时使用开发默认账号 admin/admin。

    仅供本地开发/测试显式开启；严格模式默认拒绝，避免部署时漏配
    ``CQ_AUTH_USERS`` 而留下默认口令。
    """
    return _truthy("CQ_ALLOW_DEV_DEFAULTS", False)


def require_proxy_auth() -> bool:
    """是否启用后端身份/ACL 闸门。

    ``CQ_REQUIRE_PROXY_AUTH`` 是显式开关；控制台登录或信任网关注入身份时也必须
    启用，否则只打开 ``CQ_AUTH_ENABLED`` 的本地/四进程部署会错误绕过项目 ACL。
    """
    return (
        _truthy("CQ_REQUIRE_PROXY_AUTH", False)
        or auth_enabled()
        or _truthy("CQ_TRUST_GATEWAY_HEADERS", False)
    )


def _secret() -> bytes:
    global _RUNTIME_SECRET
    raw = os.environ.get("CQ_SECRET_KEY") or os.environ.get("CQ_MASTER_KEY")
    if raw:
        return raw.encode("utf-8")
    if strict_secrets():
        raise RuntimeError("CQ_SECRET_KEY（或 CQ_MASTER_KEY）未设置：严格模式禁止启动")
    if _RUNTIME_SECRET is None:
        _RUNTIME_SECRET = secrets.token_bytes(32)
        warnings.warn(
            "未设置 CQ_SECRET_KEY/CQ_MASTER_KEY，控制台会话使用进程内临时密钥"
            "（重启即失效；生产必须设置）",
            stacklevel=2,
        )
    return _RUNTIME_SECRET


# ------------------------------------------------------------------ password
def hash_password(password: str, iterations: int = PBKDF2_ITERATIONS) -> str:
    """生成可放入 CQ_AUTH_USERS 的密码哈希。"""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("ascii"), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${base64.b64encode(digest).decode('ascii')}"


def verify_password(password: str, stored: str) -> bool:
    if not stored:
        return False
    if stored.startswith("pbkdf2_sha256$"):
        try:
            _, iterations_s, salt, digest_s = stored.split("$", 3)
            digest = hashlib.pbkdf2_hmac(
                "sha256",
                password.encode("utf-8"),
                salt.encode("ascii"),
                int(iterations_s),
            )
            return hmac.compare_digest(base64.b64encode(digest).decode("ascii"), digest_s)
        except (ValueError, TypeError, binascii.Error):
            return False
    return hmac.compare_digest(password, stored)


def _load_users() -> dict[str, dict[str, Any]]:
    raw = os.environ.get("CQ_AUTH_USERS")
    if raw is not None and raw.strip():
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            raise RuntimeError(f"CQ_AUTH_USERS 不是合法 JSON: {e}") from e
        if not isinstance(data, dict):
            raise RuntimeError("CQ_AUTH_USERS 顶层必须是对象")
        users: dict[str, dict[str, Any]] = {}
        for username, item in data.items():
            if not isinstance(item, dict):
                raise RuntimeError(f"CQ_AUTH_USERS[{username}] 必须是对象")
            role = str(item.get("role") or ROLE_MEMBER)
            if role not in (ROLE_ADMIN, ROLE_MEMBER):
                raise RuntimeError(f"CQ_AUTH_USERS[{username}] 未知角色: {role}")
            users[str(username)] = {**item, "role": role}
        # 显式 {} 表示不使用静态账号，允许完全由数据库用户目录认证。
        return users
    # 开发默认账号（仅 auth 开启时警告提示替换）
    if auth_enabled() and strict_secrets() and not allow_dev_defaults():
        raise RuntimeError(
            "CQ_AUTH_USERS 为空：严格模式禁止开发默认账号 admin/admin。"
            "请设置 CQ_AUTH_USERS（JSON；显式 {} 表示只用数据库用户目录），"
            "或显式 CQ_ALLOW_DEV_DEFAULTS=1（仅本地开发）。"
        )
    return {
        "admin": {"password": os.environ.get("CQ_ADMIN_PASSWORD", "admin"), "role": ROLE_ADMIN},
        "viewer": {"password": os.environ.get("CQ_VIEWER_PASSWORD", "viewer"), "role": ROLE_MEMBER},
    }


def validate_auth_config() -> None:
    """启动时校验认证配置；严格模式不允许空用户表回退默认账号。"""
    if auth_enabled():
        _load_users()


# --------------------------------------------------------------- 目录与组织
def _tenant_key(tenant_id: str | None) -> str:
    from cangqing_product.runtime.storage.tenant import normalize_tenant_id

    return normalize_tenant_id(tenant_id)


def _directory_item(
    *,
    user_id: str,
    username: str,
    display_name: str,
    role: str,
    status: str,
    source: str,
    departments: list[dict[str, Any]],
    email: str = "",
    mobile: str = "",
    title: str = "",
    created_at: Any = None,
    updated_at: Any = None,
) -> dict[str, Any]:
    primary = next(
        (item for item in departments if item.get("is_primary")),
        departments[0] if departments else None,
    )
    return {
        "user_id": user_id,
        "username": username,
        "display_name": display_name or username,
        "role": role,
        "status": status,
        "source": source,
        "editable": source == "database",
        "deletable": source == "database",
        "created_at": created_at,
        "updated_at": updated_at,
        "department_id": str(primary.get("dept_id") or "") if primary else "",
        "department_name": str(primary.get("dept_name") or "") if primary else "",
        "departments": list(departments),
        "email": email,
        "mobile": mobile,
        "title": title,
    }


def _db_memberships(db: Any, tenant_id: str) -> dict[str, list[dict[str, Any]]]:
    try:
        from cangqing_product.runtime.storage import org

        org._sync_legacy_department_members(tenant_id, db)
        return org.all_user_departments(tenant_id, db=db)
    except Exception:  # noqa: BLE001 - 未迁移 053 时返回空
        return {}


def directory_users(
    tenant_id: str | None = None, *, db: Any = None,
) -> list[dict[str, Any]]:
    """统一用户目录：环境变量静态账号 + 数据库 auth_user，附带部门关系。

    以 ``user_id`` 作为统一标识；旧数据缺 user_id 时按确定性规则回填。
    返回 ``source`` 仍保持 ``database`` / ``environment`` 供前端兼容。
    """
    tenant = _tenant_key(tenant_id)
    own_db = False
    if db is None:
        try:
            from cangqing_product.runtime.storage.db import Database

            db = Database(tenant_id=tenant)
            own_db = True
        except Exception:  # noqa: BLE001
            db = None
    memberships = _db_memberships(db, tenant) if db is not None else {}

    items: list[dict[str, Any]] = []
    try:
        static = _load_users()
    except Exception:  # noqa: BLE001 - 认证配置异常时仍展示数据库目录
        static = {}
    for username, raw in static.items():
        item = raw if isinstance(raw, dict) else {}
        if _tenant_key(str(item.get("tenant_id") or "default")) != tenant:
            continue
        status = str(item.get("status") or "active")
        disabled = (
            status != "active" or item.get("disabled") is True
            or item.get("enabled") is False or item.get("active") is False
        )
        from cangqing_product.runtime.storage import org

        user_id = org.stable_user_id(tenant, str(username))
        items.append(_directory_item(
            user_id=user_id,
            username=str(username),
            display_name=str(
                item.get("display_name") or item.get("name") or username
            ),
            role=str(item.get("role") or ROLE_MEMBER),
            status="disabled" if disabled else "active",
            source="environment",
            departments=memberships.get(user_id, []),
            email=str(item.get("email") or ""),
            mobile=str(item.get("mobile") or ""),
            title=str(item.get("title") or ""),
        ))

    if db is not None:
        try:
            try:
                rows = db.query(
                    "SELECT username, role, status, created_at, updated_at, "
                    "COALESCE(department_id, ''), COALESCE(user_id, ''), "
                    "COALESCE(display_name, ''), COALESCE(email, ''), "
                    "COALESCE(mobile, ''), COALESCE(title, ''), "
                    "COALESCE(source, 'local') "
                    "FROM auth_user WHERE tenant_id = ? ORDER BY username",
                    (tenant,),
                )
            except Exception:  # noqa: BLE001 - 未迁移 053 时退回旧列
                rows = db.query(
                    "SELECT username, role, status, created_at, updated_at, "
                    "COALESCE(department_id, ''), '', '', '', '', '', 'local' "
                    "FROM auth_user WHERE tenant_id = ? ORDER BY username",
                    (tenant,),
                )
            from cangqing_product.runtime.storage import org

            for row in rows:
                username = str(row[0])
                user_id = str(row[6] or "").strip()
                if not user_id:
                    user_id = org.ensure_auth_user_id(db, tenant, username)
                items.append(_directory_item(
                    user_id=user_id,
                    username=username,
                    display_name=str(row[7] or "") or username,
                    role=str(row[1]),
                    status=str(row[2]),
                    source="database",
                    departments=memberships.get(user_id, []),
                    email=str(row[8] or ""),
                    mobile=str(row[9] or ""),
                    title=str(row[10] or ""),
                    created_at=row[3],
                    updated_at=row[4],
                ))
        except Exception:  # noqa: BLE001 - 用户目录不可用时保留静态账号
            pass
    if own_db and db is not None:
        try:
            db.close()
        except Exception:  # noqa: BLE001
            pass
    items.sort(key=lambda item: (item["source"] != "environment", item["username"]))
    return items


def resolve_directory_user(
    tenant_id: str | None, ident: str, *, db: Any = None,
) -> dict[str, Any] | None:
    """按 user_id 或 username 解析目录用户（含环境变量账号）。"""
    ident = str(ident or "").strip()
    if not ident:
        return None
    for item in directory_users(tenant_id, db=db):
        if item["username"] == ident or item["user_id"] == ident:
            return item
    return None


def load_user_profile(
    tenant_id: str | None, username: str, *, db: Any = None,
) -> dict[str, Any]:
    item = resolve_directory_user(tenant_id, username, db=db)
    if item is None:
        return {}
    return {
        "user_id": item["user_id"],
        "display_name": item["display_name"],
        "department_id": item["department_id"],
        "department_name": item["department_name"],
        "departments": item["departments"],
    }


def _attach_profile(user: ConsoleUser) -> ConsoleUser:
    if not user.username or user.username in ("system",):
        return user
    profile: dict[str, Any] = {}
    try:
        profile = load_user_profile(user.tenant_id, user.username) or {}
    except Exception:  # noqa: BLE001 - 目录读取失败时保持认证结果可用
        profile = {}
    authz = None
    try:
        from cangqing_product.runtime.auth import rbac

        authz = rbac.get_authz(
            user.tenant_id, user.username, legacy_role=user.role,
        )
    except Exception:  # noqa: BLE001 - 权限解析失败时不放权
        authz = None
    if not profile and authz is None:
        return user
    return ConsoleUser(
        username=user.username,
        role=user.role,
        tenant_id=user.tenant_id,
        session_id=user.session_id,
        user_id=str(profile.get("user_id") or user.user_id or ""),
        display_name=str(
            profile.get("display_name") or user.display_name or user.username
        ),
        department_id=str(profile.get("department_id") or user.department_id or ""),
        department_name=str(
            profile.get("department_name") or user.department_name or ""
        ),
        departments=tuple(profile.get("departments") or user.departments or ()),
        permissions=tuple(getattr(authz, "permissions", ()) or ()),
        roles=tuple(getattr(authz, "roles", ()) or ()),
        managed_departments=tuple(
            getattr(authz, "managed_departments", ()) or ()
        ),
    )


def _active_user(username: str, tenant_id: str | None = None) -> ConsoleUser | None:
    """静态账号优先，其余查询会话租户的数据库用户目录。"""
    from cangqing_product.runtime.storage.tenant import current_tenant_id, normalize_tenant_id

    users = _load_users()
    item = users.get(username)
    if item is not None:
        if item.get("disabled") is True or item.get("enabled") is False or item.get("active") is False:
            return None
        if str(item.get("status") or "active").strip().lower() != "active":
            return None
        user_tenant = normalize_tenant_id(str(item.get("tenant_id") or "default"))
        # 已有静态会话允许管理员修改绑定租户后继续使用，并以新租户为准；
        # 登录时的租户匹配由 _authenticate_static 单独校验。
        return _attach_profile(ConsoleUser(
            username=username, role=str(item.get("role") or ROLE_MEMBER),
            tenant_id=user_tenant,
        ))

    resolved_tenant = normalize_tenant_id(
        tenant_id if tenant_id is not None else current_tenant_id()
    )
    try:
        from cangqing_product.runtime.storage.db import Database

        rows = Database(tenant_id=resolved_tenant).query(
            "SELECT username, role, status FROM auth_user "
            "WHERE tenant_id = ? AND username = ?",
            (resolved_tenant, username),
        )
    except Exception:  # noqa: BLE001 - 未迁移/库不可用时拒绝数据库账号
        return None
    if not rows or str(rows[0][2]) != "active" or rows[0][1] not in (ROLE_ADMIN, ROLE_MEMBER):
        return None
    return _attach_profile(ConsoleUser(
        username=str(rows[0][0]), role=str(rows[0][1]), tenant_id=resolved_tenant,
    ))


def _authenticate_static(username: str, password: str, tenant_id: str | None = None) -> ConsoleUser | None:
    from cangqing_product.runtime.storage.tenant import normalize_tenant_id

    users = _load_users()
    item = users.get(username)
    if not item:
        return None
    stored = item.get("password_hash") or item.get("password") or ""
    if not verify_password(password, str(stored)):
        return None
    user = _active_user(username)
    if user is None:
        return None
    requested_tenant = normalize_tenant_id(tenant_id) if tenant_id else user.tenant_id
    if user.tenant_id != requested_tenant:
        return None
    return user


def login_tenant_id(username: str, tenant_id: str | None = None) -> str:
    """登录失败计数使用的租户；与 authenticate 的静态账号绑定规则一致。"""
    from cangqing_product.runtime.storage.tenant import current_tenant_id, normalize_tenant_id

    static_item = _load_users().get(username)
    if static_item is not None and not tenant_id:
        tenant_id = str(static_item.get("tenant_id") or "default")
    return normalize_tenant_id(tenant_id) if tenant_id else current_tenant_id()


def _positive_int_env(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, str(default))))
    except ValueError:
        return default


def login_rate_limit_enabled() -> bool:
    return _truthy("CQ_LOGIN_RATE_LIMIT_ENABLED", True)


def _trusted_proxy_networks() -> list:
    """解析 ``CQ_TRUSTED_PROXIES``（逗号分隔 CIDR）；非法项告警跳过。"""
    raw = os.environ.get("CQ_TRUSTED_PROXIES", "")
    networks = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            networks.append(ip_network(item, strict=False))
        except ValueError:
            warnings.warn(f"CQ_TRUSTED_PROXIES 忽略非法 CIDR: {item}", stacklevel=2)
    return networks


def _ip_in(networks: list, host: str) -> bool:
    try:
        addr = ip_address(host)
    except ValueError:
        return False
    return any(addr in network for network in networks)


def client_ip(request: Request) -> str:
    """解析客户端地址，仅在直接对端属于可信代理网段时才采信 XFF。

    默认不信任 ``X-Forwarded-For``；配置 ``CQ_TRUSTED_PROXIES`` 后按最右
    非可信跳为客户端，防止左侧伪造。为兼容旧部署，未配置可信网段时仍保留
    ``CQ_TRUST_FORWARDED_FOR=1`` 取最左地址的旧行为。
    """
    direct = request.client.host if request.client else ""
    networks = _trusted_proxy_networks()
    if not networks:
        if _truthy("CQ_TRUST_FORWARDED_FOR", False):
            forwarded = request.headers.get("x-forwarded-for", "")
            if forwarded:
                return forwarded.split(",", 1)[0].strip() or direct or "unknown"
        return direct or "unknown"
    if not _ip_in(networks, direct):
        return direct or "unknown"
    forwarded = [
        part.strip()
        for part in request.headers.get("x-forwarded-for", "").split(",")
        if part.strip()
    ]
    chain = forwarded + ([direct] if direct else [])
    for host in reversed(chain):
        if not _ip_in(networks, host):
            return host
    return chain[0] if chain else "unknown"


def login_source_key(request: Request) -> str:
    """返回不含原始 IP 的稳定来源键。

    只有直接对端在 ``CQ_TRUSTED_PROXIES`` 内（或显式配置
    ``CQ_TRUST_FORWARDED_FOR=1``）才采用 X-Forwarded-For；否则使用直接
    对端，避免客户端伪造头绕过限速。
    """
    return hmac.new(_secret(), client_ip(request).encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def _login_window_seconds() -> int:
    return _positive_int_env("CQ_LOGIN_RATE_WINDOW_SECONDS", DEFAULT_LOGIN_RATE_WINDOW_SECONDS)


def _login_cutoff(now: datetime, window_seconds: int) -> str:
    return (now - timedelta(seconds=window_seconds)).isoformat()


def login_retry_after(
    db: Any, *, tenant_id: str, username: str, source_key: str,
    now: datetime | None = None,
) -> int:
    """返回需要等待的秒数；0 表示允许尝试。

    两个维度独立计数：账号+来源避免某来源对单账号爆破，来源维度限制跨账号
    密码喷洒。计数只在失败后新增，因此第 N 次失败本身返回 401，第 N+1 次
    请求才被拒绝，成功登录不会预先消耗失败预算。
    """
    window = _login_window_seconds()
    current = now or datetime.now(timezone.utc)
    cutoff = _login_cutoff(current, window)
    user_limit = _positive_int_env("CQ_LOGIN_MAX_FAILURES", DEFAULT_LOGIN_MAX_FAILURES)
    source_limit = _positive_int_env(
        "CQ_LOGIN_SOURCE_MAX_FAILURES", DEFAULT_LOGIN_SOURCE_MAX_FAILURES
    )
    rows = db.query(
        "SELECT scope, attempted_at FROM ("
        "SELECT 'user' AS scope, attempted_at FROM auth_login_attempt "
        "WHERE tenant_id = ? AND username = ? AND source_key = ? AND attempted_at > ? "
        "UNION ALL "
        "SELECT 'source' AS scope, attempted_at FROM auth_login_attempt "
        "WHERE source_key = ? AND attempted_at > ?"
        ")",
        (tenant_id, username, source_key, cutoff, source_key, cutoff),
    )
    user_rows = [value for scope, value in rows if scope == "user"]
    source_rows = [value for scope, value in rows if scope == "source"]
    user_failures = len(user_rows)
    source_failures = len(source_rows)
    user_blocked = user_failures >= user_limit
    source_blocked = source_failures >= source_limit
    if not user_blocked and not source_blocked:
        return 0

    def retry_for(rows: list[Any]) -> int:
        timestamps = [
            datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            for value in rows
        ]
        if not timestamps:
            return window
        oldest = min(timestamps)
        # 最老记录滑出窗口后计数才低于阈值；至少 1 秒，避免同秒重试仍被拒。
        seconds = int((oldest + timedelta(seconds=window) - current).total_seconds()) + 1
        return max(1, min(window, seconds))

    # 两个维度同时超限时，必须等两者都解除，因此取较晚的释放时间。
    if user_blocked and source_blocked:
        return max(retry_for(user_rows), retry_for(source_rows))
    return retry_for(user_rows if user_blocked else source_rows)


@contextmanager
def login_attempt_transaction(db: Any, *, tenant_id: str, source_key: str):
    """串行化同一来源的“检查阈值→写入结果”。

    SQLite 的 transaction() 使用 BEGIN IMMEDIATE；PG 使用事务级 advisory lock。
    来源锁不包含 tenant_id，防止通过轮换合法租户绕过跨租户来源上限。
    锁在密码校验之后获取，避免 PBKDF2 长时间占用数据库写连接。
    """
    with db.transaction():
        if db.backend == "postgresql":  # pragma: no cover - 需真实 PG 验证
            db.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(?, 0))",
                (f"login-source:{source_key}",),
            )
        yield db


def _as_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def account_lock_enabled() -> bool:
    return _truthy("CQ_ACCOUNT_LOCK_ENABLED", True)


def account_lock_seconds() -> int:
    return _positive_int_env("CQ_ACCOUNT_LOCK_SECONDS", DEFAULT_ACCOUNT_LOCK_SECONDS)


def account_lock_remaining(
    db: Any, *, tenant_id: str, username: str, source_key: str,
    now: datetime | None = None,
) -> int:
    """该账号+来源的持久锁定剩余秒数；0 表示未锁定。"""
    current = now or datetime.now(timezone.utc)
    rows = db.query(
        "SELECT locked_until FROM auth_account_lock "
        "WHERE tenant_id = ? AND username = ? AND source_key = ? AND locked_until > ?",
        (tenant_id, username, source_key, current.isoformat()),
    )
    if not rows:
        return 0
    return max(1, int((_as_datetime(rows[0][0]) - current).total_seconds()) + 1)


def lock_account(
    db: Any, *, tenant_id: str, username: str, source_key: str,
    seconds: int | None = None, reason: str = "", created_by: str = "system",
    now: datetime | None = None,
) -> None:
    """写入/续期持久锁定（账号+来源），跨进程与重启保留。"""
    current = now or datetime.now(timezone.utc)
    locked_until = current + timedelta(seconds=seconds or account_lock_seconds())
    rows = db.query(
        "SELECT 1 FROM auth_account_lock "
        "WHERE tenant_id = ? AND username = ? AND source_key = ?",
        (tenant_id, username, source_key),
    )
    if rows:
        db.execute(
            "UPDATE auth_account_lock SET locked_at = ?, locked_until = ?, "
            "reason = ?, created_by = ? "
            "WHERE tenant_id = ? AND username = ? AND source_key = ?",
            (current.isoformat(), locked_until.isoformat(), reason, created_by,
             tenant_id, username, source_key),
        )
    else:
        db.execute(
            "INSERT INTO auth_account_lock "
            "(tenant_id, username, source_key, locked_at, locked_until, reason, created_by) "
            "VALUES (?,?,?,?,?,?,?)",
            (tenant_id, username, source_key, current.isoformat(),
             locked_until.isoformat(), reason, created_by),
        )


def release_account_lock(
    db: Any, *, tenant_id: str, username: str, source_key: str | None = None,
) -> int:
    """解除持久锁定；source_key 为空时解除该账号全部来源。"""
    if source_key is None:
        cur = db.execute(
            "DELETE FROM auth_account_lock WHERE tenant_id = ? AND username = ?",
            (tenant_id, username),
        )
    else:
        cur = db.execute(
            "DELETE FROM auth_account_lock "
            "WHERE tenant_id = ? AND username = ? AND source_key = ?",
            (tenant_id, username, source_key),
        )
    return max(0, int(getattr(cur, "rowcount", 0) or 0))


def record_login_failure(
    db: Any, *, tenant_id: str, username: str, source_key: str,
    now: datetime | None = None,
) -> None:
    current = now or datetime.now(timezone.utc)
    attempted_at = current.isoformat()
    db.execute(
        "INSERT INTO auth_login_attempt (tenant_id, username, source_key, attempted_at) "
        "VALUES (?,?,?,?)",
        (tenant_id, username[:64], source_key, attempted_at),
    )
    # 每次失败顺手清理两天前的明细；不依赖外部定时任务，也避免无限增长。
    db.execute(
        "DELETE FROM auth_login_attempt WHERE attempted_at < ?",
        ((current - timedelta(days=2)).isoformat(),),
    )
    if not account_lock_enabled():
        return
    # 达到账号维度阈值后写入持久锁定，使限制跨重启保留、可查看、可人工解除。
    limit = _positive_int_env("CQ_LOGIN_MAX_FAILURES", DEFAULT_LOGIN_MAX_FAILURES)
    cutoff = _login_cutoff(current, _login_window_seconds())
    rows = db.query(
        "SELECT COUNT(*) FROM auth_login_attempt "
        "WHERE tenant_id = ? AND username = ? AND source_key = ? AND attempted_at > ?",
        (tenant_id, username[:64], source_key, cutoff),
    )
    if rows and int(rows[0][0]) >= limit:
        lock_account(
            db, tenant_id=tenant_id, username=username[:64], source_key=source_key,
            reason=f"login_failures>={limit}", now=current,
        )


def clear_login_failures(
    db: Any, *, tenant_id: str, username: str, source_key: str | None = None,
) -> int:
    """清除账号失败；指定 source 时只清该来源，否则清该账号全部来源。

    不删除其他账号记录，因此不会解除来源维度的跨账号密码喷洒计数。
    同时解除对应的持久锁定，管理员“解除限制”可立即恢复登录。
    """
    if source_key is None:
        release_account_lock(db, tenant_id=tenant_id, username=username)
        cur = db.execute(
            "DELETE FROM auth_login_attempt WHERE tenant_id = ? AND username = ?",
            (tenant_id, username),
        )
    else:
        release_account_lock(
            db, tenant_id=tenant_id, username=username, source_key=source_key,
        )
        cur = db.execute(
            "DELETE FROM auth_login_attempt "
            "WHERE tenant_id = ? AND username = ? AND source_key = ?",
            (tenant_id, username, source_key),
        )
    return max(0, int(getattr(cur, "rowcount", 0) or 0))


# ------------------------------------------------------------ server sessions
def session_ttl() -> int:
    try:
        return max(60, int(os.environ.get("CQ_SESSION_TTL", str(DEFAULT_TTL_SECONDS))))
    except ValueError:
        return DEFAULT_TTL_SECONDS


def session_store_required() -> bool:
    """会话存储不可用时是否拒绝登录（生产建议开启；默认降级为无状态令牌）。"""
    return _truthy("CQ_AUTH_SESSION_REQUIRED", False)


def session_touch_seconds() -> int:
    return _positive_int_env("CQ_SESSION_TOUCH_SECONDS", DEFAULT_SESSION_TOUCH_SECONDS)


def _session_db(tenant_id: str):
    from cangqing_product.runtime.storage.db import Database

    return Database(tenant_id=tenant_id)


def _device_tag(device_key: str) -> str:
    key = str(device_key or "").strip()
    if not key:
        return ""
    return "dk:" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def describe_user_agent(user_agent: str, client_type: str = "web") -> dict[str, str]:
    """把 User-Agent 归一为简洁设备标签（如 `Chrome 131 · Windows` / `微信小程序 · iOS 17`）。"""
    ua = str(user_agent or "")
    lower = ua.lower()
    is_miniapp = client_type == "miniapp" or "miniprogram" in lower
    os_name = ""
    os_version = ""
    device_type = "desktop"
    if "windows nt" in lower:
        os_name = "Windows"
    elif "iphone" in lower or "ipad" in lower or "ipod" in lower:
        os_name = "iOS"
        device_type = "tablet" if "ipad" in lower else "mobile"
        match = re.search(r"(?:iPhone OS|CPU OS) ([\d_]+)", ua, re.I)
        if match:
            os_version = match.group(1).replace("_", ".").split(".")[0]
    elif "android" in lower:
        os_name = "Android"
        device_type = "mobile"
        match = re.search(r"Android\s+([\d.]+)", ua, re.I)
        if match:
            os_version = match.group(1).split(".")[0]
    elif "mac os x" in lower or "macintosh" in lower:
        os_name = "macOS"
    elif "linux" in lower:
        os_name = "Linux"

    browser_name = ""
    browser_version = ""
    if "micromessenger" in lower:
        browser_name = "微信" if is_miniapp else "微信内置浏览器"
        match = re.search(r"MicroMessenger/([\d.]+)", ua, re.I)
        if match:
            browser_version = match.group(1).split(".")[0]
    elif "edg/" in lower:
        browser_name = "Edge"
        match = re.search(r"Edg/([\d.]+)", ua, re.I)
        if match:
            browser_version = match.group(1).split(".")[0]
    elif "chrome/" in lower:
        browser_name = "Chrome"
        match = re.search(r"Chrome/([\d.]+)", ua, re.I)
        if match:
            browser_version = match.group(1).split(".")[0]
    elif "firefox/" in lower:
        browser_name = "Firefox"
        match = re.search(r"Firefox/([\d.]+)", ua, re.I)
        if match:
            browser_version = match.group(1).split(".")[0]
    elif "safari/" in lower and "version/" in lower:
        browser_name = "Safari"
        match = re.search(r"Version/([\d.]+)", ua, re.I)
        if match:
            browser_version = match.group(1).split(".")[0]

    if is_miniapp:
        parts = ["微信小程序"]
        os_label = f"{os_name} {os_version}".strip()
        if os_label:
            parts.append(os_label)
        device_label = " · ".join(parts)
        browser_name = "微信"
    else:
        browser_label = f"{browser_name} {browser_version}".strip()
        os_label = f"{os_name} {os_version}".strip()
        device_label = " · ".join(p for p in (browser_label, os_label) if p) or "网页浏览器"
        if os_name in ("Android", "iOS") or device_type == "mobile":
            device_type = "mobile"
    return {
        "device_label": device_label,
        "device_type": device_type,
        "os_name": os_name,
        "os_version": os_version,
        "browser_name": browser_name,
        "browser_version": browser_version,
    }


def create_session(
    user: ConsoleUser, *, source_key: str = "", user_agent: str = "",
    ttl: int | None = None, client_type: str = "web", device_info: str = "",
    device_key: str = "",
) -> str | None:
    """写入服务端会话并返回 jti；存储不可用时返回 None（由调用方决定降级/拒绝）。

    同一账号同一客户端同一设备重新登录时，先吊销该设备旧的活跃会话，
    避免“登录设备”列表重复累计同一设备。
    """
    jti = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(seconds=ttl or session_ttl())
    ua = str(user_agent or "")[:200]
    tag = _device_tag(device_key)
    stored_device_info = (tag or str(device_info or "")[:200])
    try:
        db = _session_db(user.tenant_id)
        # 顺手清理过期超过保留期的历史会话，避免表无限增长。
        db.execute(
            "DELETE FROM auth_session WHERE expires_at < ?",
            ((now - timedelta(days=SESSION_RETENTION_DAYS)).isoformat(),),
        )
        # 同设备旧会话吊销（仅客户端携带设备键时启用；无设备键的旧客户端/脚本调用保持兼容，
        # 展示端仍会按 UA 聚合历史重复会话）
        try:
            if tag:
                now_iso = now.isoformat()
                db.execute(
                    "UPDATE auth_session SET revoked_at = ?, revoked_by = ?, revoked_reason = ? "
                    "WHERE tenant_id = ? AND username = ? AND client_type = ? AND revoked_at IS NULL "
                    "AND (device_info = ? OR ((device_info IS NULL OR device_info NOT LIKE 'dk:%') "
                    "AND ? <> '' AND user_agent = ?))",
                    (now_iso, user.username[:64], "relogin_same_device",
                     user.tenant_id, user.username, client_type, stored_device_info, ua, ua),
                )
        except Exception:  # noqa: BLE001 - 旧列/旧表兼容，不阻断登录
            pass
        try:
            db.execute(
                "INSERT INTO auth_session "
                "(id, tenant_id, username, source_key, user_agent, created_at, last_seen_at, "
                "expires_at, user_id, client_type, device_info) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (jti, user.tenant_id, user.username, source_key[:64], ua,
                 now.isoformat(), now.isoformat(), expires.isoformat(),
                 user.user_id or "", client_type, stored_device_info),
            )
        except Exception:
            # 074 尚未迁移时退回旧列写入，避免阻断既有认证链路。
            db.execute(
                "INSERT INTO auth_session "
                "(id, tenant_id, username, source_key, user_agent, created_at, last_seen_at, expires_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (jti, user.tenant_id, user.username, source_key[:64], ua,
                 now.isoformat(), now.isoformat(), expires.isoformat()),
            )
        return jti
    except Exception as exc:  # noqa: BLE001 - 存储不可用时由调用方降级/拒绝
        warnings.warn(f"服务端会话写入失败（{user.username}）: {exc}", stacklevel=2)
        return None


def session_active(jti: str, username: str, tenant_id: str) -> bool:
    """校验会话存在、未吊销、未过期（吊销以服务端状态为准）。"""
    if not jti:
        return False
    try:
        db = _session_db(tenant_id)
        rows = db.query(
            "SELECT expires_at, revoked_at FROM auth_session WHERE id = ? AND username = ?",
            (jti, username),
        )
    except Exception:  # noqa: BLE001 - 存储不可用时拒绝，避免绕过吊销
        return False
    if not rows:
        return False
    expires_at, revoked_at = rows[0]
    if revoked_at is not None:
        return False
    return _as_datetime(expires_at) > datetime.now(timezone.utc)


def touch_session(jti: str, tenant_id: str, username: str) -> None:
    """按间隔刷新 last_seen_at；租户改绑时同步会话归属。"""
    if not jti:
        return
    now = datetime.now(timezone.utc)
    try:
        db = _session_db(tenant_id)
        rows = db.query(
            "SELECT last_seen_at, tenant_id FROM auth_session WHERE id = ? AND username = ?",
            (jti, username),
        )
        if not rows:
            return
        last_seen, stored_tenant = rows[0]
        if stored_tenant == tenant_id and now - _as_datetime(last_seen) < timedelta(
            seconds=session_touch_seconds()
        ):
            return
        db.execute(
            "UPDATE auth_session SET last_seen_at = ?, tenant_id = ? WHERE id = ?",
            (now.isoformat(), tenant_id, jti),
        )
    except Exception:  # noqa: BLE001 - 活跃时间刷新失败不影响本次请求
        pass


def list_sessions(tenant_id: str, username: str, current_jti: str | None = None) -> list[dict[str, Any]]:
    """当前账号的有效会话（不含已吊销/已过期）。"""
    db = _session_db(tenant_id)
    try:
        rows = db.query(
            "SELECT id, source_key, user_agent, created_at, last_seen_at, expires_at, "
            "COALESCE(client_type, 'web'), COALESCE(device_info, '') "
            "FROM auth_session WHERE tenant_id = ? AND username = ? "
            "AND revoked_at IS NULL AND expires_at > ? ORDER BY created_at DESC",
            (tenant_id, username, datetime.now(timezone.utc).isoformat()),
        )
    except Exception:  # noqa: BLE001 - 074 尚未迁移时退回旧列
        rows = db.query(
            "SELECT id, source_key, user_agent, created_at, last_seen_at, expires_at "
            "FROM auth_session WHERE tenant_id = ? AND username = ? "
            "AND revoked_at IS NULL AND expires_at > ? ORDER BY created_at DESC",
            (tenant_id, username, datetime.now(timezone.utc).isoformat()),
        )
    raw_items: list[dict[str, Any]] = []
    for row in rows:
        item = {
            "id": str(row[0]),
            "source": str(row[1] or "")[:8],
            "user_agent": str(row[2] or ""),
            "created_at": _as_datetime(row[3]).isoformat(),
            "last_seen_at": _as_datetime(row[4]).isoformat(),
            "expires_at": _as_datetime(row[5]).isoformat(),
            "current": current_jti is not None and str(row[0]) == current_jti,
        }
        if len(row) >= 8:
            item["client_type"] = str(row[6] or "web")
            item["device_info"] = str(row[7] or "")
        else:
            item["client_type"] = "web"
            item["device_info"] = ""
        raw_items.append(item)

    # 按设备聚合（同账号同客户端同设备只展示一条；历史重复会话合并展示、退出时一并吊销）
    groups: dict[str, list[dict[str, Any]]] = {}
    order: list[str] = []
    for item in raw_items:
        client = item.get("client_type") or "web"
        info = str(item.get("device_info") or "")
        ua = str(item.get("user_agent") or "")
        fingerprint = f"{client}:{info}" if info.startswith("dk:") else f"{client}:ua:{ua}"
        if fingerprint not in groups:
            groups[fingerprint] = []
            order.append(fingerprint)
        groups[fingerprint].append(item)

    items: list[dict[str, Any]] = []
    for fingerprint in order:
        group = groups[fingerprint]
        primary = next((entry for entry in group if entry["current"]), group[0])
        merged = dict(primary)
        merged["id"] = primary["id"]
        merged["session_ids"] = [entry["id"] for entry in group]
        merged["session_count"] = len(group)
        merged["current"] = any(entry["current"] for entry in group)
        merged["created_at"] = min(entry["created_at"] for entry in group)
        merged["last_seen_at"] = max(entry["last_seen_at"] for entry in group)
        merged["expires_at"] = max(entry["expires_at"] for entry in group)
        # 不向前端暴露设备指纹/哈希，仅返回简洁展示字段
        merged.pop("device_info", None)
        merged.update(describe_user_agent(primary["user_agent"], primary.get("client_type") or "web"))
        items.append(merged)
    return items


def revoke_session(
    jti: str, *, tenant_id: str | None = None, revoked_by: str = "", reason: str = "",
    username: str | None = None, include_device_group: bool = False,
) -> bool:
    """吊销会话；``include_device_group=True`` 时同时吊销同账号同设备的历史重复会话。"""
    if not jti:
        return False
    try:
        db = _session_db(tenant_id or "default")
        target_rows: list[Any] = []
        if include_device_group:
            try:
                target_rows = db.query(
                    "SELECT tenant_id, username, client_type, COALESCE(device_info, ''), "
                    "user_agent FROM auth_session WHERE id = ? LIMIT 1",
                    (jti,),
                )
            except Exception:  # noqa: BLE001 - 旧表无新列时退回单会话吊销
                target_rows = []
        sql = (
            "UPDATE auth_session SET revoked_at = ?, revoked_by = ?, revoked_reason = ? "
            "WHERE id = ? AND revoked_at IS NULL"
        )
        params: list[Any] = [
            datetime.now(timezone.utc).isoformat(), revoked_by[:64], reason[:120], jti,
        ]
        if tenant_id:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        if username is not None:
            sql += " AND username = ?"
            params.append(username)
        cur = db.execute(sql, params)
        revoked = int(getattr(cur, "rowcount", 0) or 0) > 0
        if include_device_group and target_rows:
            row = target_rows[0]
            target_tenant = str(row[0] or "")
            target_user = str(row[1] or "")
            target_client = str(row[2] or "web")
            target_info = str(row[3] or "")
            target_ua = str(row[4] or "")
            now_iso = datetime.now(timezone.utc).isoformat()
            if target_info.startswith("dk:"):
                sibling = db.execute(
                    "UPDATE auth_session SET revoked_at = ?, revoked_by = ?, revoked_reason = ? "
                    "WHERE tenant_id = ? AND username = ? AND client_type = ? AND id <> ? "
                    "AND revoked_at IS NULL AND (device_info = ? OR ((device_info IS NULL OR "
                    "device_info NOT LIKE 'dk:%') AND user_agent = ?))",
                    (now_iso, revoked_by[:64], reason[:120], target_tenant, target_user,
                     target_client, jti, target_info, target_ua),
                )
            else:
                sibling = db.execute(
                    "UPDATE auth_session SET revoked_at = ?, revoked_by = ?, revoked_reason = ? "
                    "WHERE tenant_id = ? AND username = ? AND client_type = ? AND id <> ? "
                    "AND revoked_at IS NULL AND (device_info IS NULL OR device_info NOT LIKE 'dk:%') "
                    "AND user_agent = ?",
                    (now_iso, revoked_by[:64], reason[:120], target_tenant, target_user,
                     target_client, jti, target_ua),
                )
            revoked = revoked or int(getattr(sibling, "rowcount", 0) or 0) > 0
        return revoked
    except Exception:  # noqa: BLE001 - 吊销失败由调用方转为可读错误
        return False


def revoke_other_sessions(
    *, tenant_id: str, username: str, keep_jti: str | None,
    revoked_by: str = "", reason: str = "revoke_others",
) -> int:
    try:
        db = _session_db(tenant_id)
        now = datetime.now(timezone.utc).isoformat()
        if keep_jti:
            cur = db.execute(
                "UPDATE auth_session SET revoked_at = ?, revoked_by = ?, revoked_reason = ? "
                "WHERE tenant_id = ? AND username = ? AND id <> ? AND revoked_at IS NULL",
                (now, revoked_by[:64], reason[:120], tenant_id, username, keep_jti),
            )
        else:
            cur = db.execute(
                "UPDATE auth_session SET revoked_at = ?, revoked_by = ?, revoked_reason = ? "
                "WHERE tenant_id = ? AND username = ? AND revoked_at IS NULL",
                (now, revoked_by[:64], reason[:120], tenant_id, username),
            )
        return int(getattr(cur, "rowcount", 0) or 0)
    except Exception:  # noqa: BLE001
        return 0


def revoke_user_sessions(
    *, tenant_id: str, username: str, revoked_by: str = "",
    reason: str = "admin_revoke",
) -> int:
    """吊销某账号全部会话（停用、重置密码、删除账号、管理员强制下线）。"""
    return revoke_other_sessions(
        tenant_id=tenant_id, username=username, keep_jti=None,
        revoked_by=revoked_by, reason=reason,
    )


def revoke_tenant_sessions(
    tenant_id: str, *, revoked_by: str = "", reason: str = "tenant_suspended",
) -> int:
    """吊销某租户全部会话（租户停用/注销时调用）。"""
    try:
        db = _session_db(tenant_id)
        cur = db.execute(
            "UPDATE auth_session SET revoked_at = ?, revoked_by = ?, revoked_reason = ? "
            "WHERE tenant_id = ? AND revoked_at IS NULL",
            (datetime.now(timezone.utc).isoformat(), revoked_by[:64], reason[:120],
             tenant_id),
        )
        return int(getattr(cur, "rowcount", 0) or 0)
    except Exception:  # noqa: BLE001 - 租户已停用时仍需完成主流程
        return 0



def authenticate(username: str, password: str, tenant_id: str | None = None) -> ConsoleUser | None:
    from cangqing_product.runtime.storage.tenant import current_tenant_id, normalize_tenant_id

    try:
        static_item = _load_users().get(username)
        if static_item is not None:
            if not tenant_id:
                tenant_id = str(static_item.get("tenant_id") or "default")
            requested_tenant = normalize_tenant_id(tenant_id)
            return _authenticate_static(username, password, requested_tenant)
        requested_tenant = normalize_tenant_id(tenant_id) if tenant_id else current_tenant_id()
    except ValueError:
        return None
    try:
        from cangqing_product.runtime.storage.db import Database

        rows = Database(tenant_id=requested_tenant).query(
            "SELECT password_hash, role, status FROM auth_user "
            "WHERE tenant_id = ? AND username = ?",
            (requested_tenant, username),
        )
    except Exception:  # noqa: BLE001 - 未迁移/库不可用不允许绕过认证
        return None
    if not rows:
        return None
    password_hash, role, status = rows[0]
    if str(status) != "active" or not verify_password(password, str(password_hash)):
        return None
    if role not in (ROLE_ADMIN, ROLE_MEMBER):
        return None
    return _attach_profile(ConsoleUser(
        username=username, role=str(role), tenant_id=requested_tenant,
    ))


# --------------------------------------------------------------------- token
def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def issue_token(
    user: ConsoleUser, ttl: int | None = None, session_id: str | None = None,
    *, token_type: str = "access",
) -> str:
    ttl = ttl or session_ttl()
    now = int(time.time())
    payload = {
        "sub": user.username, "role": user.role, "tenant_id": user.tenant_id,
        "iat": now, "exp": now + ttl, "typ": token_type,
        # 随机 nonce：确保同一秒内重复签发（如 refresh 轮换）得到不同令牌，
        # 旧 refresh 才能被轮换哈希检测拒绝。
        "nonce": secrets.token_urlsafe(8),
    }
    if session_id:
        # jti 指向服务端会话；吊销以 auth_session 为准，令牌只做签名与过期校验。
        payload["jti"] = session_id
    body = _b64(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signature = hmac.new(_secret(), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64(signature)}"


def _decode_token(token: str | None, *, expected_type: str) -> ConsoleUser | None:
    if not token or "." not in token:
        return None
    body, signature = token.rsplit(".", 1)
    expected = hmac.new(_secret(), body.encode("ascii"), hashlib.sha256).digest()
    try:
        if not hmac.compare_digest(_unb64(signature), expected):
            return None
        data = json.loads(_unb64(body))
    except (ValueError, TypeError, binascii.Error, json.JSONDecodeError):
        return None
    if str(data.get("typ") or "access") != expected_type:
        return None
    if int(data.get("exp") or 0) < int(time.time()):
        return None
    username = str(data.get("sub") or "")
    role = str(data.get("role") or ROLE_MEMBER)
    if not username or role not in (ROLE_ADMIN, ROLE_MEMBER):
        return None
    from cangqing_product.runtime.storage.tenant import normalize_tenant_id

    session_id = str(data.get("jti") or "") or None
    return ConsoleUser(
        username=username, role=role,
        tenant_id=normalize_tenant_id(data.get("tenant_id") or "default"),
        session_id=session_id,
    )


def verify_token(token: str | None) -> ConsoleUser | None:
    """校验访问令牌（Cookie / 小程序 Bearer）；刷新令牌不可当访问令牌用。"""
    return _decode_token(token, expected_type="access")


def verify_refresh_token(token: str | None) -> ConsoleUser | None:
    """校验刷新令牌（仅 /api/auth/miniapp/refresh 使用）。"""
    return _decode_token(token, expected_type="refresh")


def _request_token(request: Request) -> str | None:
    """优先 Cookie 会话；无 Cookie 时接受 ``Authorization: Bearer <token>``（小程序）。"""
    cookie_token = request.cookies.get(SESSION_COOKIE)
    if cookie_token:
        return cookie_token
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        value = header[7:].strip()
        return value or None
    return None


# ------------------------------------------------------------------ FastAPI
def current_user(request: Request) -> ConsoleUser | None:
    """当前会话用户；auth 关闭时返回开发管理员（前端免登录）。

    签名 Cookie 只携带 jti；会话是否存在/被吊销/过期以服务端表为准。
    无 jti 的旧令牌仅在未强制会话存储时按账号状态继续接受（升级兼容）。
    """
    if not auth_enabled():
        return _attach_profile(ConsoleUser(username="dev", role=ROLE_ADMIN))
    token_user = verify_token(_request_token(request))
    if token_user is None:
        return None
    if token_user.session_id:
        if not session_active(
            token_user.session_id, token_user.username, token_user.tenant_id,
        ):
            return None
    elif session_store_required():
        return None
    # Cookie 只证明签发时的身份；角色、租户和启用状态以当前账号配置为准，
    # 使停用、降级和改绑租户在下次请求立即生效，无需等待 Cookie 过期。
    user = _active_user(token_user.username, token_user.tenant_id)
    if user is None:
        return None
    if token_user.session_id:
        touch_session(token_user.session_id, user.tenant_id, user.username)
    return user


def current_session_id(request: Request) -> str | None:
    token_user = verify_token(_request_token(request))
    return token_user.session_id if token_user else None


def set_session_cookie(
    response: Response, user: ConsoleUser, session_id: str | None = None,
) -> None:
    ttl = session_ttl()
    response.set_cookie(
        SESSION_COOKIE,
        issue_token(user, ttl, session_id=session_id),
        max_age=ttl,
        httponly=True,
        samesite="lax",
        secure=_truthy("CQ_COOKIE_SECURE", False),
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")


def proxy_actor(request: Request) -> tuple[str, str]:
    """网关注入的后端身份（X-CQ-User / X-CQ-Role）。"""
    return (
        request.headers.get("x-cq-user", "system"),
        request.headers.get("x-cq-role", "system"),
    )


def require_proxy_admin(request: Request) -> tuple[str, str]:
    """后端管理接口防御：生产开启代理鉴权时，必须由具备系统管理权限的账号调用。

    旧 ``admin`` 角色隐式拥有 ``system.manage``；通过角色授权的租户管理员同样生效，
    部门管理员等其他角色不会因为能进入管理后台就获得全量管理权限。
    """
    actor, role = proxy_actor(request)
    if require_proxy_auth():
        from fastapi import HTTPException

        from cangqing_product.runtime.auth import rbac

        tenant = rbac.request_tenant(request)
        authz = rbac.get_authz(tenant, actor, legacy_role=role)
        if not authz.can("system.manage", require_company=True):
            raise HTTPException(403, "该操作需要管理员权限（请通过控制台登录）")
    return actor, role


# --------------------------------------------------------------------- 审计
def record_auth_event(
    username: str,
    action: str,
    *,
    detail: dict[str, Any] | None = None,
    tenant_id: str | None = None,
) -> None:
    """记录登录/登出（失败不阻塞认证流程，但会告警）。"""
    try:
        from cangqing_product.runtime.audit.admin import record_admin_action
        from cangqing_product.runtime.storage.db import Database

        record_admin_action(
            Database(tenant_id=tenant_id),
            actor=username,
            action=action,
            target="console",
            detail=detail,
        )
    except Exception as e:  # noqa: BLE001 - 审计失败不阻塞登录
        warnings.warn(f"认证审计写入失败（{action}/{username}）: {e}", stacklevel=2)


# ----------------------------------------------------------------------- CLI
def _main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "hash-password":
        print(hash_password(argv[1]))
        return 0
    print("用法: python -m cangqing_product.runtime.services.auth hash-password '<password>'")
    return 2


if __name__ == "__main__":
    import sys

    raise SystemExit(_main(sys.argv[1:]))
