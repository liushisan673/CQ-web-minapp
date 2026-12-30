"""W6/B8-2 · 平台 MCP 管理（第一版仅 HTTP(S)/SSE + 域名白名单 + SSRF 防护）。

- 运营端 ``/api/ops/mcp/profiles*``（ops.mcp.read / ops.mcp.manage /
  ops.mcp.emergency_manage）；凭证复用 ``mcp_connector`` 密文（env/headers 经
  ``CredentialCipher`` 加密），只写不回显，不进 DOM/日志/审计详情/URL；
- 第一版不开放 stdio/本地命令/任意 URL/IP：必须 http(s) 或 sse + 域名白名单
  （全局 ``CQ_MCP_ALLOWED_DOMAINS`` 与 profile 配置取并集）+ DNS 解析校验，
  拒绝 IP 直连/回环/私网/链路本地/云元数据地址；重定向逐跳校验；
- 发布/暂停/恢复/下架/紧急停用与解除、修订记录；紧急停用独立权限且解除后
  不自动上架（listing_status 暂停）；
- 消费端不展示 MCP 配置；仅提供平台 MCP 列表与授权/撤销最小接口（按需），
  工具调用统一走服务端白名单/策略/参数校验与审计（``mcp_invocation_log``）。
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import socket
import time
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cangqing_product.ops import _ops_db
from cangqing_product.ops_write import (
    audit,
    error_response,
    guard,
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

TRANSFORTS = ("http", "sse")
AUTH_MODES = ("none", "header", "env")
LISTING_STATUSES = ("draft", "published", "paused", "delisted")
VISIBLE_CLIENTS = ("web", "miniapp", "wechat_channel")
TOOL_POLICY_KEYS = frozenset({
    "denied_tools", "require_confirm_tools", "timeout_seconds",
    "max_calls_per_minute", "read_only_tools",
})
CONNECTOR_ENV_PREFIX = "CQ_STORAGE_MCP_"


class McpValidationError(Exception):
    def __init__(self, message: str, code: str = "invalid_mcp_config") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def _global_allowed_domains() -> list[str]:
    import os

    raw = str(os.environ.get("CQ_MCP_ALLOWED_DOMAINS", "") or "")
    return [item.strip().lower().lstrip(".") for item in raw.split(",") if item.strip()]


def _normalize_domains(values: Any) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        raise McpValidationError("allowed_domains 须为字符串数组")
    out: list[str] = []
    for item in values:
        if not isinstance(item, str):
            raise McpValidationError("allowed_domains 须为字符串数组")
        domain = item.strip().lower().rstrip(".").lstrip(".")
        if not domain or "/" in domain or ":" in domain or " " in domain:
            raise McpValidationError("allowed_domains 仅允许域名（不含协议/端口/路径）")
        if len(domain) > 253:
            raise McpValidationError("allowed_domains 域名过长")
        out.append(domain)
    return list(dict.fromkeys(out))


def _default_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr and isinstance(sockaddr[0], str):
            addresses.append(sockaddr[0])
    return addresses


_BLOCKED_HOST_NAMES = (
    "localhost", "metadata.google.internal", "metadata", "instance-data",
)
_BLOCKED_HOST_SUFFIXES = (".local", ".internal", ".localhost", ".home.arpa")


def _resolve_host(
    host: str, port: int, resolver: Callable[[str, int], list[str]] | None,
) -> list[str]:
    fn = resolver or _default_resolver
    try:
        addresses = fn(host, port)
    except Exception as exc:  # noqa: BLE001
        raise McpValidationError("端点域名解析失败", "dns_resolution_failed") from exc
    if not addresses:
        raise McpValidationError("端点域名未解析到可用地址", "dns_resolution_failed")
    return [str(item) for item in addresses]


def validate_mcp_endpoint(
    url: str,
    allowed_domains: Any = None,
    *,
    resolver: Callable[[str, int], list[str]] | None = None,
    require_ip_check: bool = True,
) -> dict[str, Any]:
    """校验 MCP 端点：仅 http(s)+域名白名单+禁止私网/IP/回环/元数据。"""
    raw = str(url or "").strip()
    if not raw or len(raw) > 2048:
        raise McpValidationError("endpoint_url 不能为空且长度不超过 2048")
    parts = urlsplit(raw)
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise McpValidationError("MCP 端点仅支持 http(s)", "mcp_transport_not_allowed")
    if parts.username or parts.password:
        raise McpValidationError("端点 URL 不允许包含账号密码", "mcp_url_userinfo_forbidden")
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise McpValidationError("端点缺少主机名", "mcp_invalid_endpoint")
    if host in _BLOCKED_HOST_NAMES or any(host.endswith(s) for s in _BLOCKED_HOST_SUFFIXES):
        raise McpValidationError("不允许访问本机/内网/元数据域名", "mcp_endpoint_blocked")
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        raise McpValidationError("第一版禁止 IP 直连（仅允许域名白名单）", "mcp_ip_literal_forbidden")
    try:
        port = int(parts.port or (443 if scheme == "https" else 80))
    except ValueError as exc:
        raise McpValidationError("端点端口不合法", "mcp_invalid_endpoint") from exc
    if port <= 0 or port > 65535:
        raise McpValidationError("端点端口不合法", "mcp_invalid_endpoint")

    profile_domains = _normalize_domains(allowed_domains)
    global_domains = _global_allowed_domains()
    whitelist = list(dict.fromkeys([*global_domains, *profile_domains]))
    if not whitelist:
        raise McpValidationError(
            "尚未配置 MCP 域名白名单（CQ_MCP_ALLOWED_DOMAINS 或 profile allowed_domains）",
            "mcp_domain_whitelist_empty",
        )
    matched = any(host == d or host.endswith("." + d) for d in whitelist)
    if not matched:
        raise McpValidationError("端点域名不在允许的域名白名单内", "mcp_domain_not_allowed")

    resolved_ips: list[str] = []
    if require_ip_check:
        for ip_text in _resolve_host(host, port, resolver):
            try:
                ip = ipaddress.ip_address(ip_text)
            except ValueError as exc:
                raise McpValidationError("域名解析结果不合法", "mcp_dns_invalid") from exc
            if (
                ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_multicast or ip.is_reserved or ip.is_unspecified
            ):
                raise McpValidationError(
                    "端点解析结果包含内网/回环/保留地址，已拦截（SSRF 防护）",
                    "mcp_endpoint_private_address",
                )
            resolved_ips.append(str(ip))
    return {
        "host": host,
        "scheme": scheme,
        "port": port,
        "normalized_url": raw.rstrip("/"),
        "allowed_domains": whitelist,
        "resolved_ips": resolved_ips,
    }


def validate_redirect(location: str, allowed_domains: Any, *, resolver=None) -> dict[str, Any]:
    return validate_mcp_endpoint(location, allowed_domains, resolver=resolver)


def _policy_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    keys = (
        "profile_id", "tenant_id", "connector_name", "display_name", "description",
        "category", "transport_type", "endpoint_url", "auth_mode",
        "allowed_domains_json", "visible_clients_json", "allowed_tools_json",
        "tool_policy_json", "listing_status", "safety_status", "version",
        "published_by", "published_at", "suspended_at", "suspended_reason",
        "created_by", "updated_by", "created_at", "updated_at",
    )
    item = dict(zip(keys, row))
    allowed_domains = json_load(item.pop("allowed_domains_json", "[]"), [])
    visible = json_load(item.pop("visible_clients_json", "[]"), [])
    tools = json_load(item.pop("allowed_tools_json", "[]"), [])
    policy = json_load(item.pop("tool_policy_json", "{}"), {})
    item["allowed_domains"] = allowed_domains
    item["visible_clients"] = visible
    item["allowed_tools"] = tools
    item["tool_policy"] = policy
    item["version"] = int(item.get("version") or 1)
    return item


_MCP_COLUMNS = (
    "profile_id, tenant_id, connector_name, display_name, description, category, "
    "transport_type, endpoint_url, auth_mode, allowed_domains_json, visible_clients_json, "
    "allowed_tools_json, tool_policy_json, listing_status, safety_status, version, "
    "published_by, published_at, suspended_at, suspended_reason, created_by, updated_by, "
    "created_at, updated_at"
)


def _validate_tools_and_policy(tools: Any, policy: Any) -> tuple[list[str], dict[str, Any]]:
    if tools is None:
        tool_list: list[str] = []
    elif isinstance(tools, list):
        tool_list = []
        for item in tools:
            if not isinstance(item, str) or not item.strip() or len(item.strip()) > 128:
                raise McpValidationError("allowed_tools 须为 1-128 字符工具名数组")
            tool_list.append(item.strip())
        tool_list = list(dict.fromkeys(tool_list))
    else:
        raise McpValidationError("allowed_tools 须为数组")
    if policy is None:
        policy_obj: dict[str, Any] = {}
    elif isinstance(policy, dict):
        unknown = set(policy.keys()) - TOOL_POLICY_KEYS
        if unknown:
            raise McpValidationError(f"tool_policy 含不支持键：{', '.join(sorted(unknown))}")
        policy_obj = {}
        for key in ("denied_tools", "require_confirm_tools", "read_only_tools"):
            if key in policy:
                value = policy[key]
                if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
                    raise McpValidationError(f"tool_policy.{key} 须为字符串数组")
                policy_obj[key] = [x.strip() for x in value if x.strip()]
        for key in ("timeout_seconds", "max_calls_per_minute"):
            if key in policy:
                value = policy[key]
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise McpValidationError(f"tool_policy.{key} 须为数字")
                if value <= 0 or value > 3600:
                    raise McpValidationError(f"tool_policy.{key} 超出范围")
                policy_obj[key] = int(value)
    else:
        raise McpValidationError("tool_policy 须为对象")
    return tool_list, policy_obj


def _credential_summary(db: Any, tenant: str, connector_name: str) -> dict[str, Any]:
    try:
        from cangqing_product.runtime.connectors.store import ConnectorStore

        store = ConnectorStore(db, tenant_id=tenant)
        item = store.get(connector_name)
    except Exception:  # noqa: BLE001
        item = None
    if not item:
        return {
            "configured": False, "env_keys": [], "header_keys": [],
            "credential_keys": [], "updated_at": "", "connector_enabled": False,
        }
    keys = sorted(set(item.get("env_keys") or []) | set(item.get("header_keys") or []))
    return {
        "configured": bool(keys),
        "env_keys": list(item.get("env_keys") or []),
        "header_keys": list(item.get("header_keys") or []),
        "credential_keys": keys,
        "updated_at": str(item.get("updated_at") or ""),
        "connector_enabled": bool(item.get("enabled")),
    }


def _store_credentials(
    db: Any, tenant: str, *, connector_name: str, transport: str, endpoint_url: str,
    timeout_seconds: float = 30.0, headers: dict[str, str] | None = None,
    env: dict[str, str] | None = None, enabled: bool = False,
) -> None:
    from cangqing_product.runtime.connectors.store import ConnectorStore
    from cangqing_product.runtime.connectors.base import ConnectorError

    store = ConnectorStore(db, tenant_id=tenant)
    try:
        store.upsert(
            name=connector_name,
            transport=transport,
            url=endpoint_url,
            headers=headers,
            env=env,
            enabled=enabled,
            timeout_seconds=timeout_seconds,
        )
    except ConnectorError as exc:
        raise McpValidationError(str(exc), "mcp_connector_invalid") from exc


def _revision_insert(
    db: Any, *, profile_id: str, tenant: str, version_no: int, action: str,
    snapshot: dict[str, Any], operator: str, reason: str,
) -> None:
    db.execute(
        "INSERT INTO ops_mcp_profile_revision "
        "(revision_id, profile_id, tenant_id, version_no, action, snapshot_json, operator, reason, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (new_id(), profile_id, tenant, int(version_no), action, json_dump(snapshot),
         operator, reason[:500], now_iso()),
    )


def _probe_headers(db: Any, tenant: str, connector_name: str) -> dict[str, str]:
    """仅服务端探活/连接器使用，绝不返回/记录到响应或审计。"""
    try:
        rows = db.query(
            "SELECT headers_cipher FROM mcp_connector WHERE tenant_id = ? AND name = ? LIMIT 1",
            (tenant, connector_name),
        )
    except Exception:  # noqa: BLE001
        return {}
    if not rows or not rows[0][0]:
        return {}
    try:
        from cangqing_product.runtime.channels.config import CredentialCipher

        data = CredentialCipher().unseal(str(rows[0][0]))
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


async def probe_mcp_endpoint(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout_seconds: float = 10.0,
    allowed_domains: Any = None,
    resolver: Callable[[str, int], list[str]] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        info = validate_mcp_endpoint(url, allowed_domains, resolver=resolver)
    except McpValidationError as exc:
        return {"ok": False, "code": exc.code, "message": exc.message,
                "latency_ms": int((time.perf_counter() - started) * 1000)}
    req_headers = {"accept": "text/event-stream, application/json"}
    for key, value in (headers or {}).items():
        req_headers[str(key)] = str(value)
    try:
        async with httpx.AsyncClient(
            timeout=min(max(timeout_seconds, 0.5), 30.0),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        ) as client:
            resp = await client.get(info["normalized_url"], headers=req_headers)
            if resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get("location", "")
                if not location:
                    return {"ok": False, "code": "redirect_without_location",
                            "message": "端点返回无目标重定向", "latency_ms": int((time.perf_counter() - started) * 1000)}
                validate_redirect(location, allowed_domains, resolver=resolver)
                return {"ok": False, "code": "redirect_not_followed",
                        "message": "端点发生重定向（已校验目标域名，探活不跟随重定向）",
                        "status_code": resp.status_code,
                        "latency_ms": int((time.perf_counter() - started) * 1000)}
            ok = 200 <= resp.status_code < 400 or resp.status_code in (401, 403, 405)
            return {
                "ok": bool(ok),
                "status_code": resp.status_code,
                "message": "服务端探活完成（未回显响应正文与凭据）" if ok else "端点返回异常状态码",
                "code": "" if ok else "unexpected_status",
                "latency_ms": int((time.perf_counter() - started) * 1000),
            }
    except McpValidationError as exc:
        return {"ok": False, "code": exc.code, "message": exc.message,
                "latency_ms": int((time.perf_counter() - started) * 1000)}
    except Exception:  # noqa: BLE001 - 错误中性化，不泄露端点/凭证
        return {"ok": False, "code": "unreachable",
                "message": "端点暂不可达或超时（不展示内部端点与凭证）",
                "latency_ms": int((time.perf_counter() - started) * 1000)}


def create_ops_mcp_router(
    *,
    resolver: Callable[[str, int], list[str]] | None = None,
    probe_transport: httpx.AsyncBaseTransport | None = None,
) -> APIRouter:
    router = APIRouter()

    @router.get("/api/ops/mcp/meta")
    async def ops_mcp_meta(request: Request) -> JSONResponse:
        with _ops_db() as db:
            _context, error = guard(db, request, "ops.mcp.read")
            if error is not None:
                return error
            return JSONResponse({
                "transports": list(TRANSFORTS),
                "auth_modes": list(AUTH_MODES),
                "listing_statuses": list(LISTING_STATUSES),
                "visible_clients": list(VISIBLE_CLIENTS),
                "tool_policy_keys": sorted(TOOL_POLICY_KEYS),
                "global_allowed_domains": _global_allowed_domains(),
                "transport_note": "第一版仅支持 HTTP(S)/SSE 远程连接，不开放 stdio/本地命令/IP 直连；域名白名单 + SSRF 防护。",
                "credentials_note": "凭证（headers/env）只写不回显，服务端加密保存，仅展示已配置与字段名。",
            })

    def _profile_response(db: Any, tenant: str, row: tuple[Any, ...]) -> dict[str, Any]:
        item = _policy_dict(row)
        item["credentials"] = _credential_summary(db, tenant, item["connector_name"])
        return item

    @router.get("/api/ops/mcp/profiles")
    async def ops_list_profiles(
        request: Request, listing_status: str = "", safety_status: str = "", q: str = "",
    ) -> JSONResponse:
        with _ops_db() as db:
            _context, error = guard(db, request, "ops.mcp.read")
            if error is not None:
                return error
            clauses = ["tenant_id = ?"]
            params: list[Any] = [db.tenant_id]
            if listing_status:
                clauses.append("listing_status = ?")
                params.append(listing_status)
            if safety_status:
                clauses.append("safety_status = ?")
                params.append(safety_status)
            if str(q or "").strip():
                clauses.append("(display_name LIKE ? OR connector_name LIKE ? OR category LIKE ?)")
                like = f"%{str(q).strip()}%"
                params.extend([like, like, like])
            rows = db.query(
                f"SELECT {_MCP_COLUMNS} FROM ops_mcp_profile WHERE {' AND '.join(clauses)} "
                "ORDER BY updated_at DESC, profile_id ASC",
                tuple(params),
            )
            items = [_profile_response(db, db.tenant_id, row) for row in rows]
            return JSONResponse({"items": items, "total": len(items)})

    @router.post("/api/ops/mcp/profiles")
    async def ops_create_profile(request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(db, request, "ops.mcp.manage", reauth=True)
            if error is not None:
                return error
            idem = idem_key(request)
            cached = idem_get(db, idem, "ops.mcp.profile_create", "mcp_profile")
            if cached is not None:
                return JSONResponse(cached)
            body = await read_json(request)
            display_name = str(body.get("display_name") or "").strip()
            if not display_name or len(display_name) > 100:
                return error_response("display_name 须为 1-100 字符")
            connector_name = str(body.get("connector_name") or "").strip() or f"mcp-{new_id()[:8]}"
            transport = str(body.get("transport_type") or "sse").strip().lower()
            if transport not in TRANSFORTS:
                return error_response("第一版仅支持 http/sse（不开放 stdio/本地命令）",
                                      code="mcp_transport_not_allowed")
            auth_mode = str(body.get("auth_mode") or "none").strip().lower()
            if auth_mode not in AUTH_MODES:
                return error_response("auth_mode 仅支持 none|header|env")
            endpoint_url = str(body.get("endpoint_url") or "").strip()
            allowed_domains = _normalize_domains(body.get("allowed_domains") or [])
            try:
                info = validate_mcp_endpoint(endpoint_url, allowed_domains, resolver=resolver)
            except McpValidationError as exc:
                return error_response(exc.message, code=exc.code)
            visible = body.get("visible_clients")
            if visible is None:
                visible = []
            if not isinstance(visible, list) or any(v not in VISIBLE_CLIENTS for v in visible):
                return error_response(f"visible_clients 仅支持：{'|'.join(VISIBLE_CLIENTS)}")
            try:
                tools, policy = _validate_tools_and_policy(
                    body.get("allowed_tools"), body.get("tool_policy"),
                )
            except McpValidationError as exc:
                return error_response(exc.message, code=exc.code)
            headers = body.get("headers")
            env = body.get("env")
            if headers is not None and not isinstance(headers, dict):
                return error_response("headers 须为对象（仅写入）")
            if env is not None and not isinstance(env, dict):
                return error_response("env 须为对象（仅写入）")
            profile_id = new_id()
            now = now_iso()
            try:
                db.execute(
                    "INSERT INTO ops_mcp_profile "
                    "(profile_id, tenant_id, connector_name, display_name, description, category, "
                    "transport_type, endpoint_url, auth_mode, allowed_domains_json, visible_clients_json, "
                    "allowed_tools_json, tool_policy_json, listing_status, safety_status, version, "
                    "created_by, updated_by, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        profile_id, db.tenant_id, connector_name, display_name,
                        str(body.get("description") or "")[:1000],
                        str(body.get("category") or "")[:64], transport,
                        info["normalized_url"], auth_mode, json_dump(allowed_domains),
                        json_dump(visible), json_dump(tools), json_dump(policy),
                        "draft", "normal", 1, context["account"]["username"],
                        context["account"]["username"], now, now,
                    ),
                )
            except Exception as exc:  # noqa: BLE001
                return error_response("连接器名称已存在或不合法", code="mcp_profile_conflict", status_code=409)
            if headers or env:
                try:
                    _store_credentials(
                        db, db.tenant_id, connector_name=connector_name,
                        transport=transport, endpoint_url=info["normalized_url"],
                        timeout_seconds=float(policy.get("timeout_seconds") or 30.0),
                        headers={str(k): str(v) for k, v in (headers or {}).items()} or None,
                        env={str(k): str(v) for k, v in (env or {}).items()} or None,
                        enabled=False,
                    )
                except McpValidationError as exc:
                    db.execute("DELETE FROM ops_mcp_profile WHERE profile_id = ?", (profile_id,))
                    return error_response(exc.message, code=exc.code)
            rows = db.query(
                f"SELECT {_MCP_COLUMNS} FROM ops_mcp_profile WHERE profile_id = ? AND tenant_id = ?",
                (profile_id, db.tenant_id),
            )
            item = _profile_response(db, db.tenant_id, rows[0])
            snapshot = {k: v for k, v in item.items() if k != "credentials"}
            _revision_insert(
                db, profile_id=profile_id, tenant=db.tenant_id, version_no=1,
                action="create", snapshot=snapshot,
                operator=context["account"]["username"], reason=reason,
            )
            audit_response = {
                "profile_id": profile_id, "connector_name": connector_name,
                "display_name": display_name, "transport_type": transport,
                "listing_status": "draft", "safety_status": "normal",
                "credential_keys": item["credentials"]["credential_keys"],
            }
            audit(db, request, context, action="ops.mcp.profile_create",
                  target_type="mcp_profile", target_id=profile_id, reason=reason,
                  after=audit_response)
            response = {"profile": item}
            idem_put(db, idem, "ops.mcp.profile_create", "mcp_profile", response)
            return JSONResponse(response)

    @router.get("/api/ops/mcp/profiles/{profile_id}")
    async def ops_get_profile(profile_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            _context, error = guard(db, request, "ops.mcp.read")
            if error is not None:
                return error
            rows = db.query(
                f"SELECT {_MCP_COLUMNS} FROM ops_mcp_profile WHERE profile_id = ? AND tenant_id = ? LIMIT 1",
                (profile_id, db.tenant_id),
            )
            if not rows:
                return error_response("平台 MCP 配置不存在", status_code=404)
            item = _profile_response(db, db.tenant_id, rows[0])
            revisions = db.query(
                "SELECT revision_id, version_no, action, snapshot_json, operator, reason, created_at "
                "FROM ops_mcp_profile_revision WHERE profile_id = ? AND tenant_id = ? "
                "ORDER BY version_no DESC LIMIT 50",
                (profile_id, db.tenant_id),
            )
            item["revisions"] = [
                {
                    "revision_id": str(r[0]), "version_no": int(r[1]), "action": str(r[2]),
                    "snapshot": json_load(r[3], {}), "operator": str(r[4]),
                    "reason": str(r[5]), "created_at": str(r[6]),
                }
                for r in revisions
            ]
            return JSONResponse({"profile": item})

    @router.patch("/api/ops/mcp/profiles/{profile_id}")
    async def ops_patch_profile(profile_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            body = await read_json(request)
            has_credentials = bool(body.get("headers") or body.get("env"))
            context, reason, error = write_guard(
                db, request, "ops.mcp.manage", reauth=has_credentials,
            )
            if error is not None:
                return error
            idem = idem_key(request)
            cached = idem_get(db, idem, "ops.mcp.profile_update", profile_id)
            if cached is not None:
                return JSONResponse(cached)
            rows = db.query(
                f"SELECT {_MCP_COLUMNS} FROM ops_mcp_profile "
                "WHERE profile_id = ? AND tenant_id = ? LIMIT 1",
                (profile_id, db.tenant_id),
            )
            if not rows:
                return error_response("平台 MCP 配置不存在", status_code=404)
            before = _policy_dict(rows[0])
            if before["listing_status"] == "published":
                return error_response("已发布配置不可直接修改，请先暂停或下架后编辑",
                                      code="mcp_profile_published_locked", status_code=409)
            if before["safety_status"] == "emergency_suspended":
                return error_response("紧急停用中不可修改配置，请先解除紧急停用",
                                      code="mcp_profile_emergency_suspended", status_code=409)
            updates: dict[str, Any] = {}
            if "display_name" in body:
                value = str(body.get("display_name") or "").strip()
                if not value or len(value) > 100:
                    return error_response("display_name 须为 1-100 字符")
                updates["display_name"] = value
            if "description" in body:
                updates["description"] = str(body.get("description") or "")[:1000]
            if "category" in body:
                updates["category"] = str(body.get("category") or "")[:64]
            transport = str(body.get("transport_type") or before["transport_type"]).lower()
            if "transport_type" in body:
                if transport not in TRANSFORTS:
                    return error_response("第一版仅支持 http/sse", code="mcp_transport_not_allowed")
                updates["transport_type"] = transport
            if "auth_mode" in body:
                auth_mode = str(body.get("auth_mode") or "").lower()
                if auth_mode not in AUTH_MODES:
                    return error_response("auth_mode 仅支持 none|header|env")
                updates["auth_mode"] = auth_mode
            allowed_domains = before["allowed_domains"]
            if "allowed_domains" in body:
                allowed_domains = _normalize_domains(body.get("allowed_domains") or [])
                updates["allowed_domains_json"] = json_dump(allowed_domains)
            endpoint_url = before["endpoint_url"]
            if "endpoint_url" in body or "transport_type" in body:
                endpoint_url = str(body.get("endpoint_url") or before["endpoint_url"]).strip()
                try:
                    info = validate_mcp_endpoint(endpoint_url, allowed_domains, resolver=resolver)
                except McpValidationError as exc:
                    return error_response(exc.message, code=exc.code)
                updates["endpoint_url"] = info["normalized_url"]
            if "visible_clients" in body:
                visible = body.get("visible_clients")
                if not isinstance(visible, list) or any(v not in VISIBLE_CLIENTS for v in visible):
                    return error_response(f"visible_clients 仅支持：{'|'.join(VISIBLE_CLIENTS)}")
                updates["visible_clients_json"] = json_dump(visible)
            if "allowed_tools" in body or "tool_policy" in body:
                try:
                    tools, policy = _validate_tools_and_policy(
                        body.get("allowed_tools", before["allowed_tools"]),
                        body.get("tool_policy", before["tool_policy"]),
                    )
                except McpValidationError as exc:
                    return error_response(exc.message, code=exc.code)
                if "allowed_tools" in body:
                    updates["allowed_tools_json"] = json_dump(tools)
                if "tool_policy" in body:
                    updates["tool_policy_json"] = json_dump(policy)
            headers = body.get("headers")
            env = body.get("env")
            if headers is not None and not isinstance(headers, dict):
                return error_response("headers 须为对象（仅写入）")
            if env is not None and not isinstance(env, dict):
                return error_response("env 须为对象（仅写入）")
            if has_credentials or "endpoint_url" in body or "transport_type" in body:
                try:
                    _store_credentials(
                        db, db.tenant_id, connector_name=before["connector_name"],
                        transport=transport,
                        endpoint_url=str(updates.get("endpoint_url") or endpoint_url),
                        timeout_seconds=float(
                            (body.get("tool_policy") or before["tool_policy"]).get("timeout_seconds")
                            or 30.0
                        ),
                        headers={str(k): str(v) for k, v in (headers or {}).items()} if headers is not None else None,
                        env={str(k): str(v) for k, v in (env or {}).items()} if env is not None else None,
                        enabled=False,
                    )
                except McpValidationError as exc:
                    return error_response(exc.message, code=exc.code)
            if not updates and not has_credentials:
                return error_response("没有可更新的字段")
            new_version = int(before["version"]) + 1
            updates["version"] = new_version
            updates["updated_by"] = context["account"]["username"]
            updates["updated_at"] = now_iso()
            sets = ", ".join(f"{key} = ?" for key in updates)
            db.execute(
                f"UPDATE ops_mcp_profile SET {sets} WHERE profile_id = ? AND tenant_id = ?",
                (*updates.values(), profile_id, db.tenant_id),
            )
            new_rows = db.query(
                f"SELECT {_MCP_COLUMNS} FROM ops_mcp_profile WHERE profile_id = ? AND tenant_id = ?",
                (profile_id, db.tenant_id),
            )
            after_item = _profile_response(db, db.tenant_id, new_rows[0])
            snapshot = {k: v for k, v in after_item.items() if k != "credentials"}
            _revision_insert(
                db, profile_id=profile_id, tenant=db.tenant_id, version_no=new_version,
                action="update", snapshot=snapshot,
                operator=context["account"]["username"], reason=reason,
            )
            audit(db, request, context, action="ops.mcp.profile_update",
                  target_type="mcp_profile", target_id=profile_id, reason=reason,
                  before={"version": before["version"], "listing_status": before["listing_status"]},
                  after={"version": new_version, "changed_fields": sorted(body.keys()),
                         "credential_changed": has_credentials,
                         "credential_keys": after_item["credentials"]["credential_keys"]})
            response = {"profile": after_item}
            idem_put(db, idem, "ops.mcp.profile_update", profile_id, response)
            return JSONResponse(response)

    @router.post("/api/ops/mcp/profiles/{profile_id}/credentials")
    async def ops_write_profile_credentials(profile_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(db, request, "ops.mcp.manage", reauth=True)
            if error is not None:
                return error
            idem = idem_key(request)
            cached = idem_get(db, idem, "ops.mcp.credentials_write", profile_id)
            if cached is not None:
                return JSONResponse(cached)
            body = await read_json(request)
            headers = body.get("headers")
            env = body.get("env")
            if headers is None and env is None:
                return error_response("需提供 headers 或 env（仅写入，不回显）")
            if headers is not None and not isinstance(headers, dict):
                return error_response("headers 须为对象（仅写入）")
            if env is not None and not isinstance(env, dict):
                return error_response("env 须为对象（仅写入）")
            rows = db.query(
                f"SELECT {_MCP_COLUMNS} FROM ops_mcp_profile WHERE profile_id = ? AND tenant_id = ? LIMIT 1",
                (profile_id, db.tenant_id),
            )
            if not rows:
                return error_response("平台 MCP 配置不存在", status_code=404)
            item = _policy_dict(rows[0])
            if item["safety_status"] == "emergency_suspended":
                return error_response("紧急停用中不可修改凭证", code="mcp_profile_emergency_suspended",
                                      status_code=409)
            try:
                _store_credentials(
                    db, db.tenant_id, connector_name=item["connector_name"],
                    transport=item["transport_type"], endpoint_url=item["endpoint_url"],
                    timeout_seconds=float(item["tool_policy"].get("timeout_seconds") or 30.0),
                    headers={str(k): str(v) for k, v in headers.items()} if headers is not None else None,
                    env={str(k): str(v) for k, v in env.items()} if env is not None else None,
                    enabled=False,
                )
            except McpValidationError as exc:
                return error_response(exc.message, code=exc.code)
            summary = _credential_summary(db, db.tenant_id, item["connector_name"])
            audit(db, request, context, action="ops.mcp.credentials_write",
                  target_type="mcp_profile", target_id=profile_id, reason=reason,
                  after={"credential_keys": summary["credential_keys"],
                         "configured": summary["configured"]})
            response = {"profile_id": profile_id, "credentials": summary}
            idem_put(db, idem, "ops.mcp.credentials_write", profile_id, response)
            return JSONResponse(response)

    @router.delete("/api/ops/mcp/profiles/{profile_id}")
    async def ops_delete_profile(profile_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(db, request, "ops.mcp.manage", reauth=True)
            if error is not None:
                return error
            idem = idem_key(request)
            cached = idem_get(db, idem, "ops.mcp.profile_delete", profile_id)
            if cached is not None:
                return JSONResponse(cached)
            rows = db.query(
                f"SELECT {_MCP_COLUMNS} FROM ops_mcp_profile WHERE profile_id = ? AND tenant_id = ? LIMIT 1",
                (profile_id, db.tenant_id),
            )
            if not rows:
                return error_response("平台 MCP 配置不存在", status_code=404)
            before = _policy_dict(rows[0])
            if before["listing_status"] == "published":
                return error_response("已发布配置不可删除，请先下架", code="mcp_profile_published",
                                      status_code=409)
            db.execute("DELETE FROM ops_mcp_profile WHERE profile_id = ? AND tenant_id = ?",
                       (profile_id, db.tenant_id))
            try:
                from cangqing_product.runtime.connectors.store import ConnectorStore

                ConnectorStore(db, tenant_id=db.tenant_id).delete(before["connector_name"])
            except Exception:  # noqa: BLE001
                pass
            _revision_insert(
                db, profile_id=profile_id, tenant=db.tenant_id,
                version_no=int(before["version"]) + 1, action="delete",
                snapshot={"profile_id": profile_id, "display_name": before["display_name"]},
                operator=context["account"]["username"], reason=reason,
            )
            audit(db, request, context, action="ops.mcp.profile_delete",
                  target_type="mcp_profile", target_id=profile_id, reason=reason,
                  before={"display_name": before["display_name"],
                          "connector_name": before["connector_name"]})
            response = {"detail": "已删除", "profile_id": profile_id}
            idem_put(db, idem, "ops.mcp.profile_delete", profile_id, response)
            return JSONResponse(response)

    @router.post("/api/ops/mcp/profiles/{profile_id}/test")
    async def ops_test_profile(profile_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(db, request, "ops.mcp.manage")
            if error is not None:
                return error
            idem = idem_key(request)
            cached = idem_get(db, idem, "ops.mcp.profile_test", profile_id)
            if cached is not None:
                return JSONResponse(cached)
            rows = db.query(
                f"SELECT {_MCP_COLUMNS} FROM ops_mcp_profile WHERE profile_id = ? AND tenant_id = ? LIMIT 1",
                (profile_id, db.tenant_id),
            )
            if not rows:
                return error_response("平台 MCP 配置不存在", status_code=404)
            item = _policy_dict(rows[0])
            headers = _probe_headers(db, db.tenant_id, item["connector_name"])
            timeout = float(item["tool_policy"].get("timeout_seconds") or 10.0)
            result = await probe_mcp_endpoint(
                item["endpoint_url"], headers=headers, timeout_seconds=min(timeout, 30.0),
                allowed_domains=item["allowed_domains"], resolver=resolver,
                transport=probe_transport,
            )
            result["profile_id"] = profile_id
            result["tested_at"] = now_iso()
            audit(db, request, context, action="ops.mcp.profile_test",
                  target_type="mcp_profile", target_id=profile_id, reason=reason,
                  after={"ok": bool(result.get("ok")), "status_code": result.get("status_code"),
                         "code": result.get("code", "")},
                  result="success" if result.get("ok") else "failed",
                  error_summary="" if result.get("ok") else str(result.get("code") or ""))
            idem_put(db, idem, "ops.mcp.profile_test", profile_id, result)
            return JSONResponse(result)

    async def _status_transition(
        profile_id: str, request: Request, *, action: str, target_status: str,
        permission: str = "ops.mcp.manage", reauth: bool = False,
        require_safety_normal: bool = False,
    ) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(db, request, permission, reauth=reauth)
            if error is not None:
                return error
            idem = idem_key(request)
            cached = idem_get(db, idem, action, profile_id)
            if cached is not None:
                return JSONResponse(cached)
            rows = db.query(
                f"SELECT {_MCP_COLUMNS} FROM ops_mcp_profile WHERE profile_id = ? AND tenant_id = ? LIMIT 1",
                (profile_id, db.tenant_id),
            )
            if not rows:
                return error_response("平台 MCP 配置不存在", status_code=404)
            before = _policy_dict(rows[0])
            if require_safety_normal and before["safety_status"] != "normal":
                return error_response("紧急停用中禁止该操作，请先解除紧急停用",
                                      code="mcp_profile_emergency_suspended", status_code=409)
            if target_status == "published":
                if before["listing_status"] == "published":
                    return error_response("已处于发布状态", code="mcp_profile_already_published",
                                          status_code=409)
                try:
                    validate_mcp_endpoint(before["endpoint_url"], before["allowed_domains"], resolver=resolver)
                except McpValidationError as exc:
                    return error_response(exc.message, code=exc.code)
                creds = _credential_summary(db, db.tenant_id, before["connector_name"])
                if before["auth_mode"] != "none" and not creds["configured"]:
                    return error_response("认证方式需要凭证，请先写入凭证", code="mcp_credentials_missing")
            now = now_iso()
            updates: dict[str, Any] = {
                "listing_status": target_status,
                "version": int(before["version"]) + 1,
                "updated_by": context["account"]["username"],
                "updated_at": now,
            }
            if target_status == "published":
                updates["published_by"] = context["account"]["username"]
                updates["published_at"] = now
            sets = ", ".join(f"{key} = ?" for key in updates)
            db.execute(
                f"UPDATE ops_mcp_profile SET {sets} WHERE profile_id = ? AND tenant_id = ?",
                (*updates.values(), profile_id, db.tenant_id),
            )
            new_rows = db.query(
                f"SELECT {_MCP_COLUMNS} FROM ops_mcp_profile WHERE profile_id = ? AND tenant_id = ?",
                (profile_id, db.tenant_id),
            )
            after = _policy_dict(new_rows[0])
            _revision_insert(
                db, profile_id=profile_id, tenant=db.tenant_id,
                version_no=int(after["version"]), action=action,
                snapshot=after, operator=context["account"]["username"], reason=reason,
            )
            audit(db, request, context, action=action, target_type="mcp_profile",
                  target_id=profile_id, reason=reason,
                  before={"listing_status": before["listing_status"],
                          "safety_status": before["safety_status"]},
                  after={"listing_status": after["listing_status"],
                         "safety_status": after["safety_status"]})
            response = {
                "profile_id": profile_id, "listing_status": after["listing_status"],
                "safety_status": after["safety_status"], "version": after["version"],
                "published_at": after["published_at"],
            }
            idem_put(db, idem, action, profile_id, response)
            return JSONResponse(response)

    @router.post("/api/ops/mcp/profiles/{profile_id}/publish")
    async def ops_publish_profile(profile_id: str, request: Request) -> JSONResponse:
        return await _status_transition(
            profile_id, request, action="ops.mcp.profile_publish",
            target_status="published", reauth=True, require_safety_normal=True,
        )

    @router.post("/api/ops/mcp/profiles/{profile_id}/pause")
    async def ops_pause_profile(profile_id: str, request: Request) -> JSONResponse:
        return await _status_transition(
            profile_id, request, action="ops.mcp.profile_pause",
            target_status="paused", require_safety_normal=True,
        )

    @router.post("/api/ops/mcp/profiles/{profile_id}/resume")
    async def ops_resume_profile(profile_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(db, request, "ops.mcp.manage")
            if error is not None:
                return error
            idem = idem_key(request)
            cached = idem_get(db, idem, "ops.mcp.profile_resume", profile_id)
            if cached is not None:
                return JSONResponse(cached)
            rows = db.query(
                f"SELECT {_MCP_COLUMNS} FROM ops_mcp_profile WHERE profile_id = ? AND tenant_id = ? LIMIT 1",
                (profile_id, db.tenant_id),
            )
            if not rows:
                return error_response("平台 MCP 配置不存在", status_code=404)
            before = _policy_dict(rows[0])
            if before["safety_status"] != "normal":
                return error_response("紧急停用中禁止恢复，请先解除紧急停用",
                                      code="mcp_profile_emergency_suspended", status_code=409)
            if before["listing_status"] != "paused":
                return error_response("仅暂停状态可恢复", code="mcp_profile_not_paused", status_code=409)
            now = now_iso()
            db.execute(
                "UPDATE ops_mcp_profile SET listing_status = ?, version = ?, updated_by = ?, updated_at = ? "
                "WHERE profile_id = ? AND tenant_id = ?",
                ("published", int(before["version"]) + 1, context["account"]["username"], now,
                 profile_id, db.tenant_id),
            )
            after = _policy_dict(db.query(
                f"SELECT {_MCP_COLUMNS} FROM ops_mcp_profile WHERE profile_id = ? AND tenant_id = ?",
                (profile_id, db.tenant_id),
            )[0])
            _revision_insert(
                db, profile_id=profile_id, tenant=db.tenant_id, version_no=after["version"],
                action="ops.mcp.profile_resume", snapshot=after,
                operator=context["account"]["username"], reason=reason,
            )
            audit(db, request, context, action="ops.mcp.profile_resume",
                  target_type="mcp_profile", target_id=profile_id, reason=reason,
                  before={"listing_status": before["listing_status"]},
                  after={"listing_status": "published"})
            response = {"profile_id": profile_id, "listing_status": "published",
                        "safety_status": "normal", "version": after["version"]}
            idem_put(db, idem, "ops.mcp.profile_resume", profile_id, response)
            return JSONResponse(response)

    @router.post("/api/ops/mcp/profiles/{profile_id}/delist")
    async def ops_delist_profile(profile_id: str, request: Request) -> JSONResponse:
        return await _status_transition(
            profile_id, request, action="ops.mcp.profile_delist",
            target_status="delisted", reauth=True,
        )

    @router.post("/api/ops/mcp/profiles/{profile_id}/emergency-suspend")
    async def ops_emergency_suspend(profile_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(
                db, request, "ops.mcp.emergency_manage", reauth=True,
            )
            if error is not None:
                return error
            idem = idem_key(request)
            cached = idem_get(db, idem, "ops.mcp.emergency_suspend", profile_id)
            if cached is not None:
                return JSONResponse(cached)
            rows = db.query(
                f"SELECT {_MCP_COLUMNS} FROM ops_mcp_profile WHERE profile_id = ? AND tenant_id = ? LIMIT 1",
                (profile_id, db.tenant_id),
            )
            if not rows:
                return error_response("平台 MCP 配置不存在", status_code=404)
            before = _policy_dict(rows[0])
            now = now_iso()
            # 紧急停用最高优先级：暂停发布并标记 safety；解除后不自动上架
            new_listing = "paused" if before["listing_status"] == "published" else before["listing_status"]
            db.execute(
                "UPDATE ops_mcp_profile SET listing_status = ?, safety_status = 'emergency_suspended', "
                "suspended_at = ?, suspended_reason = ?, version = ?, updated_by = ?, updated_at = ? "
                "WHERE profile_id = ? AND tenant_id = ?",
                (new_listing, now, reason[:500], int(before["version"]) + 1,
                 context["account"]["username"], now, profile_id, db.tenant_id),
            )
            after = _policy_dict(db.query(
                f"SELECT {_MCP_COLUMNS} FROM ops_mcp_profile WHERE profile_id = ? AND tenant_id = ?",
                (profile_id, db.tenant_id),
            )[0])
            _revision_insert(
                db, profile_id=profile_id, tenant=db.tenant_id, version_no=after["version"],
                action="ops.mcp.emergency_suspend", snapshot=after,
                operator=context["account"]["username"], reason=reason,
            )
            audit(db, request, context, action="ops.mcp.emergency_suspend",
                  target_type="mcp_profile", target_id=profile_id, reason=reason,
                  before={"listing_status": before["listing_status"],
                          "safety_status": before["safety_status"]},
                  after={"listing_status": after["listing_status"],
                         "safety_status": "emergency_suspended"})
            response = {
                "profile_id": profile_id, "listing_status": after["listing_status"],
                "safety_status": "emergency_suspended", "version": after["version"],
            }
            idem_put(db, idem, "ops.mcp.emergency_suspend", profile_id, response)
            return JSONResponse(response)

    @router.post("/api/ops/mcp/profiles/{profile_id}/emergency-resume")
    async def ops_emergency_resume(profile_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(
                db, request, "ops.mcp.emergency_manage", reauth=True,
            )
            if error is not None:
                return error
            idem = idem_key(request)
            cached = idem_get(db, idem, "ops.mcp.emergency_resume", profile_id)
            if cached is not None:
                return JSONResponse(cached)
            rows = db.query(
                f"SELECT {_MCP_COLUMNS} FROM ops_mcp_profile WHERE profile_id = ? AND tenant_id = ? LIMIT 1",
                (profile_id, db.tenant_id),
            )
            if not rows:
                return error_response("平台 MCP 配置不存在", status_code=404)
            before = _policy_dict(rows[0])
            now = now_iso()
            # 解除不自动上架：safety_status 恢复 normal，listing_status 保持暂停/原非发布状态
            db.execute(
                "UPDATE ops_mcp_profile SET safety_status = 'normal', suspended_at = NULL, "
                "suspended_reason = '', version = ?, updated_by = ?, updated_at = ? "
                "WHERE profile_id = ? AND tenant_id = ?",
                (int(before["version"]) + 1, context["account"]["username"], now,
                 profile_id, db.tenant_id),
            )
            after = _policy_dict(db.query(
                f"SELECT {_MCP_COLUMNS} FROM ops_mcp_profile WHERE profile_id = ? AND tenant_id = ?",
                (profile_id, db.tenant_id),
            )[0])
            _revision_insert(
                db, profile_id=profile_id, tenant=db.tenant_id, version_no=after["version"],
                action="ops.mcp.emergency_resume", snapshot=after,
                operator=context["account"]["username"], reason=reason,
            )
            audit(db, request, context, action="ops.mcp.emergency_resume",
                  target_type="mcp_profile", target_id=profile_id, reason=reason,
                  before={"listing_status": before["listing_status"],
                          "safety_status": before["safety_status"]},
                  after={"listing_status": after["listing_status"],
                         "safety_status": "normal"})
            response = {
                "profile_id": profile_id, "listing_status": after["listing_status"],
                "safety_status": "normal", "version": after["version"],
            }
            idem_put(db, idem, "ops.mcp.emergency_resume", profile_id, response)
            return JSONResponse(response)

    @router.get("/api/ops/mcp/profiles/{profile_id}/revisions")
    async def ops_profile_revisions(profile_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            _context, error = guard(db, request, "ops.mcp.read")
            if error is not None:
                return error
            rows = db.query(
                "SELECT revision_id, version_no, action, snapshot_json, operator, reason, created_at "
                "FROM ops_mcp_profile_revision WHERE profile_id = ? AND tenant_id = ? "
                "ORDER BY version_no DESC LIMIT 100",
                (profile_id, db.tenant_id),
            )
            items = [
                {
                    "revision_id": str(r[0]), "version_no": int(r[1]), "action": str(r[2]),
                    "snapshot": json_load(r[3], {}), "operator": str(r[4]),
                    "reason": str(r[5]), "created_at": str(r[6]),
                }
                for r in rows
            ]
            return JSONResponse({"items": items, "total": len(items)})

    return router


# ================================================= 服务端工具调用校验
def authorize_platform_mcp_tool(
    db: Any,
    tenant: str,
    *,
    profile_id: str,
    user_id: str,
    tool_name: str,
    args: dict[str, Any] | None = None,
    session_id: str = "",
    run_id: str = "",
    root_billing_context_id: str = "",
    channel_type: str = "",
) -> dict[str, Any]:
    """工具调用前服务端校验：授权/状态/白名单/策略/参数/时限，并写调用审计日志。

    模型不能绕过：参数中的 user_id/tenant_id/role 等权限字段被拒绝；日志只记
    参数 sha256 摘要，不记录原始参数/凭证。
    """
    started = time.perf_counter()
    args_obj = args if isinstance(args, dict) else {}
    decision = "deny"
    error_code = ""
    try:
        rows = db.query(
            f"SELECT {_MCP_COLUMNS} FROM ops_mcp_profile WHERE profile_id = ? AND tenant_id = ? LIMIT 1",
            (profile_id, tenant),
        )
        if not rows:
            error_code = "profile_not_found"
            return {"decision": "deny", "error_code": error_code}
        profile = _policy_dict(rows[0])
        if profile["listing_status"] != "published":
            error_code = "profile_not_published"
        elif profile["safety_status"] != "normal":
            error_code = "profile_emergency_suspended"
        else:
            grant_rows = db.query(
                "SELECT 1 FROM user_mcp_grant WHERE tenant_id = ? AND user_id = ? "
                "AND profile_id = ? AND status = 'active' LIMIT 1",
                (tenant, user_id, profile_id),
            )
            if not grant_rows:
                error_code = "grant_required"
        allowed_tools = list(profile.get("allowed_tools") or [])
        policy = profile.get("tool_policy") or {}
        if not error_code:
            if allowed_tools and tool_name not in allowed_tools:
                error_code = "tool_not_allowed"
            elif not allowed_tools:
                error_code = "tool_whitelist_empty"
            elif tool_name in (policy.get("denied_tools") or []):
                error_code = "tool_denied"
            elif any(
                key in args_obj for key in ("user_id", "tenant_id", "role", "roles", "is_admin")
            ):
                error_code = "permission_field_injection"
        if not error_code:
            if tool_name in (policy.get("require_confirm_tools") or []):
                decision = "need_confirm"
            else:
                decision = "allow"
    except Exception:  # noqa: BLE001
        error_code = "authorization_error"
        decision = "deny"
    finally:
        try:
            digest = hashlib.sha256(json_dump(args_obj).encode("utf-8")).hexdigest()
            db.execute(
                "INSERT INTO mcp_invocation_log "
                "(invocation_id, tenant_id, user_id, source_type, source_id, root_billing_context_id, "
                "route_decision_id, agent_run_binding_id, session_id, run_id, channel_type, tool_name, "
                "args_digest, decision, status, duration_ms, error_code, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    new_id(), tenant, user_id, "platform", profile_id,
                    root_billing_context_id, "", "", session_id, run_id, channel_type,
                    tool_name[:128], digest, decision,
                    "denied" if error_code else "authorized",
                    int((time.perf_counter() - started) * 1000), error_code, now_iso(),
                ),
            )
        except Exception:  # noqa: BLE001
            pass
    return {"decision": decision, "error_code": error_code}


# ================================================= 消费端平台 MCP 授权（最小接口）
def create_mcp_consumer_router() -> APIRouter:
    router = APIRouter()

    def _authed(request: Request) -> tuple[Any, str, str, str]:
        from cangqing_product.consumer import profile_user_id
        from cangqing_product.identity import gateway_actor
        from cangqing_product.runtime.storage.db import Database

        actor, _role, tenant = gateway_actor(request)
        db = Database(tenant_id=tenant)
        user_id = profile_user_id(tenant, actor)
        return db, tenant, actor, user_id

    def _public_profile(row: tuple[Any, ...], granted: bool) -> dict[str, Any]:
        item = _policy_dict(row)
        return {
            "profile_id": item["profile_id"],
            "display_name": item["display_name"],
            "description": item["description"],
            "category": item["category"],
            "transport_type": item["transport_type"],
            "visible_clients": item["visible_clients"],
            "allowed_tools": item["allowed_tools"],
            "auth_mode": item["auth_mode"],
            "granted": granted,
        }

    @router.get("/api/mcp/platform")
    async def consumer_list_platform_mcp(request: Request) -> JSONResponse:
        db, tenant, _actor, user_id = _authed(request)
        if not user_id:
            return error_response("未登录或登录状态已失效", status_code=401)
        rows = db.query(
            f"SELECT {_MCP_COLUMNS} FROM ops_mcp_profile WHERE tenant_id = ? "
            "AND listing_status = 'published' AND safety_status = 'normal' "
            "ORDER BY display_name ASC",
            (tenant,),
        )
        grant_rows = db.query(
            "SELECT profile_id FROM user_mcp_grant WHERE tenant_id = ? AND user_id = ? AND status = 'active'",
            (tenant, user_id),
        )
        granted = {str(r[0]) for r in grant_rows}
        items = [_public_profile(row, str(row[0]) in granted) for row in rows]
        return JSONResponse({"items": items, "total": len(items)})

    @router.post("/api/mcp/platform/{profile_id}/grant")
    async def consumer_grant_platform_mcp(profile_id: str, request: Request) -> JSONResponse:
        db, tenant, _actor, user_id = _authed(request)
        if not user_id:
            return error_response("未登录或登录状态已失效", status_code=401)
        rows = db.query(
            "SELECT 1 FROM ops_mcp_profile WHERE profile_id = ? AND tenant_id = ? "
            "AND listing_status = 'published' AND safety_status = 'normal' LIMIT 1",
            (profile_id, tenant),
        )
        if not rows:
            return error_response("平台 MCP 不存在或不可用", status_code=404)
        existing = db.query(
            "SELECT grant_id FROM user_mcp_grant WHERE tenant_id = ? AND user_id = ? "
            "AND profile_id = ? AND status = 'active' LIMIT 1",
            (tenant, user_id, profile_id),
        )
        if existing:
            return JSONResponse({"profile_id": profile_id, "status": "active",
                                 "grant_id": str(existing[0][0]), "idempotent": True})
        grant_id = new_id()
        db.execute(
            "INSERT INTO user_mcp_grant (grant_id, tenant_id, user_id, profile_id, status, granted_at) "
            "VALUES (?,?,?,?, 'active', ?)",
            (grant_id, tenant, user_id, profile_id, now_iso()),
        )
        return JSONResponse({"profile_id": profile_id, "status": "active", "grant_id": grant_id})

    @router.post("/api/mcp/platform/{profile_id}/revoke")
    async def consumer_revoke_platform_mcp(profile_id: str, request: Request) -> JSONResponse:
        db, tenant, _actor, user_id = _authed(request)
        if not user_id:
            return error_response("未登录或登录状态已失效", status_code=401)
        existing = db.query(
            "SELECT 1 FROM user_mcp_grant WHERE tenant_id = ? AND user_id = ? "
            "AND profile_id = ? AND status = 'active' LIMIT 1",
            (tenant, user_id, profile_id),
        )
        if not existing:
            return JSONResponse({"profile_id": profile_id, "status": "revoked", "idempotent": True})
        db.execute(
            "UPDATE user_mcp_grant SET status = 'revoked', revoked_at = ? "
            "WHERE tenant_id = ? AND user_id = ? AND profile_id = ? AND status = 'active'",
            (now_iso(), tenant, user_id, profile_id),
        )
        return JSONResponse({"profile_id": profile_id, "status": "revoked"})

    return router
