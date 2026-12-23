"""企微 MCP 工具进程（Node stdio 挂载）。

只复用 ``products/cangqing/vendor/wecom-openclaw-plugin`` 裁剪后的企微工具集：

- Node 侧仅提供 MCP stdio 工具（``tools-stdio.js``），不启动 HTTP、控制台、
  配置向导、回调入站与机器人长连接；
- 企业凭据来自苍擎 ``channel_account(mode=app)`` 的加密凭据（未配置账号时
  兼容 ``CQ_WECOM_APP_*`` 环境变量）；
- 进程按租户惰性启动：渠道账号启用/保存配置或首次装配企微工具时拉起，
  停用/删除/服务关闭时回收，不在苍擎启动时常驻；
- 审计与写操作人工确认仍由苍擎负责。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cangqing_product.runtime.connectors import quota
from cangqing_product.runtime.connectors.base import (
    ConnectorConfig,
    ConnectorError,
    ConnectorTool,
    QuotaExceeded,
)
from cangqing_product.runtime.connectors.manager import (
    ConnectorTarget,
    get_connector_runtime_manager,
)
from cangqing_product.runtime.connectors.mcp import McpConnector, _normalize_result
from cangqing_product.runtime.storage.tenant import resolve_tenant_id

logger = logging.getLogger("cangqing_product.runtime.wecom.mcp_tools")

_DEFAULT_TIMEOUT = 60.0
_DEFAULT_CALLS_PER_MINUTE = 120

#: 进程内凭据解析缓存（按 db URL + 租户 + env 隔离；变更/停用/删除主动失效）
_CONFIG_CACHE: dict[tuple[str, str, str], tuple[float, dict[str, Any] | None]] = {}
#: 进程内用户企微外部身份缓存（按 db URL + 租户 + user_id；绑定变化主动失效）
_IDENTITY_CACHE: dict[tuple[str, str, str], tuple[float, dict[str, str] | None]] = {}


def _cache_ttl(name: str, default: float) -> float:
    raw = str(os.environ.get(name, str(default)) or "").strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        return default


def invalidate_wecom_config_cache(tenant_id: str | None = None) -> None:
    if tenant_id is None:
        _CONFIG_CACHE.clear()
        return
    tenant = str(tenant_id)
    for key in list(_CONFIG_CACHE):
        if key[1] == tenant:
            _CONFIG_CACHE.pop(key, None)


def invalidate_wecom_identity_cache(
    tenant_id: str | None = None, user_id: str | None = None,
) -> None:
    for key in list(_IDENTITY_CACHE):
        if tenant_id is not None and key[1] != str(tenant_id):
            continue
        if user_id is not None and key[2] != str(user_id):
            continue
        _IDENTITY_CACHE.pop(key, None)


def _env_flag(name: str, default: bool) -> bool:
    raw = str(os.environ.get(name, "") or "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "off", "no")


def _data_dir() -> Path:
    return Path(os.environ.get("CQ_DATA_DIR") or "runtime")


def default_tools_entry() -> Path:
    """vendor 下裁剪版 Node 工具入口（可用 CQ_WECOM_MCP_ENTRY 覆盖）。"""
    override = str(os.environ.get("CQ_WECOM_MCP_ENTRY", "") or "").strip()
    if override:
        return Path(override)
    return (
        Path(__file__).resolve().parents[4]
        / "vendor"
        / "wecom-openclaw-plugin"
        / "dist"
        / "src"
        / "service"
        / "tools-stdio.js"
    )


def _plugin_root(entry: Path) -> Path:
    # products/cangqing/vendor/wecom-openclaw-plugin/dist/src/service/tools-stdio.js
    for parent in entry.parents:
        if parent.name == "wecom-openclaw-plugin":
            return parent
    return entry.parent


class WecomMcpClient(McpConnector):
    """MCP stdio 客户端：不发通用连接器的只读白名单限制（写确认由苍擎做）。"""

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        allowed, retry_after = quota.consume(self.quota_key, self.calls_per_minute)
        if not allowed:
            raise QuotaExceeded(
                f"企微工具调用过于频繁（{self.calls_per_minute} 次/分钟），"
                f"请 {retry_after} 秒后重试"
            )
        await self.connect()
        result = await self._request(
            "tools/call", {"name": name, "arguments": arguments or {}}
        )
        if not isinstance(result, dict):
            raise ConnectorError(f"企微工具 {name} 返回格式异常")
        texts = [
            str(item.get("text"))
            for item in result.get("content", []) or []
            if isinstance(item, dict) and "text" in item
        ]
        joined = "\n".join(texts)
        if result.get("isError"):
            detail = joined[:800] or "unknown error"
            raise ConnectorError(f"企微工具 {name} 返回错误: {detail}")
        structured = result.get("structuredContent")
        if structured is not None:
            return _normalize_result(structured)
        if not joined:
            return None
        try:
            return _normalize_result(json.loads(joined))
        except json.JSONDecodeError:
            return joined


@dataclass
class WecomMcpConfig:
    tenant_id: str
    node: str
    entry: Path
    cwd: Path
    db_path: Path
    media_dir: Path
    env: dict[str, str]
    timeout: float
    calls_per_minute: int
    fingerprint: str


def _build_config(tenant_id: str, credentials: dict[str, Any]) -> WecomMcpConfig:
    node = str(os.environ.get("CQ_WECOM_MCP_NODE", "") or "node").strip() or "node"
    entry = default_tools_entry().resolve()
    plugin_root = _plugin_root(entry)
    db_path = (
        _data_dir() / "wecom-mcp" / _safe_segment(tenant_id) / "wecom-mcp.db"
    ).resolve()
    media_dir = (
        _data_dir() / "wecom-mcp" / _safe_segment(tenant_id) / "media"
    ).resolve()
    try:
        timeout = float(os.environ.get("CQ_WECOM_MCP_TIMEOUT", str(_DEFAULT_TIMEOUT)))
    except ValueError:
        timeout = _DEFAULT_TIMEOUT
    try:
        calls = int(
            os.environ.get(
                "CQ_WECOM_MCP_CALLS_PER_MINUTE", str(_DEFAULT_CALLS_PER_MINUTE)
            )
        )
    except ValueError:
        calls = _DEFAULT_CALLS_PER_MINUTE

    env: dict[str, str] = {
        "WECOM_ENABLED": "true",
        "WECOM_CORP_ID": str(credentials.get("corp_id") or "").strip(),
        "WECOM_APP_SECRET": str(credentials.get("app_secret") or "").strip(),
        "WECOM_SERVICE_DB": str(db_path),
        "WECOM_MEDIA_DIR": str(media_dir),
        "WECOM_STARTUP_PROBE": "off",
    }
    optional_map = {
        "agent_id": "WECOM_AGENT_ID",
        "contacts_secret": "WECOM_CONTACTS_SECRET",
        "default_cal_id": "WECOM_DEFAULT_CAL_ID",
        "default_meeting_admin_userid": "WECOM_DEFAULT_MEETING_ADMIN_USERID",
    }
    for key, env_name in optional_map.items():
        value = credentials.get(key)
        if value not in (None, ""):
            env[env_name] = str(value)
    tools = str(os.environ.get("CQ_WECOM_MCP_TOOLS", "") or "").strip()
    if tools:
        env["WECOM_MCP_TOOLS"] = tools
    deny = str(os.environ.get("CQ_WECOM_MCP_DENY_TOOLS", "") or "").strip()
    if deny:
        env["WECOM_MCP_DENY_TOOLS"] = deny

    # 仅用于变更检测：不落盘、不写日志；变更后重启子进程重新加载凭据。
    fingerprint = hashlib.sha256(
        json.dumps(
            {
                "node": node,
                "entry": str(entry),
                "db": str(db_path),
                "env": env,
            },
            sort_keys=True,
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    return WecomMcpConfig(
        tenant_id=tenant_id,
        node=node,
        entry=entry,
        cwd=plugin_root,
        db_path=db_path,
        media_dir=media_dir,
        env=env,
        timeout=max(5.0, min(timeout, 300.0)),
        calls_per_minute=quota.normalize_limit(calls),
        fingerprint=fingerprint,
    )


def _safe_segment(value: str) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "")).strip("._")
    return text[:80] or "default"


def _connector_config(cfg: WecomMcpConfig) -> ConnectorConfig:
    return ConnectorConfig(
        name=f"wecom-{cfg.tenant_id}",
        command=cfg.node,
        args=[str(cfg.entry)],
        env=dict(cfg.env),
        cwd=str(cfg.cwd),
        timeout=cfg.timeout,
        transport="stdio",
        calls_per_minute=cfg.calls_per_minute,
    )


class WecomMcpRuntime:
    """企微 Node MCP 连接器（常驻进程由 ConnectorRuntimeManager 管理）。"""

    def __init__(self, cfg: WecomMcpConfig) -> None:
        self.cfg = cfg
        self.tenant_id = cfg.tenant_id
        self.client = WecomMcpClient(_connector_config(cfg))

    @property
    def fingerprint(self) -> str:
        return self.cfg.fingerprint

    async def list_tools(self, *, refresh: bool = False) -> list[ConnectorTool]:
        # 目录缓存由 Manager 统一负责；这里每次调用都向 MCP 取最新列表，
        # Manager 仅在首次/TTL 到期/主动失效时调用本方法。
        del refresh
        return await self.client.list_tools()

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        return await self.client.call_tool(name, arguments)

    def is_alive(self) -> bool:
        return bool(self.client.is_alive())

    def force_close_sync(self) -> None:
        self.client.force_close_sync()

    async def stop(self) -> None:
        await self.client.close()

    async def close(self) -> None:
        await self.stop()


def _account_credentials(db: Any) -> dict[str, Any] | None:
    """优先用渠道管理里的公司级自建应用账号；未配置时兼容环境变量引导。"""
    try:
        from cangqing_product.runtime.channels.accounts import ChannelAccountStore

        store = ChannelAccountStore(db)
        account = store.first_app_account("wecom")
        if account is not None:
            creds = store.runtime_credentials(account["id"])
            if creds.get("corp_id") and creds.get("app_secret"):
                return creds
    except Exception:  # noqa: BLE001 - 旧库未迁移时退回环境变量
        logger.debug("读取企微自建应用账号失败，尝试环境变量引导", exc_info=True)
    try:
        from cangqing_product.runtime.wecom.settings import WecomAppSettings

        settings = WecomAppSettings.from_env()
        if settings is not None:
            return {
                "corp_id": settings.corp_id,
                "app_secret": settings.app_secret,
                "agent_id": settings.agent_id or "",
            }
    except Exception:  # noqa: BLE001
        logger.debug("读取企微环境变量凭据失败", exc_info=True)
    return None


def _resolve_wecom_credentials(db: Any, tenant_id: str) -> dict[str, Any] | None:
    """凭据解析缓存：库账号优先，env 兜底；配置变更/TTL 失效。"""
    url = str(getattr(db, "url", "") or "")
    env_key = "|".join(
        str(os.environ.get(name, "") or "")
        for name in ("CQ_WECOM_APP_CORP_ID", "CQ_WECOM_APP_SECRET", "CQ_WECOM_APP_AGENT_ID")
    )
    key = (url, str(tenant_id), env_key)
    now = time.monotonic()
    ttl = _cache_ttl("CQ_WECOM_CONFIG_CACHE_TTL_SECONDS", 30.0)
    cached = _CONFIG_CACHE.get(key)
    if cached is not None and ttl > 0 and (now - cached[0]) < ttl:
        value = cached[1]
        return dict(value) if value is not None else None
    value = _account_credentials(db)
    _CONFIG_CACHE[key] = (now, dict(value) if value is not None else None)
    return dict(value) if value is not None else None


def _wecom_read_only_resolver(tool: ConnectorTool) -> bool:
    description = tool.description or ""
    actions = _ACTION_LINE_RE.findall(description)
    if not actions:
        # 无 action 描述按写操作保守处理（写确认由苍擎侧负责）
        return False
    return all(not action_is_write(description, name) for name, _scope in actions)


def _wecom_confirmation_resolver(tool: ConnectorTool) -> bool:
    return not _wecom_read_only_resolver(tool)


def build_wecom_target_for_config(
    tenant_id: str, cfg: WecomMcpConfig,
) -> ConnectorTarget:
    tenant = str(tenant_id or "default")

    def _factory() -> WecomMcpRuntime:
        return WecomMcpRuntime(cfg)

    return ConnectorTarget(
        tenant_id=tenant,
        provider="wecom",
        connector_id="wecom",
        fingerprint=cfg.fingerprint,
        factory=_factory,
        read_only_resolver=_wecom_read_only_resolver,
        requires_confirmation_resolver=_wecom_confirmation_resolver,
    )


async def build_wecom_target(db: Any) -> ConnectorTarget | None:
    """按当前库/租户解析配置，返回可用预热目标（不启动进程）。"""
    if not _env_flag("CQ_WECOM_MCP_ENABLED", True):
        return None
    try:
        tenant = resolve_tenant_id(db=db)
    except Exception:  # noqa: BLE001
        tenant = str(getattr(db, "tenant_id", "") or "default")
    credentials = _resolve_wecom_credentials(db, tenant)
    if credentials is None:
        return None
    cfg = _build_config(tenant, credentials)
    if not cfg.entry.is_file():
        logger.warning(
            "企微 MCP 工具入口未构建，跳过启动: %s（请先构建 vendor/wecom-openclaw-plugin）",
            cfg.entry,
        )
        return None
    return build_wecom_target_for_config(tenant, cfg)


class _ManagedWecomRuntime:
    """面向调用方的企微运行时句柄：目录/调用统一经 Manager 借用常驻连接。"""

    def __init__(self, target: ConnectorTarget, manager: Any) -> None:
        self._target = target
        self._manager = manager
        self.tenant_id = target.tenant_id

    @property
    def fingerprint(self) -> str:
        return self._target.fingerprint

    async def list_tools(self, *, refresh: bool = False) -> list[ConnectorTool]:
        return await self._manager.catalog_tools(self._target, refresh=refresh)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        lease = await self._manager.acquire(self._target)
        failed = False
        try:
            return await lease.connector.call_tool(name, arguments)
        except Exception:
            failed = True
            raise
        finally:
            await self._manager.release(lease, failed=failed)

    async def stop(self) -> None:
        await self._manager.invalidate(
            tenant_id=self._target.tenant_id, provider="wecom",
        )


async def ensure_wecom_mcp_runtime(db: Any) -> Any:
    """确保当前租户的企微工具进程可用；未启用/未配置时返回 None。"""
    if not _env_flag("CQ_WECOM_MCP_ENABLED", True):
        return None
    try:
        tenant = resolve_tenant_id(db=db)
    except Exception:  # noqa: BLE001
        tenant = str(getattr(db, "tenant_id", "") or "default")
    manager = get_connector_runtime_manager()
    credentials = _resolve_wecom_credentials(db, tenant)
    if credentials is None:
        await manager.invalidate(tenant_id=tenant, provider="wecom")
        return None
    cfg = _build_config(tenant, credentials)
    if not cfg.entry.is_file():
        logger.warning(
            "企微 MCP 工具入口未构建，跳过启动: %s（请先构建 vendor/wecom-openclaw-plugin）",
            cfg.entry,
        )
        return None
    target = build_wecom_target_for_config(tenant, cfg)
    try:
        await manager.catalog_tools(target)
    except Exception as exc:  # noqa: BLE001 - 工具进程不可用不影响其他内置工具
        logger.warning("企微 MCP 工具进程不可用: tenant=%s error=%s", tenant, exc)
        return None
    return _ManagedWecomRuntime(target, manager)


async def refresh_wecom_mcp_runtime(db: Any) -> Any:
    """渠道账号保存/启停/删除后同步进程状态（重启、启动或停止）。"""
    try:
        tenant = resolve_tenant_id(db=db)
    except Exception:  # noqa: BLE001
        tenant = str(getattr(db, "tenant_id", "") or "default")
    invalidate_wecom_config_cache(tenant)
    return await ensure_wecom_mcp_runtime(db)


async def stop_wecom_mcp_runtime(tenant_id: str) -> None:
    await get_connector_runtime_manager().invalidate(
        tenant_id=str(tenant_id or "default"), provider="wecom",
    )


async def stop_all_wecom_mcp_runtimes() -> None:
    await get_connector_runtime_manager().invalidate(provider="wecom")


def running_wecom_mcp_runtime(tenant_id: str | None = None) -> WecomMcpRuntime | None:
    tenant = str(tenant_id or "default")
    manager = get_connector_runtime_manager()
    connector = manager.connected_connector(tenant, "wecom", "wecom")
    return connector if isinstance(connector, WecomMcpRuntime) else None


def running_wecom_mcp_runtime_count() -> int:
    return get_connector_runtime_manager().resident_count(provider="wecom")


# ---------------------------------------------------------------- 工具装配
_ACTION_LINE_RE = re.compile(r"^\s*-\s+([A-Za-z0-9_]+)\s+\[([^\]]+)\]", re.M)
_WRITE_SCOPE_SUFFIXES = ("write", "send", "manage", "execute", "approve")
_WRITE_ACTION_TOKENS = frozenset(
    {
        "create", "update", "delete", "remove", "write", "insert", "drop",
        "execute", "approve", "submit", "send", "upload", "set", "add",
        "finish", "push", "publish", "rename", "move", "copy", "import",
        "upsert", "batch", "handoff", "auth",
    }
)
_READ_ACTION_TOKENS = frozenset(
    {"get", "list", "search", "query", "describe", "read", "find", "count", "check", "info", "detail", "view"}
)


def action_is_write(description: str, action: str) -> bool:
    """根据 MCP 工具描述里的 ``- action [scope]`` 判定动作是否写操作。"""
    if not action:
        # 无 action 聚合参数的未知工具按写处理，走人工确认更安全。
        return True
    scopes: dict[str, str] = {}
    for match in _ACTION_LINE_RE.finditer(description or ""):
        scopes[match.group(1)] = match.group(2).strip()
    scope = scopes.get(action, "")
    if scope:
        lowered = scope.lower()
        if lowered in ("公共", "public") or lowered == "read":
            return False
        tail = lowered.rsplit(".", 1)[-1]
        if tail == "read":
            return False
        if tail in _WRITE_SCOPE_SUFFIXES:
            return True
    tokens = [t for t in re.split(r"[^a-z0-9]+", action.lower()) if t]
    if any(t in _WRITE_ACTION_TOKENS for t in tokens):
        return True
    if tokens and tokens[0] in _READ_ACTION_TOKENS:
        return False
    if any(t in _READ_ACTION_TOKENS for t in tokens):
        return False
    return True


def _confirm_write(
    label: str,
    action: str,
    payload: Any,
    channel: str | None,
) -> dict[str, Any] | None:
    # 所有渠道统一走 LangGraph 人工确认中断：控制台弹确认卡，外部渠道由
    # RunnerInbox 转成会话内文本确认（回复「确认」/「取消」后续跑同一会话）。
    from langgraph.types import interrupt

    from cangqing_product.runtime.kernel.runner.confirm import summarize_confirmation

    heading, summary = summarize_confirmation(label, action, payload)
    question = f"请确认是否{heading}？" if heading else "请确认是否执行该操作？"
    answer = interrupt(
        {
            "approval_id": f"wecom-mcp:{uuid.uuid4().hex}",
            "tool": label,
            "action": action,
            "question": question,
            "heading": heading,
            "summary": summary,
            "payload": json.dumps(payload, ensure_ascii=False)[:500],
        }
    )
    if isinstance(answer, dict):
        decision = str(answer.get("decision") or "").strip().lower()
        approved = decision in {"approved", "confirm", "yes", "true", "1", "确认"}
    else:
        approved = str(answer or "").strip().lower() in {
            "approved", "confirm", "yes", "true", "1", "确认", "确认执行",
        }
    if not approved:
        return {
            "ok": False,
            "code": "CONFIRMATION_REQUIRED",
            "message": f"用户未确认，已取消执行：{answer!r}",
        }
    return None


#: 仅补“当前用户本人”语义的字段：按 (MCP 工具名, action) 白名单填充，
#: 不碰 attendees 等面向他人的参数，也不覆盖调用方显式传值。
_SELF_USERID_DEFAULTS: dict[tuple[str, str], tuple[str, ...]] = {
    ("app-oa", "approval_submit"): ("creator_userid",),
    ("app-meeting", "meeting_create"): ("admin_userid",),
    ("app-meeting", "meeting_list_by_user"): ("userid",),
}


def _current_wecom_identity(
    db: Any, user_id: str | None,
) -> dict[str, str] | None:
    """苍擎侧解析当前用户绑定的企微外部身份（缓存 + 绑定变化失效）。"""
    if db is None or not user_id:
        return None
    try:
        tenant = resolve_tenant_id(db=db)
    except Exception:  # noqa: BLE001
        tenant = str(getattr(db, "tenant_id", "") or "default")
    url = str(getattr(db, "url", "") or "")
    key = (url, tenant, str(user_id))
    now = time.monotonic()
    ttl = _cache_ttl("CQ_WECOM_IDENTITY_CACHE_TTL_SECONDS", 60.0)
    cached = _IDENTITY_CACHE.get(key)
    if cached is not None and ttl > 0 and (now - cached[0]) < ttl:
        value = cached[1]
        return dict(value) if value is not None else None
    try:
        from cangqing_product.runtime.channels.identity import UserIdentityStore

        value = UserIdentityStore(db).resolve_local_external("wecom", user_id)
    except Exception:  # noqa: BLE001 - 身份解析失败不影响工具暴露
        logger.debug("解析当前用户企微身份失败: user=%s", user_id, exc_info=True)
        value = None
    _IDENTITY_CACHE[key] = (now, dict(value) if value is not None else None)
    return dict(value) if value is not None else None


def _identity_hint(external: dict[str, str] | None, *, user_id: str | None) -> str:
    if not user_id:
        return ""
    if not external:
        return (
            "【当前用户企业微信身份】当前苍擎用户尚未绑定企业微信外部身份；"
            "若操作需要本人 userid，请告知用户在控制台「用户与权限 → 外部身份」"
            "完成绑定，或直接向用户确认 userid。"
        )
    userid = external["external_user_id"]
    name = external.get("display_name") or ""
    who = f"{userid}（{name}）" if name else userid
    return (
        f"【当前用户企业微信身份】当前苍擎用户绑定的企业微信 userid 为 {who}；"
        "凡参数语义为“本人/当前用户/申请人/创建者/管理员”的 userid 直接使用该值；"
        "用户说“帮我/我的/个人”时，日程、会议等资源的本人归属或参与人"
        "（如 admins/attendees 中的本人）也直接使用该值，不要向用户反问；"
        "其余指向他人的 userid 仍按用户明确指出的对象填写。"
    )


def wecom_identity_context(db: Any, user_id: str | None) -> str:
    """每轮上下文注入一次的企业微信身份提示（不再逐工具描述重复拼接）。"""
    return _identity_hint(_current_wecom_identity(db, user_id), user_id=user_id).strip()


def _fill_self_userid(
    args: dict[str, Any], raw_name: str, wecom_userid: str,
) -> dict[str, Any]:
    action = str(args.get("action") or "").strip()
    fields = _SELF_USERID_DEFAULTS.get((raw_name, action))
    if not fields or not wecom_userid:
        return args
    payload = args.get("payload")
    if not isinstance(payload, dict):
        return args
    missing = [
        field for field in fields
        if not str(payload.get(field) or "").strip()
    ]
    if not missing:
        return args
    new_payload = dict(payload)
    for field in missing:
        new_payload[field] = wecom_userid
    return {**args, "payload": new_payload}


def _make_wecom_spec_fn(
    runtime: WecomMcpRuntime,
    tool: ConnectorTool,
    *,
    channel: str | None,
    wecom_userid: str,
) -> tuple[Any, Any]:
    from cangqing_product.runtime.kernel.llm.base import ToolCall, ToolSpec

    name = f"wecom.{tool.name}"
    description = tool.description or ""
    spec = ToolSpec(
        name=name,
        description=description or f"企业微信工具 {tool.name}",
        parameters=tool.input_schema or {"type": "object", "properties": {}},
    )
    raw_name = tool.name

    async def _call(tc: ToolCall) -> Any:
        args = _fill_self_userid(dict(tc.args or {}), raw_name, wecom_userid)
        action = str(args.get("action") or "").strip()
        if action_is_write(description, action):
            denied = _confirm_write(name, action, args.get("payload"), channel)
            if denied is not None:
                return denied
        try:
            return await runtime.call_tool(raw_name, args)
        except Exception as exc:  # noqa: BLE001 - 工具错误回传模型
            return {
                "ok": False,
                "code": "WECOM_MCP_ERROR",
                "message": f"企业微信工具 {raw_name} 调用失败: {exc}",
            }

    return spec, _call


async def materialize_wecom_tool(
    runtime: Any,
    raw_name: str,
    *,
    channel: str | None = None,
    db: Any | None = None,
    user_id: str | None = None,
) -> tuple[Any, Any] | None:
    """按需从已缓存目录取单个企微工具定义并构造调用闭包。"""
    tools = await runtime.list_tools()
    tool = next((item for item in tools if item.name == raw_name), None)
    if tool is None:
        return None
    external = _current_wecom_identity(db, user_id)
    wecom_userid = str((external or {}).get("external_user_id") or "")
    return _make_wecom_spec_fn(
        runtime, tool, channel=channel, wecom_userid=wecom_userid,
    )


async def build_wecom_mcp_tools(
    runtime: WecomMcpRuntime,
    *,
    channel: str | None = None,
    db: Any | None = None,
    user_id: str | None = None,
    meta_out: dict[str, Any] | None = None,
) -> tuple[list[Any], dict[str, Any]]:
    """把已启动的企微 MCP 工具映射为苍擎内核 ToolSpec / 调用函数。

    当前用户身份只在苍擎侧解析：提示文本每轮注入系统上下文一次（通过
    ``meta_out["wecom_identity_hint"]``），不再逐工具描述重复拼接；
    本人字段兜底保留在调用闭包内。MCP 插件保持无用户状态的纯工具集。
    """
    external = _current_wecom_identity(db, user_id)
    hint = _identity_hint(external, user_id=user_id)
    wecom_userid = str((external or {}).get("external_user_id") or "")
    tools = await runtime.list_tools()
    specs: list[Any] = []
    fns: dict[str, Any] = {}
    for tool in tools:
        spec, fn = _make_wecom_spec_fn(
            runtime, tool, channel=channel, wecom_userid=wecom_userid,
        )
        specs.append(spec)
        fns[spec.name] = fn
    if meta_out is not None and specs and hint:
        meta_out["wecom_identity_hint"] = hint
    return specs, fns
