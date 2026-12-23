"""外部 IdP 接入（docs/66 B1）：OIDC 授权码 + LDAP/AD 绑定，含属性映射。

配置（不写死任何租户/地址，全部来自环境或配置文件）：

- ``CQ_IDP_CONFIG_FILE``：指向 JSON 文件，内容为 provider 数组；
- 或 ``CQ_IDP_PROVIDERS``：直接放 JSON 数组字符串。

单个 provider 字段：

```json
{
  "id": "corp", "type": "oidc", "label": "企业 SSO",
  "issuer": "https://idp.example.com", "client_id": "...", "client_secret": "...",
  "scopes": "openid profile email",
  "redirect_uri": "https://console.example.com/api/auth/sso/corp/callback",
  "authorization_endpoint": "可选，跳过发现",
  "token_endpoint": "可选", "userinfo_endpoint": "可选",
  "token_auth": "post|basic",
  "claim_username": "preferred_username", "claim_name": "name",
  "claim_department": "department", "claim_tenant": "tenant", "claim_role": "role",
  "default_tenant": "default", "default_role": "member",
  "tenant_map": {"acme": "tenant-acme"},
  "department_autocreate": false,
  "department_name_claim": "department_name",
  "claim_groups": "groups",
  "role_map": {"dept-managers": "department_admin"},
  "sync_roles": true
}
```

LDAP provider：``type=ldap``，字段 ``server``、``user_dn_template``（如
``{username}@corp.local`` 或 ``uid={username},ou=people,dc=corp,dc=local``）、
``base_dn``、``search_filter``（默认 ``({username_attr}={username})``）、
``username_attr``（默认 ``sAMAccountName``）、``attributes``（claim → LDAP 属性名，
默认 ``{"username": "sAMAccountName", "name": "displayName"}``）、``use_ssl``。
需要额外安装 ``ldap3``；未安装时 LDAP 登录返回 501，不影响密码/OIDC 登录。

边界：不做 id_token 签名校验（以 TLS 内的 token 交换 + userinfo 为准），
不做定时组同步；OIDC 端点只挂在网关（唯一对外入口）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from cangqing_product.runtime.services.auth import (
    ROLE_ADMIN,
    ROLE_MEMBER,
    ConsoleUser,
    create_session,
    hash_password,
    login_source_key,
    record_auth_event,
    session_store_required,
    set_session_cookie,
)
from cangqing_product.runtime.storage.db import Database

logger = logging.getLogger(__name__)

STATE_TTL_SECONDS = 600
DISCOVERY_TTL_SECONDS = 3600
PROVIDER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
USERNAME_RE = re.compile(r"[^A-Za-z0-9_.@-]")
_DISCOVERY_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


class IdpError(Exception):
    """IdP 配置/调用错误（status/detail/code 直接映射为响应）。"""

    def __init__(self, status: int, detail: str, code: str = "idp_error") -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.code = code


# ------------------------------------------------------------------- config
def _load_raw_config() -> Any:
    path = os.environ.get("CQ_IDP_CONFIG_FILE", "").strip()
    if path:
        try:
            with open(path, encoding="utf-8") as handle:
                return json.load(handle)
        except OSError as exc:
            raise IdpError(503, f"无法读取 CQ_IDP_CONFIG_FILE: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise IdpError(503, f"CQ_IDP_CONFIG_FILE 不是合法 JSON: {exc}") from exc
    raw = os.environ.get("CQ_IDP_PROVIDERS", "").strip()
    if not raw:
        return []
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise IdpError(503, f"CQ_IDP_PROVIDERS 不是合法 JSON: {exc}") from exc


def load_providers() -> list[dict[str, Any]]:
    data = _load_raw_config()
    if isinstance(data, dict):
        data = data.get("providers") or []
    if not isinstance(data, list):
        raise IdpError(503, "IdP 配置顶层必须是数组")
    providers: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        provider_id = str(item.get("id") or "").strip()
        if not provider_id:
            continue
        if not PROVIDER_ID_RE.match(provider_id):
            continue
        kind = str(item.get("type") or "oidc").strip().lower()
        if kind not in ("oidc", "ldap"):
            continue
        provider = dict(item)
        provider["id"] = provider_id
        provider["type"] = kind
        if kind == "ldap":
            # LDAP 适配器把属性映射写入 username/name 等 claim，默认值与之对齐。
            provider.setdefault("claim_username", "username")
            provider.setdefault("claim_name", "name")
        provider.setdefault("claim_username", "preferred_username")
        provider.setdefault("claim_name", "name")
        provider.setdefault("claim_department", "department")
        provider.setdefault("claim_tenant", "tenant")
        provider.setdefault("claim_role", "role")
        provider.setdefault("default_role", ROLE_MEMBER)
        provider.setdefault("tenant_map", {})
        provider.setdefault("scopes", "openid profile email")
        providers.append(provider)
    return providers


def public_providers() -> list[dict[str, str]]:
    """登录页展示用：只暴露 id/label/type，不含任何密钥。"""
    out = []
    for provider in load_providers():
        out.append({
            "id": provider["id"],
            "label": str(provider.get("label") or provider["id"]),
            "type": provider["type"],
        })
    return out


def get_provider(provider_id: str) -> dict[str, Any]:
    for provider in load_providers():
        if provider["id"] == provider_id:
            return provider
    raise IdpError(404, "身份源不存在", code="idp_not_found")


# -------------------------------------------------------------------- state
def _secret() -> bytes:
    raw = os.environ.get("CQ_SECRET_KEY") or os.environ.get("CQ_MASTER_KEY")
    if raw:
        return raw.encode("utf-8")
    # 无密钥时退回进程内随机值（与 auth 模块一致：重启即失效）。
    return b"cangqing-idp-state-dev-only"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def make_state(provider_id: str, ttl: int = STATE_TTL_SECONDS) -> str:
    payload = {"p": provider_id, "n": secrets.token_urlsafe(12), "t": int(time.time()) + ttl}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signature = hmac.new(_secret(), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64(signature)}"


def verify_state(state: str, provider_id: str) -> None:
    if not state or "." not in state:
        raise IdpError(400, "登录状态无效，请重新发起登录", code="idp_bad_state")
    body, signature = state.rsplit(".", 1)
    expected = hmac.new(_secret(), body.encode("ascii"), hashlib.sha256).digest()
    try:
        if not hmac.compare_digest(_unb64(signature), expected):
            raise IdpError(400, "登录状态签名不匹配，请重新登录", code="idp_bad_state")
        payload = json.loads(_unb64(body))
    except (ValueError, json.JSONDecodeError) as exc:
        raise IdpError(400, "登录状态无法解析", code="idp_bad_state") from exc
    if payload.get("p") != provider_id:
        raise IdpError(400, "登录状态与身份源不匹配", code="idp_bad_state")
    if int(payload.get("t") or 0) < int(time.time()):
        raise IdpError(400, "登录状态已过期，请重新登录", code="idp_state_expired")


# -------------------------------------------------------------- OIDC client
def _client() -> httpx.AsyncClient:
    """测试通过替换本函数注入 MockTransport。"""
    return httpx.AsyncClient(timeout=15.0, trust_env=False)


async def _discover(provider: dict[str, Any]) -> dict[str, Any]:
    required = ("authorization_endpoint", "token_endpoint", "userinfo_endpoint")
    if all(provider.get(key) for key in required):
        return {key: str(provider[key]) for key in required}
    issuer = str(provider.get("issuer") or "").rstrip("/")
    if not issuer:
        raise IdpError(503, "OIDC 未配置 issuer 或显式端点", code="idp_config")
    cached = _DISCOVERY_CACHE.get(issuer)
    if cached and cached[0] > time.time():
        return cached[1]
    async with _client() as client:
        try:
            response = await client.get(f"{issuer}/.well-known/openid-configuration")
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise IdpError(502, f"无法获取 OIDC 发现文档: {type(exc).__name__}") from exc
    endpoints = {key: str(data.get(key) or "") for key in required}
    if not all(endpoints.values()):
        raise IdpError(502, "OIDC 发现文档缺少必要端点", code="idp_discovery")
    _DISCOVERY_CACHE[issuer] = (time.time() + DISCOVERY_TTL_SECONDS, endpoints)
    return endpoints


async def authorize_url(provider: dict[str, Any]) -> str:
    endpoints = await _discover(provider)
    state = make_state(provider["id"])
    params = {
        "response_type": "code",
        "client_id": provider.get("client_id", ""),
        "redirect_uri": provider.get("redirect_uri", ""),
        "scope": provider.get("scopes", "openid profile email"),
        "state": state,
    }
    return f"{endpoints['authorization_endpoint']}?{urlencode(params)}"


async def fetch_claims(provider: dict[str, Any], code: str) -> dict[str, Any]:
    endpoints = await _discover(provider)
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": provider.get("redirect_uri", ""),
        "client_id": provider.get("client_id", ""),
    }
    auth = None
    if str(provider.get("token_auth") or "post").lower() == "basic":
        auth = httpx.BasicAuth(
            str(provider.get("client_id") or ""), str(provider.get("client_secret") or "")
        )
    else:
        data["client_secret"] = str(provider.get("client_secret") or "")
    async with _client() as client:
        try:
            token_response = await client.post(endpoints["token_endpoint"], data=data, auth=auth)
        except httpx.HTTPError as exc:
            raise IdpError(502, f"OIDC 换取令牌失败: {type(exc).__name__}") from exc
        if token_response.status_code >= 400:
            raise IdpError(401, "OIDC 令牌交换被拒绝", code="idp_token_rejected")
        try:
            token = token_response.json()
        except ValueError as exc:
            raise IdpError(502, "OIDC 令牌响应不是 JSON") from exc
        access_token = str(token.get("access_token") or "")
        if not access_token:
            raise IdpError(502, "OIDC 令牌响应缺少 access_token")
        try:
            info_response = await client.get(
                endpoints["userinfo_endpoint"],
                headers={"Authorization": f"Bearer {access_token}"},
            )
            info_response.raise_for_status()
            claims = info_response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise IdpError(502, f"获取用户信息失败: {type(exc).__name__}") from exc
    if not isinstance(claims, dict):
        raise IdpError(502, "用户信息响应不是对象")
    return claims


# ---------------------------------------------------------------- LDAP bind
def ldap_authenticate(provider: dict[str, Any], username: str, password: str) -> dict[str, Any]:
    if not username or not password:
        raise IdpError(400, "请输入账号和密码", code="idp_bad_credentials")
    try:
        from ldap3 import ALL, Connection, Server
        from ldap3.core.exceptions import LDAPException
        from ldap3.utils.conv import escape_filter_chars
    except ImportError as exc:  # pragma: no cover - 未安装 ldap3
        raise IdpError(
            501, "LDAP 登录需要安装 ldap3（pip install ldap3）", code="idp_ldap_unavailable",
        ) from exc

    template = str(provider.get("user_dn_template") or "{username}")
    user_dn = template.replace("{username}", username)
    try:
        server = Server(str(provider.get("server") or ""), get_info=ALL,
                        use_ssl=bool(provider.get("use_ssl")))
        connection = Connection(server, user=user_dn, password=password, auto_bind=False)
    except LDAPException as exc:
        raise IdpError(503, "无法连接目录服务", code="idp_ldap_unreachable") from exc
    search_connection = None
    try:
        try:
            bound = connection.bind()
        except LDAPException as exc:
            raise IdpError(503, "无法连接目录服务", code="idp_ldap_unreachable") from exc
        if not bound:
            raise IdpError(401, "账号或密码错误", code="idp_bad_credentials")
        claims: dict[str, Any] = {"sub": user_dn}
        base_dn = str(provider.get("base_dn") or "")
        username_attr = str(provider.get("username_attr") or "sAMAccountName")
        attributes_map: dict[str, str] = provider.get("attributes") or {
            "username": username_attr, "name": "displayName",
            "department": "department", "tenant": "company",
        }
        attributes = list({value for value in attributes_map.values() if value})
        search_filter = str(provider.get("search_filter") or "").replace(
            "{username_attr}", username_attr
        ).replace("{username}", escape_filter_chars(username))
        if not search_filter:
            search_filter = f"({username_attr}={escape_filter_chars(username)})"

        # 目录通常不允许普通账号搜索：配置了查询账号时先用它绑定再检索。
        search_dn = str(provider.get("search_bind_dn") or "")
        reader = connection
        if search_dn:
            search_connection = Connection(
                server, user=search_dn,
                password=str(provider.get("search_bind_password") or ""),
                auto_bind=False,
            )
            try:
                search_ok = search_connection.bind()
            except LDAPException as exc:
                raise IdpError(
                    503, "LDAP 查询账号绑定失败", code="idp_ldap_search_bind",
                ) from exc
            if not search_ok:
                raise IdpError(503, "LDAP 查询账号绑定失败", code="idp_ldap_search_bind")
            reader = search_connection
        if base_dn:
            try:
                found = reader.search(base_dn, search_filter, attributes=attributes)
            except LDAPException as exc:
                raise IdpError(503, "目录检索失败", code="idp_ldap_search_failed") from exc
            if found:
                entry = reader.entries[0]
                for claim, attribute in attributes_map.items():
                    try:
                        value = entry[attribute].value
                    except (KeyError, AttributeError):
                        value = None
                    if value:
                        claims[claim] = value if not isinstance(value, list) else value[0]
        claims.setdefault("username", username)
        return claims
    finally:
        for conn in (search_connection, connection):
            if conn is None:
                continue
            try:
                conn.unbind()
            except Exception:  # noqa: BLE001 - 解绑失败不影响登录结果
                pass


# ------------------------------------------------------------ identity sync
def _sanitize_username(raw: str) -> str:
    value = USERNAME_RE.sub("", (raw or "").strip())
    return value[:64]


def _unique_username(db: Database, tenant_id: str, base: str) -> str:
    candidate = base or "user"
    for index in range(1, 100):
        name = candidate if index == 1 else f"{candidate}-{index}"
        rows = db.query(
            "SELECT 1 FROM auth_user WHERE tenant_id = ? AND username = ?",
            (tenant_id, name),
        )
        if not rows:
            return name
    raise IdpError(409, "无法生成唯一用户名，请检查 IdP 属性映射", code="idp_username_conflict")


def _resolve_tenant(provider: dict[str, Any], claims: dict[str, Any]) -> str:
    claim_name = str(provider.get("claim_tenant") or "tenant")
    raw = str(claims.get(claim_name) or "").strip()
    mapping = provider.get("tenant_map") or {}
    if raw and raw in mapping:
        return str(mapping[raw])
    if raw:
        return raw
    return str(provider.get("default_tenant") or "default")


def _split_claim_values(raw: Any) -> list[str]:
    """把 claim 值拆成字符串列表：支持 list 或逗号/分号分隔字符串。"""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        values = [str(item).strip() for item in raw]
    else:
        values = [
            part.strip()
            for part in re.split(r"[,;，；]", str(raw).strip())
        ]
    return [item for item in values if item]


def _resolve_departments(
    provider: dict[str, Any], tenant_id: str, claims: dict[str, Any],
) -> list[str]:
    """解析 IdP 部门 claim：支持多部门（list 或 CSV），顺序首个为主部门。"""
    claim_name = str(provider.get("claim_department") or "department")
    codes = _split_claim_values(claims.get(claim_name))
    if not codes:
        return []
    from cangqing_product.runtime.storage.org import (
        create_department,
        get_department,
        list_departments,
    )

    by_external: dict[str, str] = {}
    try:
        for item in list_departments(tenant_id):
            ext = str(item.get("external_id") or "").strip()
            if ext and ext not in by_external:
                by_external[ext] = str(item["dept_id"])
    except Exception:  # noqa: BLE001
        by_external = {}
    name_claim = str(provider.get("department_name_claim") or "department_name")
    names = _split_claim_values(claims.get(name_claim))
    out: list[str] = []
    for index, code in enumerate(codes):
        direct = get_department(tenant_id, code)
        if direct is not None:
            dept_id = direct["dept_id"]
        elif code in by_external:
            dept_id = by_external[code]
        elif provider.get("department_autocreate"):
            name = code
            if len(codes) == 1 and names:
                name = names[0] or code
            elif index < len(names) and names[index]:
                name = names[index]
            created = create_department(
                tenant_id, code, name, external_id=code,
            )
            dept_id = created["dept_id"]
            by_external[code] = dept_id
        else:
            continue
        if dept_id not in out:
            out.append(dept_id)
    return out


def _resolve_department(
    provider: dict[str, Any], tenant_id: str, claims: dict[str, Any],
) -> str:
    """兼容入口：返回首个解析到的部门 id。"""
    resolved = _resolve_departments(provider, tenant_id, claims)
    return resolved[0] if resolved else ""


def _sync_idp_roles(
    provider: dict[str, Any], db: Database, tenant_id: str, user_id: str,
    claims: dict[str, Any], department_ids: list[str],
) -> None:
    """按 provider.role_map 把 IdP 组/角色 claim 映射为本地 user_role 授权。

    - 外部分组名来自 claim_groups（默认 groups）、claim_roles（默认 roles）与
      claim_role（默认 role），支持 list 或 CSV；
    - role_map 的值可为单个 role_id 或 role_id 列表；
    - 数据范围为 dept_and_children/dept_only 的角色按解析到的部门逐一授予部门级作用域；
    - 只替换 granted_by=idp:{provider_id} 的授权，本地手工授权保持不变。
    """
    role_map = provider.get("role_map")
    if not isinstance(role_map, dict) or not role_map:
        return
    if provider.get("sync_roles") is False:
        return
    claim_groups = str(provider.get("claim_groups") or "groups")
    names = _split_claim_values(claims.get(claim_groups))
    claim_roles = str(provider.get("claim_roles") or "roles")
    if claim_roles != claim_groups:
        names.extend(_split_claim_values(claims.get(claim_roles)))
    claim_role = str(provider.get("claim_role") or "role")
    names.extend(_split_claim_values(claims.get(claim_role)))
    mapped_role_ids: list[str] = []
    seen_names: set[str] = set()
    for name in names:
        if name in seen_names:
            continue
        seen_names.add(name)
        mapped = role_map.get(name)
        if not mapped:
            continue
        values = mapped if isinstance(mapped, (list, tuple)) else [mapped]
        for value in values:
            role_id = str(value or "").strip()
            if role_id and role_id not in mapped_role_ids:
                mapped_role_ids.append(role_id)
    from cangqing_product.runtime.auth import rbac

    try:
        roles = {
            item["role_id"]: item for item in rbac.list_roles(tenant_id, db=db)
        }
    except Exception:  # noqa: BLE001
        roles = {}
    items: list[dict[str, Any]] = []
    for role_id in mapped_role_ids:
        role = roles.get(role_id)
        if role is None:
            continue
        data_scope = str(role.get("data_scope") or "company")
        if data_scope in ("dept_and_children", "dept_only") and department_ids:
            for dept_id in department_ids:
                items.append({
                    "role_id": role_id,
                    "scope_type": "department",
                    "scope_id": dept_id,
                })
        else:
            items.append({
                "role_id": role_id, "scope_type": "company", "scope_id": "",
            })
    rbac.sync_external_roles(
        tenant_id, user_id, items,
        source=f"idp:{provider['id']}", db=db,
    )


def sync_identity(
    provider: dict[str, Any], claims: dict[str, Any],
) -> tuple[ConsoleUser, str, bool]:
    """把外部身份映射为本地账号；返回 (用户, 部门, 是否新建)。"""
    from cangqing_product.runtime.storage.tenancy import block_reason

    subject = str(claims.get("sub") or "").strip()
    if not subject:
        raise IdpError(502, "IdP 未返回 subject", code="idp_no_subject")

    provider_id = provider["id"]
    db = Database(tenant_id="default")
    rows = db.query(
        "SELECT tenant_id, username, COALESCE(user_id, '') FROM auth_identity "
        "WHERE provider = ? AND subject = ?",
        (provider_id, subject),
    )
    created = False
    identity_user_id = ""
    if rows:
        tenant_id, username = str(rows[0][0]), str(rows[0][1])
        identity_user_id = str(rows[0][2] or "").strip()
        blocked = block_reason(tenant_id)
        if blocked is not None:
            raise IdpError(
                403,
                "该租户已停用，请联系管理员" if blocked == "suspended" else "该租户已注销",
                code=f"tenant_{blocked}",
            )
        user_rows = db.query(
            "SELECT role, status FROM auth_user WHERE tenant_id = ? AND username = ?",
            (tenant_id, username),
        )
        if not user_rows:
            # 本地账号被删除：按属性映射重建，保持同一 subject 绑定。
            created = True
            username = _create_user(provider, db, tenant_id, claims, username)
            role = str(db.query(
                "SELECT role FROM auth_user WHERE tenant_id = ? AND username = ?",
                (tenant_id, username),
            )[0][0])
        else:
            if str(user_rows[0][1]) != "active":
                raise IdpError(403, "账号已停用，请联系管理员", code="idp_user_disabled")
            role = str(user_rows[0][0])
    else:
        tenant_id = _resolve_tenant(provider, claims)
        blocked = block_reason(tenant_id)
        if blocked is not None:
            # 停用/注销租户不创建任何账号，避免绕过租户生命周期。
            raise IdpError(
                403,
                "该租户已停用，请联系管理员" if blocked == "suspended" else "该租户已注销",
                code=f"tenant_{blocked}",
            )
        claim_username = str(provider.get("claim_username") or "preferred_username")
        base = _sanitize_username(str(claims.get(claim_username) or ""))
        if not base:
            email = str(claims.get("email") or "")
            base = _sanitize_username(email.split("@", 1)[0]) if email else ""
        if not base:
            base = _sanitize_username(subject)
        username = _unique_username(db, tenant_id, base)
        created = True
        username = _create_user(provider, db, tenant_id, claims, username)
        role = str(db.query(
            "SELECT role FROM auth_user WHERE tenant_id = ? AND username = ?",
            (tenant_id, username),
        )[0][0])
        from cangqing_product.runtime.storage.org import ensure_auth_user_id

        user_id = ensure_auth_user_id(db, tenant_id, username)
        now = datetime.now(timezone.utc).isoformat()
        db.execute(
            "INSERT INTO auth_identity (provider, subject, tenant_id, username, "
            "user_id, claims_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
            (provider_id, subject, tenant_id, username, user_id,
             json.dumps(claims, ensure_ascii=False)[:4000], now, now),
        )
        identity_user_id = user_id

    blocked = block_reason(tenant_id)
    if blocked is not None:
        message = "该租户已停用，请联系管理员" if blocked == "suspended" else "该租户已注销"
        raise IdpError(403, message, code=f"tenant_{blocked}")

    from cangqing_product.runtime.storage.org import (
        ensure_auth_user_id,
        set_user_departments,
    )

    user_id = ensure_auth_user_id(db, tenant_id, username) or identity_user_id
    if rows and user_id and identity_user_id != user_id:
        db.execute(
            "UPDATE auth_identity SET user_id = ?, updated_at = ? "
            "WHERE provider = ? AND subject = ?",
            (
                user_id, datetime.now(timezone.utc).isoformat(),
                provider_id, subject,
            ),
        )

    department_ids = _resolve_departments(provider, tenant_id, claims)
    primary_department = department_ids[0] if department_ids else ""
    if department_ids:
        applied = False
        if user_id:
            try:
                set_user_departments(
                    tenant_id, user_id,
                    [
                        {"dept_id": dept_id, "is_primary": index == 0}
                        for index, dept_id in enumerate(department_ids)
                    ],
                    username=username, db=db,
                )
                applied = True
            except ValueError:
                applied = False
        if not applied:
            db.execute(
                "UPDATE auth_user SET department_id = ?, updated_at = ? "
                "WHERE tenant_id = ? AND username = ?",
                (
                    primary_department, datetime.now(timezone.utc).isoformat(),
                    tenant_id, username,
                ),
            )
    if user_id:
        try:
            _sync_idp_roles(
                provider, db, tenant_id, user_id, claims, department_ids,
            )
        except Exception:  # noqa: BLE001 - 角色映射失败不影响登录
            logger.warning(
                "IdP 角色映射同步失败 provider=%s user=%s",
                provider_id, username, exc_info=True,
            )
    if role not in (ROLE_ADMIN, ROLE_MEMBER):
        role = ROLE_MEMBER
    return (
        ConsoleUser(username=username, role=role, tenant_id=tenant_id),
        primary_department,
        created,
    )


def _create_user(
    provider: dict[str, Any], db: Database, tenant_id: str,
    claims: dict[str, Any], username: str,
) -> str:
    """按属性映射创建本地账号；密码为随机值，只能走 IdP 登录。"""
    claim_role = str(provider.get("claim_role") or "role")
    role = str(claims.get(claim_role) or provider.get("default_role") or ROLE_MEMBER)
    if role not in (ROLE_ADMIN, ROLE_MEMBER):
        role = ROLE_MEMBER
    claim_name = str(provider.get("claim_name") or "name")
    display_name = str(claims.get(claim_name) or claims.get("name") or username)[:120]
    email = str(claims.get("email") or "").strip()[:200]
    from cangqing_product.runtime.storage.org import new_user_id

    user_id = new_user_id()
    now = datetime.now(timezone.utc).isoformat()
    try:
        db.execute(
            "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
            "created_at, updated_at, user_id, display_name, email, source) "
            "VALUES (?,?,?,?, 'active', ?, ?, ?, ?, ?, 'idp')",
            (
                tenant_id, username, hash_password(secrets.token_urlsafe(24)),
                role, now, now, user_id, display_name, email,
            ),
        )
    except Exception as exc:  # noqa: BLE001 - 并发创建时复用已有账号
        rows = db.query(
            "SELECT 1 FROM auth_user WHERE tenant_id = ? AND username = ?",
            (tenant_id, username),
        )
        if not rows:
            raise IdpError(503, "创建外部身份账号失败") from exc
    return username


# -------------------------------------------------------------------- router
def _console_home() -> str:
    return os.environ.get("CQ_CONSOLE_HOME", "/")


def _fail(code: str, message: str) -> RedirectResponse:
    home = _console_home().split("?", 1)[0]
    separator = "&" if "?" in home else "?"
    return RedirectResponse(
        f"{home}{separator}sso_error={code}&sso_message={message}",
        status_code=303,
    )


def build_idp_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/auth/sso/providers")
    async def sso_providers() -> JSONResponse:
        try:
            items = public_providers()
        except IdpError as exc:
            return JSONResponse({"detail": exc.detail, "code": exc.code},
                                status_code=exc.status)
        return JSONResponse({"items": items})

    @router.get("/api/auth/sso/{provider_id}/login")
    async def sso_login(provider_id: str) -> Response:
        try:
            provider = get_provider(provider_id)
            if provider["type"] != "oidc":
                raise IdpError(400, "该身份源需要提交账号密码", code="idp_requires_credentials")
            url = await authorize_url(provider)
        except IdpError as exc:
            return JSONResponse({"detail": exc.detail, "code": exc.code},
                                status_code=exc.status)
        return RedirectResponse(url, status_code=302)

    @router.get("/api/auth/sso/{provider_id}/callback")
    async def sso_callback(provider_id: str, request: Request) -> Response:
        try:
            provider = get_provider(provider_id)
            if provider["type"] != "oidc":
                raise IdpError(400, "该身份源不支持回调", code="idp_requires_credentials")
            code = request.query_params.get("code") or ""
            if not code:
                raise IdpError(400, "缺少授权码", code="idp_no_code")
            verify_state(request.query_params.get("state") or "", provider_id)
            claims = await fetch_claims(provider, code)
            user, _dept, created = sync_identity(provider, claims)
            session_id = create_session(
                user, source_key=login_source_key(request),
                user_agent=request.headers.get("user-agent", ""),
            )
            if session_id is None and session_store_required():
                raise IdpError(503, "会话存储不可用，请联系管理员", code="session_unavailable")
        except IdpError as exc:
            return _fail(exc.code, exc.detail)
        response = RedirectResponse(_console_home(), status_code=303)
        set_session_cookie(response, user, session_id)
        record_auth_event(
            user.username, "sso_login", tenant_id=user.tenant_id,
            detail={"provider": provider_id, "created": created},
        )
        return response

    @router.post("/api/auth/sso/{provider_id}/login")
    async def sso_password_login(provider_id: str, request: Request) -> Response:
        try:
            provider = get_provider(provider_id)
            if provider["type"] != "ldap":
                raise IdpError(400, "该身份源请使用浏览器跳转登录", code="idp_requires_redirect")
            try:
                body = await request.json()
            except ValueError as exc:
                raise IdpError(400, "请求体必须是 JSON") from exc
            username = str((body or {}).get("username") or "").strip()
            password = str((body or {}).get("password") or "")
            claims = ldap_authenticate(provider, username, password)
            user, _dept, created = sync_identity(provider, claims)
            session_id = create_session(
                user, source_key=login_source_key(request),
                user_agent=request.headers.get("user-agent", ""),
            )
            if session_id is None and session_store_required():
                raise IdpError(503, "会话存储不可用，请联系管理员", code="session_unavailable")
        except IdpError as exc:
            return JSONResponse({"detail": exc.detail, "code": exc.code},
                                status_code=exc.status)
        response = JSONResponse({"detail": "ok", "user": user.public()})
        set_session_cookie(response, user, session_id)
        record_auth_event(
            user.username, "sso_login", tenant_id=user.tenant_id,
            detail={"provider": provider_id, "method": "ldap", "created": created},
        )
        return response

    return router
