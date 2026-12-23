"""各组件服务装配（§1.1 容器拓扑）+ 渠道/留痕业务路由（任务 4）。

路由分布：
- gateway  ：渠道回调路由预留（企微等，M2 启用转发至 channel 容器）；
- channel  ：渠道插件注册表 + 配置管理 + **Web 渠道对话入口**
  （POST /channels/web/message，控制台对话端用）；
- kernel   ：**留痕事件流只读检索**（GET /audit/events，控制台用）；
- connector：M2 MCP 客户端池（占位）。

M1 降级形态说明：channel 组件经 RunnerInbox 进程内直连 KernelRunner
（同库同入口）；M2 拆容器后替换为 kernel HTTP 客户端，
KernelInbox 协议不变（channels/inbox.py）。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from cangqing_product.runtime.audit.event_types import AuditEventType
from cangqing_product.runtime.kernel.runner.audit import _preview
from cangqing_product.runtime.services.console_api import build_console_kernel_routes
from cangqing_product.runtime.services.console_gateway import build_console_gateway
from cangqing_product.runtime.services.health import build_health_app
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.vector import get_vector_store

logger = logging.getLogger("cangqing_product.runtime.services")


def _check_database() -> tuple[bool, str]:
    db = Database()
    # 连接串可能含数据库密码；健康端点只暴露后端类型，不回显 URL。
    return db.healthy(), f"backend={db.backend}"


def _check_schema() -> tuple[bool, str]:
    db = Database()
    ok = db.schema_current()
    from cangqing_product.runtime.storage.db import CURRENT_VERSION, TABLES

    return (
        ok,
        f"§7 {len(TABLES)} 表齐全 + migration {CURRENT_VERSION} 已应用"
        if ok
        else "schema 未初始化（先跑 storage.cli init）",
    )


def _check_vector() -> tuple[bool, str]:
    store = get_vector_store()
    healthy = store.healthy()
    # Chroma（默认持久化）与 Qdrant 都算正常；进程内实现是极端兜底
    ok = healthy and store.backend in ("qdrant", "chroma")
    if ok:
        suffix = f" url={getattr(store, 'url', '')}" if store.backend == "qdrant" else ""
        detail = f"backend={store.backend}{suffix}"
    else:
        detail = (
            f"backend={store.backend} 不可用（检查 CQ_CHROMA_DIR/Chroma 目录权限，"
            "或到控制台「知识库 → 知识库设置」检查向量库配置）"
        )
    return ok, detail


def _check_placeholder(name: str) -> tuple[bool, str]:
    return True, f"{name} 业务路由由后续任务挂载（M1 底座仅健康检查）"


def component_checks(component: str) -> dict[str, object]:
    """各组件检查项装配（HTTP /healthz 与容器探针共用）。"""
    if component == "kernel":
        # kernel：DB 是核心依赖（checkpointer 落库、记忆三区、留痕写入全在其上）
        return {
            "database": _check_database,
            "schema": _check_schema,
            "vector_store": _check_vector,  # qdrant 降级 → degraded 不停摆
        }
    if component == "gateway":
        return {"service": lambda: _check_placeholder("console web")}
    if component == "scheduler":
        # 调度组件与 kernel 共用 DB/schema；租约状态由 /schedules/tick 调试口暴露
        return {"database": _check_database, "schema": _check_schema}
    if component == "channel":
        return {"service": _check_channels}
    if component == "connector":
        return {"service": lambda: _check_placeholder("MCP 客户端池（M2）")}
    raise ValueError(f"未知组件: {component}")


# ---------------------------------------------------------------- channel
def _channel_runtime(tenant_id: str | None = None) -> Any:
    """返回指定租户的渠道运行态。

    Web 对话、SteerHub、配置、账号和身份存储都不能跨租户共享；插件清单是
    进程级只读元数据，但也放在各租户 state 中以保持调用方式不变。
    """
    global _CHANNEL_STATE
    from cangqing_product.runtime.storage.tenant import resolve_tenant_id

    tenant = resolve_tenant_id(tenant_id)
    cached = _CHANNEL_RUNTIMES.get(tenant)
    if cached is not None:
        if tenant == "default":
            _CHANNEL_STATE = cached
        return cached

    from cangqing_product.runtime.channels import (
        ChannelConfigStore,
        RunnerInbox,
        discover_plugins,
        load_runtime,
    )
    from cangqing_product.runtime.kernel.runner.executor import KernelRunner
    from cangqing_product.runtime.kernel.runner.steering import SteerHub
    from cangqing_product.runtime.storage.tenant import tenant_scope

    with tenant_scope(tenant):
        db = Database(tenant_id=tenant)
        runner = KernelRunner(db, steer_hub=SteerHub(), tenant_id=tenant)
        plugins = discover_plugins()
        config = ChannelConfigStore(db, tenant_id=tenant)
        web_cls = load_runtime(plugins["web"].runtime)
        web = web_cls(
            inbox=RunnerInbox(runner),
            credentials=config.credentials("web"),
        )
        from cangqing_product.runtime.channels.manager import ChannelManager

        state = {
            "tenant_id": tenant,
            "db": db,
            "plugins": plugins,
            "config": config,
            "runner": runner,
            "web": web,
            "manager": ChannelManager(db, runner, config),
        }
    _CHANNEL_RUNTIMES[tenant] = state
    if tenant == "default":
        _CHANNEL_STATE = state
    return state


_CHANNEL_STATE: dict[str, Any] | None = None
_CHANNEL_RUNTIMES: dict[str, dict[str, Any]] = {}
_CONNECT_STORES: dict[tuple[Any, ...], Any] = {}
#: 主动出站后台投递（仅渠道宿主进程启动）
_OUTBOX_STATE: dict[str, Any] = {"service": None, "task": None}
#: 企微应用回调服务缓存（P1；通用回调入口按租户复用）
_WECOM_CALLBACK_SERVICES: dict[str, Any] = {}


class _AccountConfigAdapter:
    """把 ChannelConfigStore 的 credentials/upsert 适配到单个渠道账号。

    扫码/授权连接结果只写入该渠道账号自身凭据，不触碰 legacy ``channel_config``。
    """

    def __init__(self, store: Any, account_id: str) -> None:
        self.store = store
        self.account_id = account_id

    def credentials(self, channel_name: str) -> dict[str, Any]:
        return self.store.account_credentials(self.account_id)

    def get(self, channel_name: str) -> None:
        return None

    def upsert(
        self, channel_name: str, *, enabled: bool = True,
        credentials: dict[str, Any] | None = None,
    ) -> Any:
        return self.store.update(
            self.account_id, credentials=credentials or {}, enabled=enabled,
        )


def _connect_store(name: str, tenant_id: str | None = None) -> Any:
    """惰性加载指定租户的渠道扫码连接器。"""
    state = _channel_runtime(tenant_id)
    plugin = state["plugins"].get(name)
    if plugin is None or not plugin.connect:
        return None
    key = (state["tenant_id"], name)
    if key not in _CONNECT_STORES:
        from cangqing_product.runtime.channels.registry import load_runtime

        cls = load_runtime(plugin.connect)
        _CONNECT_STORES[key] = cls(state["config"])
    return _CONNECT_STORES[key]


def _account_connect_store(state: dict[str, Any], account: dict[str, Any]) -> Any:
    """按账号隔离的扫码连接器（会话与写入均绑定单个账号）。"""
    name = str(account.get("channel_name") or "")
    plugin = state["plugins"].get(name)
    if plugin is None or not plugin.connect:
        return None
    key = (state["tenant_id"], name, str(account.get("id") or ""))
    if key not in _CONNECT_STORES:
        from cangqing_product.runtime.channels.registry import load_runtime

        cls = load_runtime(plugin.connect)
        adapter = _AccountConfigAdapter(state["manager"].accounts, key[2])
        _CONNECT_STORES[key] = cls(adapter)
    return _CONNECT_STORES[key]


def reset_channel_runtime() -> None:
    """重置全部租户渠道运行态（测试隔离用；生产不调用）。"""
    global _CHANNEL_STATE, _CHANNEL_RUNTIMES, _CONNECT_STORES
    _CHANNEL_STATE = None
    _CHANNEL_RUNTIMES = {}
    _CONNECT_STORES = {}
    _WECOM_CALLBACK_SERVICES.clear()


def _first_active_employee(state: dict[str, Any]) -> str:
    try:
        rows = state["db"].query(
            "SELECT id FROM employee WHERE status = ? AND tenant_id = ? "
            "ORDER BY created_at ASC LIMIT 1",
            ("active", state["tenant_id"]),
        )
        return str(rows[0][0]) if rows else ""
    except Exception:  # noqa: BLE001 - 旧库未迁移时视为未配置
        return ""


def _wecom_callback_service(
    tenant: str,
) -> tuple[Any | None, Any | None]:
    """构建/复用租户级企微应用回调服务。返回 ``(service, settings)``。"""
    from cangqing_product.runtime.wecom.client import (
        DEFAULT_BASE_URL,
        DEFAULT_TIMEOUT_SECONDS,
    )
    from cangqing_product.runtime.wecom.settings import WecomAppSettings

    state = _channel_runtime(tenant)
    env_settings = WecomAppSettings.from_env()
    settings = env_settings
    try:
        account = state["manager"].accounts.first_app_account("wecom")
    except Exception:  # noqa: BLE001 - 旧库未迁移
        account = None
    if account is not None:
        try:
            acc = state["manager"].accounts.runtime_credentials(account["id"])
        except Exception:  # noqa: BLE001
            acc = {}
        account_settings = WecomAppSettings(
            corp_id=str(acc.get("corp_id") or ""),
            app_secret=str(acc.get("app_secret") or ""),
            agent_id=int(acc.get("agent_id") or 0),
            base_url=str(
                acc.get("base_url")
                or (env_settings.base_url if env_settings else DEFAULT_BASE_URL)
            ),
            timeout=float(
                acc.get("timeout")
                or (env_settings.timeout if env_settings else DEFAULT_TIMEOUT_SECONDS)
            ),
            directory_cache_ttl=(
                env_settings.directory_cache_ttl if env_settings else 300.0
            ),
            callback_token=str(acc.get("callback_token") or ""),
            encoding_aes_key=str(acc.get("encoding_aes_key") or ""),
            employee_id=str(
                acc.get("employee_id") or account.get("employee_id") or ""
            ),
            project_id=str(acc.get("project_id") or ""),
            tenant_id=tenant,
        )
        if (
            account_settings.corp_id
            and account_settings.app_secret
            and account_settings.callback_token
            and account_settings.encoding_aes_key
        ):
            settings = account_settings
    if (
        settings is None
        or not settings.callback_token
        or not settings.encoding_aes_key
    ):
        return None, settings
    cached = _WECOM_CALLBACK_SERVICES.get(tenant)
    if cached is not None:
        return cached, settings

    try:
        creds = state["config"].credentials("wecom") or {}
    except Exception:  # noqa: BLE001 - 未配置旧渠道凭据
        creds = {}
    employee_id = (
        settings.employee_id
        or str(creds.get("employee_id") or "")
        or _first_active_employee(state)
    )
    project_id = settings.project_id or str(creds.get("project_id") or "")

    from cangqing_product.runtime.wecom.crypto import WecomCrypto
    from cangqing_product.runtime.wecom.inbound import WecomCallbackService

    async def deliver(employee_id: str, envelope: Any) -> Any:
        from cangqing_product.runtime.channels.inbox import RunnerInbox

        inbox = RunnerInbox(state["runner"], identity_store=state["manager"].identity)
        return await inbox(employee_id, envelope)

    async def reply(parsed: dict[str, Any], text: str) -> None:
        from cangqing_product.runtime.wecom.message import send_text

        async with settings.client() as client:
            chat_id = str(parsed.get("chat_id") or "").strip()
            if chat_id:
                await send_text(
                    client, text, chat_id=chat_id, agent_id=settings.agent_id
                )
            else:
                await send_text(
                    client, text,
                    to_user=str(parsed.get("from_user") or ""),
                    agent_id=settings.agent_id,
                )

    service = WecomCallbackService(
        crypto=WecomCrypto(
            settings.callback_token, settings.encoding_aes_key, settings.corp_id
        ),
        employee_id=employee_id,
        project_id=project_id,
        account_id=str(account["id"]) if account else "",
        deliver=deliver,
        reply=reply,
    )
    _WECOM_CALLBACK_SERVICES[tenant] = service
    return service, settings


def _invalidate_wecom_callback(tenant: str | None) -> None:
    _WECOM_CALLBACK_SERVICES.pop(str(tenant or "default"), None)


async def _sync_wecom_mcp_tools(state: dict[str, Any]) -> None:
    """企微自建应用配置变更后，同步 Node MCP 工具进程（启动/重启/停止）。"""
    try:
        from cangqing_product.runtime.wecom.mcp_tools import (
            refresh_wecom_mcp_runtime,
        )

        await refresh_wecom_mcp_runtime(state["db"])
    except Exception:  # noqa: BLE001 - 配置已保存，工具进程失败只记录日志
        logger.exception("企微 MCP 工具进程同步失败")


def _check_channels() -> tuple[bool, str]:
    """channel 组件健康：default 插件注册表与 web 渠道可实例化。"""
    try:
        state = _channel_runtime("default")
        names = sorted(state["plugins"].keys())
        enabled = state["config"].is_enabled("web")
        return True, f"registered={names} web_enabled={enabled}"
    except Exception as e:  # noqa: BLE001 - 健康检查吞异常
        return False, f"channel runtime 不可用: {e!r}"


class WebMessageIn(BaseModel):
    """Web 渠道一轮对话请求（控制台对话端）。"""

    employee_id: str = Field(description="目标数字员工 id")
    chat_id: str = Field(description="会话窗口标识（控制台侧生成）")
    user_id: str = Field(description="发起用户标识（auth 层映射用）")
    text: str = Field(description="用户消息文本")
    mentions: list[str] = Field(
        default_factory=list, description="本轮显式 @ 的员工 id（单轮生效）"
    )
    session_id: str | None = Field(
        default=None, description="续接会话 id（首轮不传，由响应返回后续传）"
    )
    reasoning_effort: str | None = Field(
        default=None, description="推理等级：auto/off/low/medium/high/max（auto 走模型默认）"
    )
    attachments: list[str] = Field(
        default_factory=list, description="本轮附带的项目工作区文件相对路径"
    )


class WebSteerIn(BaseModel):
    """运行中会话的插队/引导消息（docs/38 阶段 B：下一个模型步边界注入）。"""

    session_id: str = Field(description="运行中会话 id")
    text: str = Field(description="插入消息文本")
    user_id: str = Field(default="console-user", description="发起用户标识")
    client_msg_id: str | None = Field(default=None, description="前端幂等 id（预留）")


class WebStopIn(BaseModel):
    """停止运行中会话当前回合（docs/38 阶段 C）。"""

    session_id: str = Field(description="要停止的会话 id")


class WebResumeIn(BaseModel):
    """Web 渠道中断恢复请求（人工确认类工具，控制台弹确认后回填）。"""

    session_id: str = Field(description="发生中断的会话 id")
    resume_value: Any = Field(default=None, description="人工确认回填值（如“确认”）")


class WebBranchIn(BaseModel):
    """基于当前会话上下文创建分支会话（docs/41）。"""

    session_id: str = Field(description="源会话 id")
    user_id: str = Field(default="console-user", description="分支会话归属用户")
    up_to_index: int | None = Field(
        default=None, ge=0,
        description="以此前第 N 条消息（0 基、含）为分支点；为空复制整段会话",
    )


class ChannelConfigIn(BaseModel):
    """渠道配置表单提交（ChannelSetupSpec 自动生成的表单回传）。"""

    enabled: bool
    credentials: dict[str, Any] | None = None


class ChannelAttachmentIn(BaseModel):
    """主动出站附件（本地绝对路径；渠道按自身协议上传）。"""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="", max_length=200)
    size: int = 0
    mime_type: str | None = None
    ref: str = Field(min_length=1, max_length=1024)


class ChannelMessageIn(BaseModel):
    """主动出站消息（控制台/开放 API 触发）。"""

    chat_id: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=20000)
    account_id: str | None = Field(default=None, max_length=100)
    reply_to: str | None = Field(default=None, max_length=200)
    attachments: list[ChannelAttachmentIn] = Field(default_factory=list)
    idempotency_key: str | None = Field(default=None, max_length=200)


class ChannelAccountIn(BaseModel):
    """新建渠道账号实例；channel_name 只在创建时使用。"""

    channel_name: str = Field(min_length=1, max_length=64)
    label: str = Field(default="", max_length=100)
    employee_id: str = Field(default="", max_length=100)
    owner_user_id: str | None = None
    enabled: bool = True
    credentials: dict[str, Any] | None = None
    extra: dict[str, Any] = Field(default_factory=dict)
    mode: str = Field(default="bot", pattern="^(app|bot)$")
    visibility: str = Field(default="private", pattern="^(private|shared)$")
    scope: str | None = Field(default=None, pattern="^(company|department|personal)$")
    department_id: str = Field(default="", max_length=64)
    unauth_reply: str = Field(default="", max_length=200)
    project_id: str = Field(default="", max_length=64)


class ChannelAccountUpdateIn(BaseModel):
    label: str | None = Field(default=None, max_length=100)
    employee_id: str | None = Field(default=None, max_length=100)
    owner_user_id: str | None = None
    enabled: bool | None = None
    credentials: dict[str, Any] | None = None
    clear_credentials: bool = False
    extra: dict[str, Any] | None = None
    mode: str | None = Field(default=None, pattern="^(app|bot)$")
    visibility: str | None = Field(default=None, pattern="^(private|shared)$")
    scope: str | None = Field(default=None, pattern="^(company|department|personal)$")
    department_id: str | None = Field(default=None, max_length=64)
    unauth_reply: str | None = Field(default=None, max_length=200)
    project_id: str | None = Field(default=None, max_length=64)


class ChannelAccountMemberIn(BaseModel):
    user_id: str = Field(min_length=1, max_length=100)
    role: str = Field(default="member", pattern="^(manager|member)$")


class ChannelAccountGrantIn(BaseModel):
    principal_type: str = Field(default="user", pattern="^(user|department)$")
    principal_id: str = Field(min_length=1, max_length=200)
    role: str = Field(default="use", pattern="^(use|manager|member)$")


class ChannelAccountGrantsIn(BaseModel):
    items: list[ChannelAccountGrantIn] | None = None
    principal_type: str | None = Field(default=None, pattern="^(user|department)$")
    principal_id: str | None = Field(default=None, max_length=200)
    role: str | None = Field(default=None, pattern="^(use|manager|member)$")


class ChannelAccountGrantDeleteIn(BaseModel):
    principal_type: str | None = Field(default=None, pattern="^(user|department)$")
    principal_id: str | None = Field(default=None, max_length=200)
    role: str | None = Field(default=None, pattern="^(use|manager|member)$")


class ChannelIdentityBindIn(BaseModel):
    channel: str = Field(min_length=1, max_length=64)
    external_user_id: str = Field(min_length=1, max_length=200)
    user_id: str = Field(min_length=1, max_length=200)
    display_name: str = Field(default="", max_length=100)
    external_union_id: str = Field(default="", max_length=200)


class ChannelDepartmentBindIn(BaseModel):
    channel: str = Field(min_length=1, max_length=64)
    external_dept_id: str = Field(min_length=1, max_length=200)
    department_id: str = Field(min_length=1, max_length=64)


class ChannelOrgSyncIn(BaseModel):
    dry_run: bool = True
    auto_create: bool = False
    root_external_dept_id: str = Field(default="", max_length=200)
    default_department_id: str = Field(default="", max_length=64)
    remove_stale: bool = False


class ChannelConnectStartIn(BaseModel):
    force: bool = False
    domain: str | None = None


class ChannelConnectPollIn(BaseModel):
    session_id: str = Field(min_length=1)
    verify_code: str | None = None


class ChannelConnectCancelIn(BaseModel):
    session_id: str = Field(min_length=1)


def _runtime_ready_channels() -> set[str]:
    """有真实消息运行时的渠道（与 ChannelManager 单一来源对齐）。"""
    from cangqing_product.runtime.channels.manager import RUNTIME_READY

    return set(RUNTIME_READY)


def _runresult_to_dict(result: Any) -> dict[str, Any]:
    """RunResult → HTTP JSON（含全程事件 id 列表，控制台留痕跳转用）。"""
    if result is None:
        return {}
    return {
        "employee_id": result.employee_id,
        "session_id": result.session_id,
        "status": result.status,
        "final_text": result.final_text,
        "interrupts": result.interrupts,
        "event_ids": result.event_ids,
        "event_count": len(result.event_ids),
        "meta": result.meta,
    }


def _build_channel_routes(app: FastAPI) -> None:
    from cangqing_product.runtime.services.console_api import _install_tenant_middleware

    _install_tenant_middleware(app)

    def _web_actor(request: Request) -> tuple[str, str]:
        """返回网关注入的身份；认证关闭时沿用开发管理员。"""
        from cangqing_product.runtime.services.auth import ROLE_ADMIN, require_proxy_auth
        from cangqing_product.runtime.services.console_api import _actor_role

        if require_proxy_auth():
            return _actor_role(request)
        return "dev", ROLE_ADMIN

    def _actor_authz(request: Request) -> tuple[dict[str, Any], str, str, Any, bool]:
        """请求身份 → (state, actor, role, authz, is_admin)。"""
        from cangqing_product.runtime.auth import rbac
        from cangqing_product.runtime.services.auth import ROLE_ADMIN, require_proxy_auth
        from cangqing_product.runtime.services.console_api import _actor_role

        if require_proxy_auth():
            actor, role = _actor_role(request)
        else:
            actor, role = "dev", ROLE_ADMIN
        tenant = rbac.request_tenant(request)
        state = _channel_runtime(tenant)
        authz = rbac.get_authz(tenant, actor, legacy_role=role)
        is_admin = role == "admin"
        if not is_admin and authz is not None:
            try:
                is_admin = bool(authz.can("system.manage", require_company=True))
            except Exception:  # noqa: BLE001
                is_admin = False
        return state, actor, role, authz, is_admin

    def _can_company_manage(authz: Any, is_admin: bool) -> bool:
        if is_admin:
            return True
        if authz is None:
            return False
        try:
            return bool(authz.can("channel.company.manage", require_company=True))
        except Exception:  # noqa: BLE001
            return False

    def _can_manage_identity(authz: Any, is_admin: bool) -> bool:
        """外部身份映射归属用户/组织/渠道身份管理权限。"""
        if is_admin:
            return True
        if authz is None:
            return False
        for code in ("user.manage", "org.manage", "channel.company.manage"):
            try:
                if authz.can(code, require_company=True):
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def _same_user(tenant: str, left: str, right: str, db: Any) -> bool:
        if not left or not right:
            return False
        if left == right:
            return True
        try:
            from cangqing_product.runtime.auth.user_ref import user_ref_set

            return bool(
                user_ref_set(tenant, left, db=db)
                & user_ref_set(tenant, right, db=db)
            )
        except Exception:  # noqa: BLE001
            return left == right

    def _is_weixin_personal_owner(
        tenant: str, account: dict[str, Any] | None, actor: str, db: Any,
    ) -> bool:
        """微信个人号只属于归属人本人：非微信渠道恒为 True，微信仅 owner 为 True。"""
        if not account or str(account.get("channel_name") or "") != "weixin":
            return True
        owner = str(account.get("owner_user_id") or "").strip()
        return bool(owner) and _same_user(tenant, owner, actor, db)

    def _validate_department(tenant: str, dept_id: str) -> tuple[dict[str, Any] | None, JSONResponse | None]:
        from cangqing_product.runtime.storage import org

        dept_id = str(dept_id or "").strip()
        if not dept_id:
            return None, JSONResponse(
                {"detail": "部门级账号必须指定归属部门"}, status_code=400
            )
        dept = org.get_department(tenant, dept_id)
        if dept is None:
            return None, JSONResponse({"detail": "归属部门不存在"}, status_code=404)
        if dept.get("status") != "active":
            return None, JSONResponse({"detail": "归属部门已停用"}, status_code=409)
        return dept, None

    def _authorize_web_session(
        state: dict[str, Any], request: Request, session_id: str, *, write: bool,
        allow_archived: bool = False,
    ) -> tuple[str, str, str]:
        """校验项目 ACL/归档状态，返回 (actor, role, project_id)。

        非项目 Web 会话由渠道 allow_from 与 session.user_id 共同限制；
        项目会话必须与 /projects 和 Core BFF 使用同一套 owner/member/viewer 规则；
        外部渠道会话（P3a 工作区续聊）按渠道账号可见性判定（session_visible）。
        """
        actor, role = _web_actor(request)
        rows = state["db"].query(
            "SELECT project_id, user_id, channel FROM session "
            "WHERE id = ? AND tenant_id = ?",
            (session_id, state["tenant_id"]),
        )
        if not rows:
            return actor, role, ""
        channel = str(rows[0][2] or "")
        project_id = str(rows[0][0] or "")
        if not project_id and channel not in ("", "web"):
            from cangqing_product.runtime.auth import rbac
            from cangqing_product.runtime.kernel import channel_sessions
            from cangqing_product.runtime.services.auth import require_proxy_auth

            authz = None
            if require_proxy_auth():
                try:
                    authz = rbac.get_authz(
                        state["tenant_id"], actor, legacy_role=role, db=state["db"],
                    )
                except Exception:  # noqa: BLE001 - 权限解析失败按最小权限处理
                    authz = None
            is_admin = role == "admin" or bool(
                authz is not None
                and authz.can("system.manage", require_company=True)
            )
            if channel_sessions.session_visible(
                state["db"], state["tenant_id"], session_id, actor,
                is_admin=is_admin, authz=authz,
            ) is None:
                raise HTTPException(403, "无权操作该外部会话")
            return actor, role, project_id
        if channel in ("subagent", "team"):
            raise HTTPException(404, "会话不存在")
        if not project_id:
            from cangqing_product.runtime.auth.user_ref import user_ref_set
            from cangqing_product.runtime.services.auth import require_proxy_auth

            if require_proxy_auth() and role != "admin":
                refs = user_ref_set(state["tenant_id"], actor, db=state["db"])
                if str(rows[0][1] or "") not in (refs or {str(actor)}):
                    raise HTTPException(404, "会话不存在")
            return actor, role, ""
        from cangqing_product.runtime.kernel.projects import ProjectStore

        store = ProjectStore(state["db"])
        project = store.get(project_id, include_archived=True)
        if project is None:
            raise HTTPException(404, "项目不存在")
        if role != "admin":
            project_role = store.role(project_id, actor)
            if project_role is None:
                # 与项目读取接口一致：不向无权限用户暴露项目/会话是否存在。
                raise HTTPException(404, "会话不存在")
            if write and project_role == "viewer":
                raise HTTPException(403, "只读成员不能修改项目内容")
        if write and not allow_archived and project.get("status") == "archived":
            raise HTTPException(409, "项目已归档，请先恢复后再执行此操作")
        return actor, role, project_id

    @app.get("/channels")
    async def list_channels(request: Request) -> dict:
        """渠道插件清单 + 启用状态 + 配置表单声明（控制台渠道管理页）。"""
        state = _channel_runtime(getattr(request.state, "tenant_id", None))
        actor = ""
        is_admin = False
        out = []
        for name, plugin in sorted(state["plugins"].items()):
            cfg = state["config"].get(name)
            out.append(
                {
                    "name": name,
                    "display_name": plugin.display_name,
                    "enabled": state["config"].is_enabled(name),
                    "setup": plugin.setup.model_dump(),
                    "dependencies": list(plugin.dependencies),
                    "connect_kind": plugin.connect_kind,
                    "connectable": bool(plugin.connect),
                    "official_url": plugin.official_url,
                    "connected": bool(cfg and cfg.enabled and cfg.credentials),
                    "runtime_ready": name == "web" or name in _runtime_ready_channels(),
                    "runtime": state["manager"].runtime_status().get(name, []),
                    # 只回字段名集合，不回凭据明文（控制台只展示“已配置哪些字段”）
                    "credential_keys": sorted(cfg.credentials.keys()) if cfg else [],
                    # 非敏感当前值（仅绑定类标识），供控制台表单回显
                    "public_config": (
                        {
                            key: cfg.credentials[key]
                            for key in ("employee_id", "project_id")
                            if cfg.credentials.get(key)
                        }
                        if cfg
                        else {}
                    ),
                }
            )
        try:
            from cangqing_product.runtime.auth import rbac
            from cangqing_product.runtime.services.console_api import _actor_role

            actor, role = _actor_role(request)
            authz = rbac.get_authz(
                state["tenant_id"], actor, legacy_role=role, db=state["db"],
            )
            is_admin = role == "admin"
            if not is_admin and authz is not None:
                try:
                    is_admin = bool(authz.can("system.manage", require_company=True))
                except Exception:  # noqa: BLE001
                    is_admin = False
            accounts = state["manager"].accounts.list_visible(
                actor, is_admin=is_admin, authz=authz,
            )
        except Exception:  # noqa: BLE001 - 权限解析失败时不回退全量账号
            logger.warning("渠道账号权限过滤失败，退回最小可见范围", exc_info=True)
            try:
                from cangqing_product.runtime.services.console_api import _actor_role

                actor, role = _actor_role(request)
                accounts = state["manager"].accounts.list_visible(
                    actor, is_admin=(role == "admin"),
                )
            except Exception:  # noqa: BLE001
                accounts = []
        # 微信个人号只属于归属人个人：管理员列表不暴露他人个人微信机器人，
        # 非归属人（含被授权用户）只读展示、不允许管理或扫码。
        filtered_accounts: list[dict[str, Any]] = []
        for item in accounts:
            if str(item.get("channel_name") or "") != "weixin":
                filtered_accounts.append(item)
                continue
            is_owner = _is_weixin_personal_owner(
                state["tenant_id"], item, actor, state["db"],
            )
            if is_owner:
                filtered_accounts.append(item)
                continue
            if is_admin:
                continue
            perms = dict(item.get("permissions") or {})
            perms.update(
                can_manage=False, can_operate=False, can_connect=False,
                can_manage_members=False,
            )
            filtered_accounts.append({**item, "permissions": perms})
        return {"channels": out, "accounts": filtered_accounts}

    @app.get("/channel-identities")
    async def list_channel_identities(request: Request, channel: str | None = None) -> dict:
        """外部身份与本地账号映射；user_id 为空字符串表示待绑定。"""
        state, _actor, _role, authz, is_admin = _actor_authz(request)
        if not _can_manage_identity(authz, is_admin):
            raise HTTPException(
                403, "该操作需要用户/组织/公司级渠道管理权限",
            )
        identity = state["manager"].identity
        if identity is None:
            return {"items": [], "users": []}
        return {
            "items": identity.list_bindings(channel),
            "users": identity.list_app_users(),
        }

    @app.put("/channel-identities/bind")
    async def bind_channel_identity(request: Request, body: ChannelIdentityBindIn) -> Any:
        state, actor, _role, authz, is_admin = _actor_authz(request)
        if not _can_manage_identity(authz, is_admin):
            return JSONResponse(
                {"detail": "该操作需要用户/组织/公司级渠道管理权限"},
                status_code=403,
            )
        identity = state["manager"].identity
        if identity is None:
            return JSONResponse({"detail": "用户身份表不可用，请先执行 migration 031"}, status_code=400)
        identity.bind(
            body.channel, body.external_user_id, body.user_id,
            display_name=body.display_name,
            external_union_id=body.external_union_id,
        )
        try:
            from cangqing_product.runtime.audit.admin import record_admin_action

            record_admin_action(
                state["db"], actor=actor, action="channel_identity_bind",
                target=f"{body.channel}:{body.external_user_id}",
                detail={"user_id": body.user_id},
            )
        except Exception:  # noqa: BLE001
            logger.exception("渠道身份绑定留痕失败")
        return {"detail": "ok"}

    # ------------------------------------------- 外部平台部门映射（P3）
    @app.get("/channel-departments")
    async def list_channel_departments(
        request: Request, channel: str | None = None,
    ) -> dict:
        state, _actor, _role, authz, is_admin = _actor_authz(request)
        if not _can_company_manage(authz, is_admin):
            raise HTTPException(
                403, "该操作需要 channel.company.manage 权限（公司级渠道管理员）",
            )
        from cangqing_product.runtime.channels.org_sync import ChannelOrgSyncService

        return ChannelOrgSyncService(
            state["db"], tenant_id=state["tenant_id"],
        ).status(channel)

    @app.post("/channel-org/sync/{channel}")
    async def sync_channel_org(
        request: Request, channel: str, body: ChannelOrgSyncIn,
    ) -> JSONResponse:
        """外部平台部门树同步：dry-run 预览 / apply 落库（边界 4）。"""
        state, actor, _role, authz, is_admin = _actor_authz(request)
        if not _can_company_manage(authz, is_admin):
            return JSONResponse(
                {"detail": "该操作需要 channel.company.manage 权限（公司级渠道管理员）"},
                status_code=403,
            )
        name = str(channel or "").strip().lower()
        if name == "weixin":
            return JSONResponse(
                {
                    "detail": "微信个人号不支持企业组织同步（仅支持企业微信/飞书/钉钉）",
                    "code": "unsupported",
                },
                status_code=400,
            )
        if name not in state["plugins"] or name == "web":
            return JSONResponse(
                {"detail": f"未注册或不支持同步的渠道: {name!r}"},
                status_code=400,
            )
        store = state["manager"].accounts
        account = store.first_company_app_account(name)
        if account is None:
            return JSONResponse(
                {
                    "detail": (
                        f"凭据缺失：请先在渠道管理中配置 {name} 公司级自建应用账号"
                        "（mode=app, scope=company）"
                    ),
                    "code": "credentials_missing",
                },
                status_code=400,
            )
        credentials = store.account_credentials(account["id"])
        from cangqing_product.runtime.channels.org_sync import (
            ChannelOrgSyncService,
            OrgSyncError,
        )

        service = ChannelOrgSyncService(state["db"], tenant_id=state["tenant_id"])
        try:
            result = await service.sync(
                name,
                credentials=credentials,
                dry_run=body.dry_run,
                auto_create=body.auto_create,
                root_external_dept_id=body.root_external_dept_id,
                default_department_id=body.default_department_id,
                remove_stale=body.remove_stale,
            )
        except OrgSyncError as exc:
            logger.warning(
                "渠道组织同步失败: channel=%s actor=%s code=%s msg=%s",
                name, actor, exc.code, exc.message,
            )
            return JSONResponse(
                {"detail": exc.message, "code": exc.code},
                status_code=exc.status_code,
            )
        try:
            from cangqing_product.runtime.audit.admin import record_admin_action

            counts = result.get("counts") or {}
            record_admin_action(
                state["db"], actor=actor, action="channel_org_sync", target=name,
                detail={
                    "dry_run": bool(body.dry_run),
                    "auto_create": bool(body.auto_create),
                    "counts": counts,
                    "unmapped_departments": counts.get("departments_unmapped", 0),
                    "unmatched_members": counts.get("members_unmatched", 0),
                    "errors": len(result.get("errors") or []),
                },
            )
        except Exception:  # noqa: BLE001
            logger.exception("渠道组织同步留痕失败")
        return JSONResponse(result)

    @app.put("/channel-departments/bind")
    async def bind_channel_department(
        request: Request, body: ChannelDepartmentBindIn,
    ) -> Any:
        state, actor, _role, authz, is_admin = _actor_authz(request)
        if not _can_company_manage(authz, is_admin):
            return JSONResponse(
                {"detail": "该操作需要 channel.company.manage 权限（公司级渠道管理员）"},
                status_code=403,
            )
        channel = body.channel.strip().lower()
        if channel not in state["plugins"] or channel == "web":
            return JSONResponse(
                {"detail": f"未注册或不支持映射的渠道: {channel!r}"},
                status_code=400,
            )
        identity = state["manager"].identity
        if identity is None:
            return JSONResponse(
                {"detail": "用户身份表不可用，请先执行 migration 031"},
                status_code=400,
            )
        try:
            binding = identity.bind_department(
                channel, body.external_dept_id, body.department_id,
            )
        except ValueError as exc:
            message = str(exc)
            return JSONResponse(
                {"detail": message},
                status_code=404 if "不存在" in message else 409,
            )
        try:
            from cangqing_product.runtime.audit.admin import record_admin_action

            record_admin_action(
                state["db"], actor=actor, action="channel_department_bind",
                target=f"{channel}:{body.external_dept_id}",
                detail={"department_id": binding["department_id"]},
            )
        except Exception:  # noqa: BLE001
            logger.exception("渠道部门映射留痕失败")
        return {"detail": "ok", "binding": binding}

    @app.delete("/channel-departments/{channel}/{external_dept_id}")
    async def remove_channel_department(
        request: Request, channel: str, external_dept_id: str,
    ) -> Any:
        state, actor, _role, authz, is_admin = _actor_authz(request)
        if not _can_company_manage(authz, is_admin):
            return JSONResponse(
                {"detail": "该操作需要 channel.company.manage 权限（公司级渠道管理员）"},
                status_code=403,
            )
        identity = state["manager"].identity
        if identity is None:
            return JSONResponse(
                {"detail": "用户身份表不可用，请先执行 migration 031"},
                status_code=400,
            )
        if not identity.remove_department_binding(channel, external_dept_id):
            return JSONResponse({"detail": "部门映射不存在"}, status_code=404)
        try:
            from cangqing_product.runtime.audit.admin import record_admin_action

            record_admin_action(
                state["db"], actor=actor, action="channel_department_unbind",
                target=f"{channel}:{external_dept_id}", detail={},
            )
        except Exception:  # noqa: BLE001
            logger.exception("渠道部门映射解除留痕失败")
        return {"detail": "ok"}

    @app.post("/channel-accounts")
    async def create_channel_account(request: Request, body: ChannelAccountIn) -> JSONResponse:
        state, actor, role, authz, is_admin = _actor_authz(request)
        if body.channel_name not in state["plugins"] or body.channel_name == "web":
            return JSONResponse({"detail": "仅支持非 Web 渠道的多实例"}, status_code=400)
        if body.channel_name not in _runtime_ready_channels():
            return JSONResponse({"detail": "该渠道暂无消息运行时"}, status_code=400)
        mode = body.mode
        scope = (
            body.scope
            or ("company" if mode == "app" else "personal")
        ).strip().lower()
        if mode == "app" and scope != "company":
            return JSONResponse(
                {"detail": "自建应用仅支持公司级作用域"}, status_code=400
            )
        can_company = _can_company_manage(authz, is_admin)
        tenant = state["tenant_id"]
        owner: str | None = body.owner_user_id
        department_id = body.department_id.strip()
        if body.channel_name == "weixin":
            # 微信个人号按官方设定只属于用户个人：只能个人级机器人、只能本人绑定。
            if mode != "bot" or scope != "personal":
                return JSONResponse(
                    {"detail": "微信个人号仅支持个人级机器人（不支持公司级/部门级/自建应用）"},
                    status_code=400,
                )
            requested_owner = str(body.owner_user_id or "").strip()
            if requested_owner and not _same_user(tenant, requested_owner, actor, state["db"]):
                return JSONResponse(
                    {"detail": "微信个人号只能由本人创建绑定，管理员不能代为配置"},
                    status_code=403,
                )
            owner = actor
        if scope == "company":
            if not can_company:
                return JSONResponse(
                    {"detail": "仅公司级渠道管理员可以创建公司级账号"},
                    status_code=403,
                )
            owner = None
            department_id = ""
        elif scope == "department":
            dept, error = _validate_department(tenant, department_id)
            if error is not None:
                return error
            allowed = is_admin or can_company or (
                authz is not None
                and authz.can("channel.department.manage", dept_id=department_id)
            )
            if not allowed:
                return JSONResponse(
                    {"detail": "无权在该部门创建部门共享机器人"}, status_code=403
                )
            if mode != "bot":
                return JSONResponse(
                    {"detail": "自建应用仅支持公司级作用域"}, status_code=400
                )
            owner = None
        else:  # personal
            if mode != "bot":
                return JSONResponse(
                    {"detail": "自建应用仅支持公司级作用域"}, status_code=400
                )
            department_id = ""
            if not owner:
                owner = actor
            if not (is_admin or can_company):
                if not _same_user(tenant, owner, actor, state["db"]):
                    return JSONResponse(
                        {"detail": "普通成员只能创建归属自己的个人机器人"},
                        status_code=403,
                    )
        extra = dict(body.extra or {})
        if body.project_id.strip():
            extra["project_id"] = body.project_id.strip()
        try:
            account = state["manager"].accounts.create(
                body.channel_name, label=body.label or body.channel_name,
                employee_id=body.employee_id, owner_user_id=owner,
                enabled=body.enabled, credentials=body.credentials, extra=extra,
                mode=mode, visibility=body.visibility, scope=scope,
                department_id=department_id, unauth_reply=body.unauth_reply,
            )
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        if account["mode"] == "app":
            _invalidate_wecom_callback(tenant)
        if account["channel_name"] == "wecom" and account["mode"] == "app":
            await _sync_wecom_mcp_tools(state)
        if account["enabled"] and account["mode"] != "app":
            try:
                await state["manager"].start_account(account["id"])
            except Exception:  # noqa: BLE001 - 保存成功，连接失败由状态/日志体现
                logger.exception("新渠道账号启动失败: %s", account["id"])
        view = state["manager"].accounts.get_for_user(
            account["id"], actor, is_admin=is_admin, authz=authz,
        ) or account
        try:
            from cangqing_product.runtime.audit.admin import record_admin_action

            record_admin_action(
                state["db"], actor=actor, action="channel_account_create",
                target=account["id"], detail={
                    "channel_name": body.channel_name,
                    "employee_id": body.employee_id,
                    "mode": account["mode"],
                    "visibility": account["visibility"],
                    "scope": account.get("scope"),
                    "department_id": account.get("department_id"),
                    "owner_user_id": account.get("owner_user_id"),
                },
            )
        except Exception:  # noqa: BLE001
            logger.exception("渠道账号创建留痕失败")
        return JSONResponse({"detail": "ok", "account": view})

    @app.patch("/channel-accounts/{account_id}")
    async def update_channel_account(
        request: Request, account_id: str, body: ChannelAccountUpdateIn,
    ) -> JSONResponse:
        state, actor, role, authz, is_admin = _actor_authz(request)
        store = state["manager"].accounts
        current = store.get(account_id)
        if current is None:
            return JSONResponse({"detail": "渠道账号不存在"}, status_code=404)
        access = store.access_for(current, actor, is_admin=is_admin, authz=authz)
        if access is None:
            return JSONResponse({"detail": "渠道账号不存在"}, status_code=404)
        if str(current.get("channel_name") or "") == "weixin":
            if not _is_weixin_personal_owner(
                state["tenant_id"], current, actor, state["db"],
            ):
                return JSONResponse(
                    {"detail": "微信个人号为归属人本人专属，仅本人可管理"},
                    status_code=403,
                )
            if body.scope is not None and str(body.scope).strip().lower() != "personal":
                return JSONResponse(
                    {"detail": "微信个人号不支持改为公司级或部门级"},
                    status_code=400,
                )
            if body.mode is not None and str(body.mode).strip().lower() != "bot":
                return JSONResponse(
                    {"detail": "微信个人号仅支持机器人类型"},
                    status_code=400,
                )
            if body.owner_user_id is not None and not _same_user(
                state["tenant_id"], str(body.owner_user_id or "").strip(),
                actor, state["db"],
            ):
                return JSONResponse(
                    {"detail": "微信个人号不能转移归属"},
                    status_code=403,
                )
        perms = access["permissions"]
        if not (perms["can_manage"] or perms["can_operate"]):
            return JSONResponse({"detail": "无权修改该渠道账号"}, status_code=403)
        if not perms["can_manage"]:
            forbidden = (
                body.label, body.employee_id, body.owner_user_id,
                body.credentials, body.extra, body.mode, body.visibility,
                body.scope, body.department_id, body.unauth_reply,
                body.project_id,
            )
            if body.clear_credentials or any(value is not None for value in forbidden):
                return JSONResponse(
                    {"detail": "当前角色只能启用/停用账号"}, status_code=403
                )
        can_company = _can_company_manage(authz, is_admin)
        if not can_company and (
            body.owner_user_id is not None or body.mode is not None
        ):
            return JSONResponse(
                {"detail": "仅管理员可以转移归属或切换账号类型"}, status_code=403
            )
        from cangqing_product.runtime.channels.accounts import account_scope

        current_scope = account_scope(current)
        next_scope = (body.scope or current_scope).strip().lower()
        if next_scope != current_scope and not can_company:
            return JSONResponse(
                {"detail": "仅管理员可以切换账号作用域"}, status_code=403
            )
        if next_scope == "company" and not can_company:
            return JSONResponse(
                {"detail": "仅公司级渠道管理员可以管理公司级账号"},
                status_code=403,
            )
        tenant = state["tenant_id"]
        next_dept = (
            current.get("department_id", "")
            if body.department_id is None else body.department_id.strip()
        )
        if next_scope == "department":
            dept, error = _validate_department(tenant, next_dept)
            if error is not None:
                return error
            allowed = is_admin or can_company or (
                authz is not None
                and authz.can("channel.department.manage", dept_id=next_dept)
            )
            if not allowed:
                return JSONResponse(
                    {"detail": "无权管理目标部门的渠道账号"}, status_code=403
                )
        extra = body.extra
        if body.project_id is not None:
            merged = dict(current.get("extra") or {})
            if body.project_id.strip():
                merged["project_id"] = body.project_id.strip()
            else:
                merged.pop("project_id", None)
            extra = merged
        try:
            account = store.update(
                account_id, label=body.label, employee_id=body.employee_id,
                owner_user_id=body.owner_user_id, enabled=body.enabled,
                credentials=body.credentials,
                keep_old_credentials=not body.clear_credentials, extra=extra,
                mode=body.mode, visibility=body.visibility,
                scope=body.scope,
                department_id=(
                    body.department_id if body.department_id is not None else None
                ),
                unauth_reply=body.unauth_reply,
            )
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        if current.get("mode") == "app" or (account or {}).get("mode") == "app":
            _invalidate_wecom_callback(tenant)
        try:
            await state["manager"].reload_account(account_id)
        except Exception:  # noqa: BLE001
            logger.exception("渠道账号重载失败: %s", account_id)
        if (
            current.get("channel_name") == "wecom"
            or (account or {}).get("channel_name") == "wecom"
        ) and (
            current.get("mode") == "app" or (account or {}).get("mode") == "app"
        ):
            await _sync_wecom_mcp_tools(state)
        try:
            from cangqing_product.runtime.audit.admin import record_admin_action

            record_admin_action(
                state["db"], actor=actor, action="channel_account_update",
                target=account_id,
                detail={"enabled": account["enabled"] if account else None,
                        "employee_id": account["employee_id"] if account else None,
                        "mode": account["mode"] if account else None,
                        "visibility": account["visibility"] if account else None,
                        "scope": account["scope"] if account else None,
                        "department_id": account["department_id"] if account else None},
            )
        except Exception:  # noqa: BLE001
            logger.exception("渠道账号更新留痕失败")
        view = state["manager"].accounts.get_for_user(
            account_id, actor, is_admin=is_admin, authz=authz,
        ) or account
        return JSONResponse({"detail": "ok", "account": view})

    @app.delete("/channel-accounts/{account_id}")
    async def delete_channel_account(request: Request, account_id: str) -> JSONResponse:
        state, actor, role, authz, is_admin = _actor_authz(request)
        store = state["manager"].accounts
        current = store.get(account_id)
        if current is None:
            return JSONResponse({"detail": "渠道账号不存在"}, status_code=404)
        access = store.access_for(current, actor, is_admin=is_admin, authz=authz)
        if access is None:
            return JSONResponse({"detail": "渠道账号不存在"}, status_code=404)
        if not access["permissions"]["can_manage"]:
            return JSONResponse({"detail": "无权删除该渠道账号"}, status_code=403)
        if str(current.get("channel_name") or "") == "weixin" and not _is_weixin_personal_owner(
            state["tenant_id"], current, actor, state["db"],
        ):
            return JSONResponse(
                {"detail": "微信个人号为归属人本人专属，仅本人可删除"},
                status_code=403,
            )
        await state["manager"].stop_account(account_id)
        store.delete(account_id)
        if current.get("mode") == "app":
            _invalidate_wecom_callback(state["tenant_id"])
        if current.get("channel_name") == "wecom" and current.get("mode") == "app":
            await _sync_wecom_mcp_tools(state)
        try:
            from cangqing_product.runtime.audit.admin import record_admin_action

            record_admin_action(
                state["db"], actor=actor, action="channel_account_delete",
                target=account_id, detail={
                    "mode": current.get("mode"),
                    "scope": current.get("scope"),
                },
            )
        except Exception:  # noqa: BLE001
            logger.exception("渠道账号删除留痕失败")
        return JSONResponse({"detail": "ok"})

    # ------------------------------------------------ 渠道账号成员授权（P2）
    def _member_account(
        request: Request, account_id: str,
    ) -> tuple[dict[str, Any], str, dict[str, Any] | None, bool, Any]:
        state, actor, role, authz, is_admin = _actor_authz(request)
        account = state["manager"].accounts.get_for_user(
            account_id, actor, is_admin=is_admin, authz=authz,
        )
        if account is not None and str(account.get("channel_name") or "") == "weixin":
            raw = state["manager"].accounts.get(account_id) or account
            if not _is_weixin_personal_owner(
                state["tenant_id"], raw, actor, state["db"],
            ):
                account = None
        return state, actor, account, is_admin, authz

    @app.get("/channel-accounts/{account_id}/members")
    async def list_account_members(request: Request, account_id: str) -> JSONResponse:
        state, _actor, account, _is_admin, _authz = _member_account(request, account_id)
        if account is None:
            return JSONResponse({"detail": "渠道账号不存在"}, status_code=404)
        if not account["permissions"]["can_manage_members"] and account["my_role"] != "admin":
            return JSONResponse({"detail": "无权查看成员"}, status_code=403)
        return JSONResponse({
            "account": account,
            "items": state["manager"].accounts.list_members(account_id),
        })

    @app.post("/channel-accounts/{account_id}/members")
    async def add_account_member(
        request: Request, account_id: str, body: ChannelAccountMemberIn,
    ) -> JSONResponse:
        state, actor, account, _is_admin, _authz = _member_account(request, account_id)
        if account is None:
            return JSONResponse({"detail": "渠道账号不存在"}, status_code=404)
        if not account["permissions"]["can_manage_members"] and account["my_role"] != "admin":
            return JSONResponse({"detail": "无权管理成员"}, status_code=403)
        try:
            member = state["manager"].accounts.add_member(
                account_id, body.user_id, role=body.role, granted_by=actor
            )
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        try:
            from cangqing_product.runtime.audit.admin import record_admin_action

            record_admin_action(
                state["db"], actor=actor, action="channel_account_member_add",
                target=f"{account_id}:{body.user_id}",
                detail={"role": body.role},
            )
        except Exception:  # noqa: BLE001
            logger.exception("渠道账号成员新增留痕失败")
        return JSONResponse({"detail": "ok", "member": member})

    @app.delete("/channel-accounts/{account_id}/members/{user_id}")
    async def remove_account_member(
        request: Request, account_id: str, user_id: str,
    ) -> JSONResponse:
        state, actor, account, _is_admin, _authz = _member_account(request, account_id)
        if account is None:
            return JSONResponse({"detail": "渠道账号不存在"}, status_code=404)
        if not account["permissions"]["can_manage_members"] and account["my_role"] != "admin":
            return JSONResponse({"detail": "无权管理成员"}, status_code=403)
        if not state["manager"].accounts.remove_member(account_id, user_id):
            return JSONResponse(
                {"detail": "成员不存在，或不能移除 owner"}, status_code=400
            )
        try:
            from cangqing_product.runtime.audit.admin import record_admin_action

            record_admin_action(
                state["db"], actor=actor, action="channel_account_member_remove",
                target=f"{account_id}:{user_id}", detail={},
            )
        except Exception:  # noqa: BLE001
            logger.exception("渠道账号成员移除留痕失败")
        return JSONResponse({"detail": "ok"})

    # ------------------------------------------------ 统一授权主体（user/department）
    def _grants_account(
        request: Request, account_id: str,
    ) -> tuple[dict[str, Any], str, dict[str, Any] | None, Any, bool]:
        state, actor, _role, authz, is_admin = _actor_authz(request)
        view = state["manager"].accounts.get_for_user(
            account_id, actor, is_admin=is_admin, authz=authz,
        )
        if view is not None and str(view.get("channel_name") or "") == "weixin":
            raw = state["manager"].accounts.get(account_id) or view
            if not _is_weixin_personal_owner(
                state["tenant_id"], raw, actor, state["db"],
            ):
                view = None
        return state, actor, view, authz, is_admin

    @app.get("/channel-accounts/{account_id}/grants")
    async def list_account_grants(request: Request, account_id: str) -> JSONResponse:
        state, _actor, account, _authz, _is_admin = _grants_account(
            request, account_id
        )
        if account is None:
            return JSONResponse({"detail": "渠道账号不存在"}, status_code=404)
        if not account["permissions"]["can_manage_members"] and account["my_role"] != "admin":
            return JSONResponse({"detail": "无权查看授权"}, status_code=403)
        return JSONResponse({
            "account": account,
            "items": state["manager"].accounts.list_grants(account_id),
        })

    @app.put("/channel-accounts/{account_id}/grants")
    async def update_account_grants(
        request: Request, account_id: str, body: ChannelAccountGrantsIn,
    ) -> JSONResponse:
        from cangqing_product.runtime.storage import org

        state, actor, account, _authz, _is_admin = _grants_account(
            request, account_id
        )
        if account is None:
            return JSONResponse({"detail": "渠道账号不存在"}, status_code=404)
        if not account["permissions"]["can_manage_members"] and account["my_role"] != "admin":
            return JSONResponse({"detail": "无权管理授权"}, status_code=403)
        store = state["manager"].accounts

        def _validate_departments(items: list[dict[str, Any]]) -> JSONResponse | None:
            for item in items:
                if str(item.get("principal_type") or "user") != "department":
                    continue
                dept_id = str(item.get("principal_id") or "").strip()
                dept = org.get_department(state["tenant_id"], dept_id)
                if dept is None:
                    return JSONResponse(
                        {"detail": f"授权部门不存在: {dept_id}"}, status_code=404
                    )
                if dept.get("status") != "active":
                    return JSONResponse(
                        {"detail": f"授权部门已停用: {dept_id}"}, status_code=409
                    )
            return None

        try:
            if body.items is not None:
                items = [item.model_dump() for item in body.items]
                error = _validate_departments(items)
                if error is not None:
                    return error
                result = store.set_grants(account_id, items, granted_by=actor)
            elif body.principal_id:
                if (body.principal_type or "user") == "department":
                    error = _validate_departments([{
                        "principal_type": "department",
                        "principal_id": body.principal_id,
                    }])
                    if error is not None:
                        return error
                result = store.upsert_grant(
                    account_id, body.principal_type or "user",
                    body.principal_id, body.role or "use", granted_by=actor,
                )
                result = store.list_grants(account_id)
            else:
                return JSONResponse(
                    {"detail": "请提供 items 或单个授权主体"}, status_code=400
                )
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        try:
            from cangqing_product.runtime.audit.admin import record_admin_action

            record_admin_action(
                state["db"], actor=actor, action="channel_account_grants_update",
                target=account_id,
                detail={"count": len(result or [])},
            )
        except Exception:  # noqa: BLE001
            logger.exception("渠道账号授权更新留痕失败")
        return JSONResponse({"detail": "ok", "items": result or []})

    @app.delete("/channel-accounts/{account_id}/grants")
    async def delete_account_grant(
        request: Request, account_id: str,
        principal_type: str = "user",
        principal_id: str = "",
        role: str | None = None,
    ) -> JSONResponse:
        state, actor, account, _authz, _is_admin = _grants_account(
            request, account_id
        )
        if account is None:
            return JSONResponse({"detail": "渠道账号不存在"}, status_code=404)
        if not account["permissions"]["can_manage_members"] and account["my_role"] != "admin":
            return JSONResponse({"detail": "无权管理授权"}, status_code=403)
        try:
            content_type = str(request.headers.get("content-type") or "")
            if "application/json" in content_type.lower():
                raw = await request.json()
                if isinstance(raw, dict):
                    principal_type = str(raw.get("principal_type") or principal_type)
                    principal_id = str(raw.get("principal_id") or principal_id)
                    role = raw.get("role") or role
        except Exception:  # noqa: BLE001
            pass
        store = state["manager"].accounts
        store.remove_grant(
            account_id, principal_type or "user", principal_id or "",
            role=role or None,
        )
        try:
            from cangqing_product.runtime.audit.admin import record_admin_action

            record_admin_action(
                state["db"], actor=actor, action="channel_account_grant_remove",
                target=account_id,
                detail={
                    "principal_type": principal_type,
                    "principal_id": principal_id,
                    "role": role,
                },
            )
        except Exception:  # noqa: BLE001
            logger.exception("渠道账号授权移除留痕失败")
        return JSONResponse({"detail": "ok", "items": store.list_grants(account_id)})

    @app.delete("/channel-accounts/{account_id}/grants/{principal_type}/{principal_id}")
    async def delete_account_grant_path(
        request: Request, account_id: str, principal_type: str, principal_id: str,
    ) -> JSONResponse:
        return await delete_account_grant(
            request, account_id,
            principal_type=principal_type, principal_id=principal_id,
        )

    # ------------------------------------------------ 账号级扫码/授权连接
    @app.post("/channel-accounts/{account_id}/connect/start")
    async def account_connect_start(
        request: Request, account_id: str, body: ChannelConnectStartIn,
    ) -> JSONResponse:
        state, actor, role, authz, is_admin = _actor_authz(request)
        store = state["manager"].accounts
        account = store.get(account_id)
        if account is None:
            return JSONResponse({"detail": "渠道账号不存在"}, status_code=404)
        access = store.access_for(account, actor, is_admin=is_admin, authz=authz)
        if access is None:
            return JSONResponse({"detail": "渠道账号不存在"}, status_code=404)
        if str(account.get("channel_name") or "") == "weixin" and not _is_weixin_personal_owner(
            state["tenant_id"], account, actor, state["db"],
        ):
            return JSONResponse(
                {"detail": "微信个人号只能由归属人本人扫码绑定"},
                status_code=403,
            )
        perms = access["permissions"]
        if not (perms.get("can_connect") or perms.get("can_manage")):
            return JSONResponse(
                {"detail": "只能操作自己的个人机器人扫码连接"}, status_code=403
            )
        plugin = state["plugins"].get(account["channel_name"])
        if plugin is None or not plugin.connect:
            return JSONResponse(
                {
                    "detail": "该渠道使用凭据连接，请在「配置」中填写凭据",
                    "connect_kind": getattr(plugin, "connect_kind", "credentials"),
                },
                status_code=400,
            )
        connect_store = _account_connect_store(state, account)
        try:
            payload = await connect_store.start(
                force=body.force, domain=body.domain,
            )
        except Exception as e:  # noqa: BLE001 - 平台接口错误转 400
            return JSONResponse({"detail": f"连接启动失败: {e}"}, status_code=400)
        try:
            from cangqing_product.runtime.audit.admin import record_admin_action

            record_admin_action(
                state["db"], actor=actor,
                action="channel_account_connect_start",
                target=account_id,
                detail={
                    "channel": account["channel_name"],
                    "status": payload.get("status"),
                    "force": body.force,
                },
            )
        except Exception:  # noqa: BLE001
            logger.exception("渠道账号连接启动留痕失败: %s", account_id)
        return JSONResponse(payload)

    @app.post("/channel-accounts/{account_id}/connect/poll")
    async def account_connect_poll(
        request: Request, account_id: str, body: ChannelConnectPollIn,
    ) -> JSONResponse:
        state, actor, role, authz, is_admin = _actor_authz(request)
        store = state["manager"].accounts
        account = store.get(account_id)
        if account is None:
            return JSONResponse({"detail": "渠道账号不存在"}, status_code=404)
        access = store.access_for(account, actor, is_admin=is_admin, authz=authz)
        if access is None:
            return JSONResponse({"detail": "渠道账号不存在"}, status_code=404)
        if str(account.get("channel_name") or "") == "weixin" and not _is_weixin_personal_owner(
            state["tenant_id"], account, actor, state["db"],
        ):
            return JSONResponse(
                {"detail": "微信个人号只能由归属人本人扫码绑定"},
                status_code=403,
            )
        perms = access["permissions"]
        if not (perms.get("can_connect") or perms.get("can_manage")):
            return JSONResponse(
                {"detail": "只能操作自己的个人机器人扫码连接"}, status_code=403
            )
        plugin = state["plugins"].get(account["channel_name"])
        connect_store = _account_connect_store(state, account)
        if plugin is None or not plugin.connect or connect_store is None:
            return JSONResponse({"detail": "该渠道不支持扫码连接"}, status_code=400)
        try:
            payload = await connect_store.poll(
                body.session_id, verify_code=(body.verify_code or "").strip(),
            )
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"detail": f"连接轮询失败: {e}"}, status_code=400)
        if payload.get("status") == "succeeded":
            try:
                from cangqing_product.runtime.audit.admin import record_admin_action

                record_admin_action(
                    state["db"], actor=actor, action="channel_account_connect",
                    target=account_id,
                    detail={
                        "channel": account["channel_name"],
                        "domain": payload.get("domain"),
                        "account": payload.get("account"),
                    },
                )
            except Exception:  # noqa: BLE001
                logger.exception("渠道账号连接成功留痕失败: %s", account_id)
            try:
                await state["manager"].reload_account(account_id)
            except Exception:  # noqa: BLE001
                logger.exception("渠道账号连接后重载失败: %s", account_id)
        return JSONResponse(payload)

    @app.post("/channel-accounts/{account_id}/connect/cancel")
    async def account_connect_cancel(
        request: Request, account_id: str, body: ChannelConnectCancelIn,
    ) -> JSONResponse:
        state, actor, role, authz, is_admin = _actor_authz(request)
        store = state["manager"].accounts
        account = store.get(account_id)
        if account is None:
            return JSONResponse({"detail": "渠道账号不存在"}, status_code=404)
        access = store.access_for(account, actor, is_admin=is_admin, authz=authz)
        if access is None:
            return JSONResponse({"detail": "渠道账号不存在"}, status_code=404)
        if str(account.get("channel_name") or "") == "weixin" and not _is_weixin_personal_owner(
            state["tenant_id"], account, actor, state["db"],
        ):
            return JSONResponse(
                {"detail": "微信个人号只能由归属人本人扫码绑定"},
                status_code=403,
            )
        perms = access["permissions"]
        if not (perms.get("can_connect") or perms.get("can_manage")):
            return JSONResponse(
                {"detail": "只能操作自己的个人机器人扫码连接"}, status_code=403
            )
        connect_store = _account_connect_store(state, account)
        if connect_store is None:
            return JSONResponse({"detail": "该渠道不支持扫码连接"}, status_code=400)
        return JSONResponse(await connect_store.cancel(body.session_id))

    @app.put("/channels/{name}/config")
    async def upsert_channel_config(
        request: Request, name: str, body: ChannelConfigIn
    ) -> JSONResponse:
        """启用开关 + 凭据 upsert（凭据 AES-GCM 加密落库，不落平文件）。"""
        state = _channel_runtime(getattr(request.state, "tenant_id", None))
        if name not in state["plugins"]:
            return JSONResponse({"detail": f"未注册的渠道: {name!r}"}, status_code=404)
        # 后端防御：生产开启代理鉴权时，只有 admin 能改渠道配置（先校验再落库）
        from cangqing_product.runtime.services.auth import require_proxy_admin

        actor, _role = require_proxy_admin(request)
        if name == "weixin" and body.credentials:
            return JSONResponse(
                {"detail": "微信个人号凭据仅支持用户在「我的机器人」扫码绑定，管理员后台不配置"},
                status_code=400,
            )
        state["config"].upsert(
            name, enabled=body.enabled, credentials=body.credentials
        )
        # web 渠道凭据含 allow_from → 热更新策略（None=不动旧凭据；{}=清除）
        if name == "web" and body.credentials is not None:
            state["web"].policy.allow_from = _parse_allow_from(body.credentials)
        # 非 Web 渠道：配置保存后热重载运行时（禁用则停止，启用则连接）
        if name != "web":
            try:
                await state["manager"].reload(name)
            except Exception:  # noqa: BLE001 - 配置已落库，运行态失败只告警
                logger.exception("渠道配置后重载失败: channel=%s", name)
        got = state["config"].get(name)
        try:
            from cangqing_product.runtime.audit.admin import record_admin_action

            record_admin_action(
                state["db"],
                actor=actor,
                action="channel_config",
                target=name,
                detail={
                    "enabled": body.enabled,
                    "credential_keys": sorted(got.credentials.keys()) if got else [],
                },
            )
        except Exception:  # noqa: BLE001 - 留痕失败告警，不影响已保存的配置
            logger.exception("渠道配置留痕失败: channel=%s actor=%s", name, actor)
        return JSONResponse({"detail": "ok", "config": got.to_public_dict() if got else None})

    # ------------------------------------------- 渠道回调（通用接入规范，docs/85 §17）
    def _callback_tenant(request: Request) -> str:
        from cangqing_product.runtime.wecom.settings import WecomAppSettings

        settings = WecomAppSettings.from_env()
        return (
            (settings.tenant_id if settings is not None else "")
            or str(getattr(request.state, "tenant_id", "") or "default")
        )

    def _wecom_callback_handler(tenant: str) -> Any:
        service, _settings = _wecom_callback_service(tenant)
        return service

    from cangqing_product.runtime.channels.callback import (
        register_callback_factory,
        register_callback_routes,
    )

    register_callback_factory("wecom", _wecom_callback_handler)
    register_callback_routes(app, tenant_resolver=_callback_tenant)


    # ------------------------------------------------------------ 主动出站
    @app.post("/channels/{name}/messages")
    async def channel_send_message(
        request: Request, name: str, body: ChannelMessageIn
    ) -> JSONResponse:
        """主动发一条消息：先落 ``channel_outbox`` 再投递。

        渠道在当前进程有运行实例时立即发送（成功后 ``sent``）；没有实例时
        保留 ``pending`` 由出站后台循环重试（多进程部署时由渠道宿主进程投递）。
        """
        state, actor, _role, authz, is_admin = _actor_authz(request)
        if name not in state["plugins"]:
            return JSONResponse({"detail": f"未注册的渠道: {name!r}"}, status_code=404)
        if name == "web":
            return JSONResponse(
                {"detail": "Web 渠道暂不支持主动推送（控制台对话为请求-响应模式）"},
                status_code=400,
            )
        content = (body.content or "").strip()
        if not content:
            return JSONResponse({"detail": "消息内容不能为空"}, status_code=400)
        if body.attachments and name != "wecom":
            return JSONResponse(
                {"detail": "当前仅企微支持附件主动发送（飞书/钉钉/微信附件未接）"},
                status_code=400,
            )
        account_store = state["manager"].accounts
        account_id = (body.account_id or "").strip() or None
        if account_id:
            account = account_store.get(account_id)
            if account is None or account.get("channel_name") != name:
                return JSONResponse({"detail": "渠道账号不存在"}, status_code=404)
            access = account_store.access_for(
                account, actor, is_admin=is_admin, authz=authz,
            )
            if access is None or not access["permissions"].get("can_use"):
                return JSONResponse(
                    {"detail": "无权使用该渠道账号"}, status_code=403
                )
        elif not is_admin:
            visible = account_store.list_visible(
                actor, is_admin=False, channel_name=name, authz=authz,
            )
            usable = [
                item for item in visible
                if item.get("permissions", {}).get("can_use")
            ]
            if not usable:
                return JSONResponse(
                    {"detail": "无权使用该渠道账号（请指定可用账号或联系管理员）"},
                    status_code=403,
                )
            account_id = str(usable[0]["id"])
        from cangqing_product.runtime.channels.outbox import (
            ChannelOutboxStore,
            dispatch_outbox_row,
        )

        store = ChannelOutboxStore(state["db"])
        item = store.enqueue(
            channel_name=name,
            chat_id=body.chat_id.strip(),
            content=content,
            account_id=account_id,
            reply_to=body.reply_to,
            attachments=[each.model_dump() for each in body.attachments],
            idempotency_key=body.idempotency_key,
            source="api",
            created_by=actor,
        )
        if state["manager"].running_instance(name, account_id) is not None:
            item = await dispatch_outbox_row(store, state["manager"], item)
        try:
            from cangqing_product.runtime.audit.admin import record_admin_action

            record_admin_action(
                state["db"], actor=actor, action="channel_message_send",
                target=item.get("id", ""),
                detail={
                    "channel": name, "account_id": account_id,
                    "chat_id": body.chat_id, "status": item.get("status"),
                },
            )
        except Exception:  # noqa: BLE001 - 留痕失败不影响已入队的消息
            logger.exception("渠道主动出站留痕失败: channel=%s", name)
        return JSONResponse({"detail": "ok", "message": item})

    @app.get("/channel-messages")
    async def list_channel_messages(
        request: Request,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> JSONResponse:
        """出站记录（控制台排查发送失败/重试用）。"""
        state = _channel_runtime(getattr(request.state, "tenant_id", None))
        from cangqing_product.runtime.services.auth import require_proxy_admin

        require_proxy_admin(request)
        from cangqing_product.runtime.channels.outbox import (
            STATUSES,
            ChannelOutboxStore,
        )

        if status and status not in STATUSES:
            return JSONResponse(
                {"detail": f"未知状态: {status!r}（可选 {list(STATUSES)}）"},
                status_code=400,
            )
        store = ChannelOutboxStore(state["db"])
        items = store.list(status=status, limit=limit, offset=offset)
        return JSONResponse({"items": items, "limit": limit, "offset": offset})

    @app.post("/channel-messages/{message_id}/retry")
    async def retry_channel_message(request: Request, message_id: str) -> JSONResponse:
        """人工重试失败/待发记录；有运行实例时立即重投。"""
        state = _channel_runtime(getattr(request.state, "tenant_id", None))
        from cangqing_product.runtime.services.auth import require_proxy_admin

        actor, _role = require_proxy_admin(request)
        from cangqing_product.runtime.channels.outbox import (
            ChannelOutboxStore,
            dispatch_outbox_row,
        )

        store = ChannelOutboxStore(state["db"])
        current = store.get(message_id)
        if current is None:
            return JSONResponse({"detail": "出站记录不存在"}, status_code=404)
        if current["status"] == "sending":
            return JSONResponse({"detail": "该消息正在发送，请稍后刷新"}, status_code=409)
        item = store.reset_for_retry(message_id)
        if item and state["manager"].running_instance(
            item["channel_name"], item.get("account_id") or None
        ) is not None:
            item = await dispatch_outbox_row(store, state["manager"], item)
        try:
            from cangqing_product.runtime.audit.admin import record_admin_action

            record_admin_action(
                state["db"], actor=actor, action="channel_message_retry",
                target=message_id, detail={"status": (item or {}).get("status")},
            )
        except Exception:  # noqa: BLE001
            logger.exception("渠道出站重试留痕失败: %s", message_id)
        return JSONResponse({"detail": "ok", "message": item})

    @app.post("/channels/{name}/connect/start")
    async def channel_connect_start(
        request: Request, name: str, body: ChannelConnectStartIn
    ) -> JSONResponse:
        """扫码/设备码连接：start → 返回 qr_url，前端轮询 poll。"""
        state = _channel_runtime(getattr(request.state, "tenant_id", None))
        plugin = state["plugins"].get(name)
        if plugin is None:
            return JSONResponse({"detail": f"未注册的渠道: {name!r}"}, status_code=404)
        if not plugin.connect:
            return JSONResponse(
                {"detail": "该渠道使用凭据连接，请在「配置」中填写凭据", "connect_kind": plugin.connect_kind},
                status_code=400,
            )
        from cangqing_product.runtime.services.auth import require_proxy_admin

        actor, _role = require_proxy_admin(request)
        if name == "weixin":
            return JSONResponse(
                {"detail": "微信个人号请在用户端「我的机器人」中绑定个人机器人，管理员后台不连接"},
                status_code=400,
            )
        store = _connect_store(name, getattr(request.state, "tenant_id", None))
        try:
            payload = await store.start(force=body.force, domain=body.domain)
        except Exception as e:  # noqa: BLE001 - 平台接口错误转 400
            return JSONResponse({"detail": f"连接启动失败: {e}"}, status_code=400)
        try:
            from cangqing_product.runtime.audit.admin import record_admin_action

            record_admin_action(
                state["db"],
                actor=actor,
                action="channel_connect_start",
                target=name,
                detail={"status": payload.get("status"), "force": body.force},
            )
        except Exception:
            logger.exception("渠道连接启动留痕失败: channel=%s", name)
        return JSONResponse(payload)

    @app.post("/channels/{name}/connect/poll")
    async def channel_connect_poll(
        request: Request, name: str, body: ChannelConnectPollIn
    ) -> JSONResponse:
        state = _channel_runtime(getattr(request.state, "tenant_id", None))
        plugin = state["plugins"].get(name)
        if plugin is None or not plugin.connect:
            return JSONResponse({"detail": f"渠道不支持扫码连接: {name!r}"}, status_code=400)
        from cangqing_product.runtime.services.auth import require_proxy_admin

        actor, _role = require_proxy_admin(request)
        if name == "weixin":
            return JSONResponse(
                {"detail": "微信个人号请在用户端「我的机器人」中绑定个人机器人，管理员后台不连接"},
                status_code=400,
            )
        store = _connect_store(name, getattr(request.state, "tenant_id", None))
        try:
            payload = await store.poll(body.session_id, verify_code=(body.verify_code or "").strip())
        except Exception as e:  # noqa: BLE001 - 平台接口错误转 400
            return JSONResponse({"detail": f"连接轮询失败: {e}"}, status_code=400)
        if payload.get("status") == "succeeded":
            try:
                from cangqing_product.runtime.audit.admin import record_admin_action

                record_admin_action(
                    state["db"],
                    actor=actor,
                    action="channel_connect",
                    target=name,
                    detail={"domain": payload.get("domain"), "account": payload.get("account")},
                )
            except Exception:
                logger.exception("渠道连接成功留痕失败: channel=%s", name)
            await state["manager"].reload(name)
        return JSONResponse(payload)

    @app.post("/channels/{name}/connect/cancel")
    async def channel_connect_cancel(
        request: Request, name: str, body: ChannelConnectCancelIn
    ) -> JSONResponse:
        state = _channel_runtime(getattr(request.state, "tenant_id", None))
        if name not in state["plugins"]:
            return JSONResponse({"detail": f"未注册的渠道: {name!r}"}, status_code=404)
        from cangqing_product.runtime.services.auth import require_proxy_admin

        require_proxy_admin(request)
        if name == "weixin":
            return JSONResponse(
                {"detail": "微信个人号请在用户端「我的机器人」中绑定个人机器人，管理员后台不连接"},
                status_code=400,
            )
        store = _connect_store(name, getattr(request.state, "tenant_id", None))
        if store is None:
            return JSONResponse({"detail": "该渠道不支持扫码连接"}, status_code=400)
        return JSONResponse(await store.cancel(body.session_id))

    @app.post("/channels/web/resume")
    async def web_resume(request: Request, body: WebResumeIn) -> JSONResponse:
        """人工确认类工具的中断恢复（控制台确认弹窗 → 续跑同一会话）。"""
        state = _channel_runtime(getattr(request.state, "tenant_id", None))
        if not state["config"].is_enabled("web"):
            return JSONResponse({"detail": "web 渠道已停用（控制台渠道管理）"}, status_code=403)
        actor, _role, _project_id = _authorize_web_session(
            state, request, body.session_id, write=True,
        )
        from cangqing_product.runtime.services.auth import require_proxy_auth

        resume_user = actor if require_proxy_auth() else None
        rows = state["db"].query(
            "SELECT COALESCE(project_id, ''), COALESCE(channel, '') FROM session "
            "WHERE id = ? AND tenant_id = ?",
            (body.session_id, state["tenant_id"]),
        )
        if not rows:
            return JSONResponse({"detail": "会话不存在"}, status_code=404)
        resume_channel = str(rows[0][1] or "")
        try:
            result = await state["runner"].resume(
                body.session_id, body.resume_value,
                # 外部会话在工作区确认续跑时，仍按工作区入口（web）执行工具确认。
                channel="web" if resume_channel not in ("", "web") else None,
                user_id=resume_user,
            )
        except Exception as e:  # noqa: BLE001 - 会话不存在/员工下岗等业务错误
            return JSONResponse({"detail": str(e)}, status_code=400)
        if (
            resume_channel not in ("", "web")
            and getattr(result, "final_text", None)
            and getattr(result, "status", "completed") != "interrupted"
        ):
            try:
                from cangqing_product.runtime.kernel.projects import ProjectStore

                ProjectStore(state["db"]).append_message(
                    body.session_id, "assistant", result.final_text,
                    meta={"entry": "workspace"},
                )
            except Exception:  # noqa: BLE001 - 消息持久化失败不改变恢复结果
                logger.exception("续跑消息保存失败: session=%s", body.session_id)
        return JSONResponse(_runresult_to_dict(result))

    @app.post("/channels/web/branch")
    async def web_branch(request: Request, body: WebBranchIn) -> JSONResponse:
        """基于当前会话上下文创建分支会话（docs/41）。

        消息表由 ``ProjectStore.branch_session`` 复制；模型上下文由
        ``KernelRunner.clone_thread`` 复制 checkpointer 的 messages。
        """
        state = _channel_runtime(getattr(request.state, "tenant_id", None))
        if not state["config"].is_enabled("web"):
            return JSONResponse({"detail": "web 渠道已停用（控制台渠道管理）"}, status_code=403)
        from cangqing_product.runtime.kernel.projects import ProjectError, ProjectStore

        actor, _role, _project_id = _authorize_web_session(
            state, request, body.session_id, write=True,
        )
        from cangqing_product.runtime.services.auth import require_proxy_auth

        user_id = actor if require_proxy_auth() else body.user_id
        store = ProjectStore(state["db"])
        try:
            session = store.branch_session(
                body.session_id, user_id, up_to_index=body.up_to_index,
            )
        except ProjectError as e:
            detail = str(e)
            code = 404 if "不存在" in detail else 400
            return JSONResponse({"detail": detail}, status_code=code)
        try:
            cloned = await state["runner"].clone_thread(
                body.session_id, session["session_id"], session["employee_id"],
                up_to_message_count=session.get("message_count"),
            )
        except Exception as e:  # noqa: BLE001 - 克隆失败回滚会话，避免留下空分支
            store.delete_session(session["session_id"])
            logger.exception("会话分支上下文复制失败: session=%s", body.session_id)
            return JSONResponse({"detail": f"分支上下文复制失败: {e}"}, status_code=400)
        return JSONResponse({
            "detail": "ok",
            "session": session,
            "context_cloned": cloned,
        })

    @app.post("/channels/web/message")
    async def web_message(request: Request, body: WebMessageIn) -> JSONResponse:
        """Web 渠道一轮对话（基类收口：信封 → kernel inbox → 留痕 → 出站）。"""
        state = _channel_runtime(getattr(request.state, "tenant_id", None))
        if not state["config"].is_enabled("web"):
            return JSONResponse({"detail": "web 渠道已停用（控制台渠道管理）"}, status_code=403)
        from cangqing_product.runtime.channels.base import ChannelRejected
        from cangqing_product.runtime.services.auth import require_proxy_auth

        actor, _role, _project_id = _authorize_web_session(
            state, request, body.session_id or "", write=True,
        )
        if require_proxy_auth():
            # 不相信请求体中的 user_id：审计、用户记忆和技能覆盖必须使用登录身份。
            body = body.model_copy(update={"user_id": actor})
        workspace_meta = {
            "entry": "workspace",
            "sender_id": str(actor or body.user_id or ""),
            "sender_name": str(actor or body.user_id or ""),
        }

        # 会话（项目会话 / P3a 外部渠道会话续聊）：用户消息先落库。这样模型超时/
        # 取消时，切回会话仍能看到用户发过什么，不会出现「整轮失败 → 历史为空」。
        store = None
        project_session = False
        external_session = False
        session_project_id = ""
        employee_id = body.employee_id
        runner_text = body.text
        knowledge_ingested: list[dict[str, Any]] = []
        if body.session_id:
            try:
                from cangqing_product.runtime.kernel.projects import ProjectStore

                store = ProjectStore(state["db"])
                rows = state["db"].query(
                    "SELECT project_id, employee_id, channel FROM session "
                    "WHERE id = ? AND tenant_id = ?",
                    (body.session_id, state["tenant_id"]),
                )
                if body.session_id and not rows:
                    return JSONResponse({"detail": "会话不存在"}, status_code=404)
                session_project_id = str(rows[0][0] or "")
                project_session = bool(session_project_id)
                external_session = str(rows[0][2] or "") not in ("", "web")
            except Exception:  # noqa: BLE001 - 落库失败不阻断本轮对话
                logger.exception("会话读取失败: session=%s", body.session_id)
                store = None
                project_session = False
                external_session = False

        if (project_session or external_session) and store is not None:
            project_id = session_project_id
            session_employee = str(rows[0][1])
            if external_session:
                # 外部会话由绑定机器人/员工处理，沿用会话执行者，不做项目首轮调度。
                employee_id = session_employee
            else:
                # 首条消息决定这个会话由谁接待：@ 指定 > 规则匹配 > 模型调度 > 默认智能体。
                # 后续轮次默认沿用会话执行者；显式 @ 只覆盖本轮，不改变会话绑定。
                try:
                    count_rows = state["db"].query(
                        "SELECT COUNT(*) FROM session_message WHERE session_id = ? AND tenant_id = ?",
                        (body.session_id, state["tenant_id"]),
                    )
                    first_turn = bool(count_rows and int(count_rows[0][0]) == 0)
                except Exception:  # noqa: BLE001 - 计数失败按续聊处理
                    first_turn = False
                if first_turn or body.mentions:
                    try:
                        from cangqing_product.runtime.kernel.team.router import TeamRouter

                        routed = await TeamRouter(state["db"]).dispatch(
                            project_id, body.text, body.mentions
                        )
                        employee_id = str(routed["employee_id"])
                        if first_turn and not body.mentions and employee_id != session_employee:
                            state["db"].execute(
                                "UPDATE session SET employee_id = ? WHERE id = ? AND tenant_id = ?",
                                (employee_id, body.session_id, state["tenant_id"]),
                            )
                        logger.info(
                            "会话调度: session=%s -> %s (%s)",
                            body.session_id, employee_id, routed.get("reason"),
                        )
                    except Exception:  # noqa: BLE001 - 调度失败沿用项目默认智能体
                        logger.exception("会话调度失败: session=%s", body.session_id)
                        employee_id = session_employee
                else:
                    employee_id = session_employee
            # 大附件自动入库（放到线程里，避免解析/切片阻塞事件循环）。
            try:
                from cangqing_product.runtime.kernel.knowledge.ingest import prepare_message

                runner_text, knowledge_ingested = await asyncio.to_thread(
                    prepare_message,
                    state["db"],
                    tenant_id=state["tenant_id"],
                    employee_id=employee_id,
                    project_id=project_id,
                    message=body.text,
                    attachments=body.attachments,
                )
            except Exception:  # noqa: BLE001 - 入库失败不阻断本轮对话
                logger.exception("附件自动入库异常: session=%s", body.session_id)
            try:
                store.append_message(
                    body.session_id, "user", body.text, meta=workspace_meta,
                )
            except Exception:  # noqa: BLE001 - 落库失败不阻断本轮对话
                logger.exception("会话用户消息保存失败: session=%s", body.session_id)

        try:
            # docs/38 阶段 C：回合放进独立 Task 并登记到 SteerHub，
            # /stop 取消的是内层 Task；shield 保证 handler 能正常回包。
            chat_task = asyncio.create_task(state["web"].console_chat(
                employee_id, body.chat_id, body.user_id, runner_text,
                session_id=body.session_id,
                reasoning_effort=body.reasoning_effort,
            ))
            hub = state["runner"].steer_hub
            if body.session_id:
                hub.register(body.session_id, chat_task)
            try:
                result = await asyncio.shield(chat_task)
            except asyncio.CancelledError:
                if chat_task.cancelled():
                    # /stop 取消：已完成步骤与审计保留（checkpoint 停在整步边界）
                    if (project_session or external_session) and store is not None:
                        try:
                            store.append_message(
                                body.session_id, "assistant", "（本轮已停止）",
                                meta=workspace_meta,
                            )
                        except Exception:  # noqa: BLE001 - 墓碑消息失败不影响响应
                            logger.exception("停止墓碑消息保存失败: session=%s", body.session_id)
                    return JSONResponse({
                        "cancelled": True,
                        "detail": "本轮已停止",
                        "session_id": body.session_id,
                        "employee_id": employee_id,
                    })
                raise  # 客户端断开等外部取消：继续上抛，回合本身被 shield 保护
            finally:
                if body.session_id:
                    hub.unregister(body.session_id, chat_task)
        except ChannelRejected as e:
            return JSONResponse({"detail": str(e)}, status_code=403)
        except Exception as e:  # noqa: BLE001 - 员工不存在等业务错误
            return JSONResponse({"detail": str(e)}, status_code=400)
        if (project_session or external_session) and store is not None:
            try:
                if result.final_text:
                    store.append_message(
                        body.session_id, "assistant", result.final_text,
                        meta={"entry": "workspace"},
                    )
            except Exception:  # noqa: BLE001 - 消息持久化失败不改变本轮结果
                logger.exception("会话消息保存失败: session=%s", body.session_id)
        payload = _runresult_to_dict(result)
        if knowledge_ingested:
            payload["knowledge_ingested"] = knowledge_ingested
        return JSONResponse(payload)

    @app.post("/channels/web/steer")
    async def web_steer(request: Request, body: WebSteerIn) -> JSONResponse:
        """运行中会话插队：入队并在下一个模型步边界注入（docs/38 阶段 B）。

        - 会话空闲：返回 ``{"status": "idle"}``，前端回退正常发送；
        - 会话运行中：入队 + 立即落库留痕，返回 ``{"status": "queued"}``。
        """
        state = _channel_runtime(getattr(request.state, "tenant_id", None))
        if not state["config"].is_enabled("web"):
            return JSONResponse({"detail": "web 渠道已停用（控制台渠道管理）"}, status_code=403)
        hub = state["runner"].steer_hub
        actor, _role, _project_id = _authorize_web_session(
            state, request, body.session_id, write=True,
        )
        from cangqing_product.runtime.services.auth import require_proxy_auth

        if require_proxy_auth():
            body = body.model_copy(update={"user_id": actor})
        rows = state["db"].query(
            "SELECT project_id, employee_id FROM session WHERE id = ? AND tenant_id = ?",
            (body.session_id, state["tenant_id"]),
        )
        if not hub.is_running(body.session_id):
            return JSONResponse({"status": "idle", "queued": 0})
        try:
            employee_id = str(rows[0][1])
            if rows[0][0]:
                from cangqing_product.runtime.kernel.projects import ProjectStore

                ProjectStore(state["db"]).append_message(body.session_id, "user", body.text)
            state["runner"].recorder.emit(
                employee_id=employee_id,
                event_type=AuditEventType.MESSAGE_IN.value,
                actor=f"human:{body.user_id}",
                session_id=body.session_id,
                channel="web",
                payload={"text_preview": _preview(body.text), "steer": True,
                         "user_id": body.user_id},
                redactions=["text_full"],
            )
        except Exception:  # noqa: BLE001 - 落库失败不阻断入队
            logger.exception("steer 消息落库失败: session=%s", body.session_id)
        queued = hub.enqueue(body.session_id, body.text, body.client_msg_id)
        return JSONResponse({"status": "queued", "queued": queued})

    @app.post("/channels/web/stop")
    async def web_stop(request: Request, body: WebStopIn) -> JSONResponse:
        """停止运行中会话当前回合（docs/38 阶段 C：已完成步骤与审计保留）。"""
        state = _channel_runtime(getattr(request.state, "tenant_id", None))
        _actor, _role, _project_id = _authorize_web_session(
            state, request, body.session_id, write=True, allow_archived=True,
        )
        hub = state["runner"].steer_hub
        cancelled = hub.cancel(body.session_id)
        return JSONResponse({
            "cancelled": cancelled,
            "detail": "已请求停止" if cancelled else "会话当前没有运行中的回合",
            "session_id": body.session_id,
        })

    @app.get("/channels/web/state")
    async def web_state(request: Request, session_id: str) -> dict:
        """会话运行态查询（running / queued，前端恢复页面用）。"""
        state = _channel_runtime(getattr(request.state, "tenant_id", None))
        _actor, _role, _project_id = _authorize_web_session(
            state, request, session_id, write=False,
        )
        hub = state["runner"].steer_hub
        return hub.snapshot(session_id)


def _parse_allow_from(credentials: dict[str, Any]) -> list[str] | None:
    raw = str((credentials or {}).get("allow_from", "") or "").strip()
    if not raw:
        return None
    return [s.strip() for s in raw.split(",") if s.strip()] or None


# ------------------------------------------------------------------ kernel
def _build_kernel_routes(app: FastAPI) -> None:
    @app.get("/audit/events")
    async def audit_events(
        request: Request,
        session_id: str | None = None,
        employee_id: str | None = None,
        event_type: str | None = None,
        event_types: str | None = None,
        channel: str | None = None,
        actor: str | None = None,
        ts_from: str | None = None,
        ts_to: str | None = None,
        text: str | None = None,
        order: str = "asc",
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        """留痕事件流只读检索（控制台留痕页；AuditQuery 收口）。"""
        from cangqing_product.runtime.audit import AuditQuery

        tenant = getattr(request.state, "tenant_id", None)
        db = Database(tenant_id=tenant)
        from cangqing_product.runtime.services.auth import require_proxy_auth
        from cangqing_product.runtime.services.console_api import _actor_role

        visible_user = None
        visible_actors = None
        if require_proxy_auth():
            request_actor, role = _actor_role(request)
            if role != "admin":
                from cangqing_product.runtime.auth import rbac

                visible_user, visible_actors = rbac.audit_visible_scope(
                    db.tenant_id, request_actor, role, db=db,
                )
        event_type_list = [
            item.strip() for item in str(event_types or "").split(",") if item.strip()
        ] or None
        page = AuditQuery(db, tenant_id=db.tenant_id).search(
            session_id=session_id,
            employee_id=employee_id,
            event_type=event_type,
            event_types=event_type_list,
            channel=channel,
            actor=actor,
            ts_from=ts_from,
            ts_to=ts_to,
            text=text,
            order=order,
            limit=limit,
            offset=offset,
            visible_user=visible_user,
            visible_actors=visible_actors,
        )
        return {
            "items": page.items,
            "total": page.total,
            "limit": page.limit,
            "offset": page.offset,
        }

    @app.get("/audit/event-types")
    async def audit_event_types() -> dict:
        """全部合法事件类型（控制台筛选下拉；含动态注册的矩阵/中台预留位）。"""
        from cangqing_product.runtime.audit.event_types import all_event_types

        return {"items": all_event_types()}

    @app.get("/audit/stream")
    async def audit_stream(
        request: Request,
        session_id: str | None = None,
        employee_id: str | None = None,
        event_type: str | None = None,
        channel: str | None = None,
        actor: str | None = None,
        ts_from: str | None = None,
        text: str | None = None,
        replay: int = 50,
        interval: float = 1.0,
        once: bool = False,
    ):
        """留痕事件实时订阅（SSE）。

        - 先补最近 ``replay`` 条（最多 500），之后每秒增量推送；
        - 断线重连按 ``Last-Event-ID`` 从该事件之后继续，不重复、不丢；
        - 租户与可见范围沿用 ``/audit/events``；``once=1`` 只跑一轮，供自测。
        """
        from cangqing_product.runtime.audit import AuditQuery
        from cangqing_product.runtime.services.auth import require_proxy_auth
        from cangqing_product.runtime.services.console_api import _actor_role

        tenant = getattr(request.state, "tenant_id", None)
        db = Database(tenant_id=tenant)
        visible_user = None
        visible_actors = None
        if require_proxy_auth():
            request_actor, role = _actor_role(request)
            if role != "admin":
                from cangqing_product.runtime.auth import rbac

                visible_user, visible_actors = rbac.audit_visible_scope(
                    db.tenant_id, request_actor, role, db=db,
                )
        query = AuditQuery(db, tenant_id=db.tenant_id)
        filters = dict(
            session_id=session_id,
            employee_id=employee_id,
            event_type=event_type,
            channel=channel,
            actor=actor,
            ts_from=ts_from,
            text=text,
            visible_user=visible_user,
            visible_actors=visible_actors,
        )
        replay = max(0, min(int(replay), 500))
        interval = max(0.2, min(float(interval), 5.0))
        last_event_id = (
            request.headers.get("last-event-id")
            or request.query_params.get("last_event_id")
            or ""
        )

        async def events():
            from cangqing_product.runtime.audit.stream import iter_audit_events

            try:
                async for chunk in iter_audit_events(
                    query,
                    filters=filters,
                    replay=replay,
                    interval=interval,
                    last_event_id=last_event_id,
                    once=once,
                    is_disconnected=request.is_disconnected,
                ):
                    yield chunk
            finally:
                db.close()

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )


# ------------------------------------------------------------------- app 工厂
def build_component_app(component: str) -> FastAPI:
    checks = component_checks(component)
    # gateway 的根路径留给控制台（静态托管/未构建提示），其余组件保留服务信息根路径。
    app = build_health_app(component, checks, include_root=(component != "gateway"))

    if component == "gateway":
        # 渠道回调路由预留（§1.1「含渠道回调路由，如企微需要」）
        @app.api_route("/channels/{channel_name}/callback", methods=["GET", "POST"])
        async def channel_callback(channel_name: str, request: Request) -> JSONResponse:
            return JSONResponse(
                {
                    "detail": "渠道回调占位路由：M2 企微/飞书接入时启用，"
                    "转发至 cangqing-channel 容器（设计文档 §1.1/§5.3）",
                    "channel": channel_name,
                },
                status_code=501,
            )

        # 任务 5：控制台静态托管 + /api/kernel /api/channel 反向代理
        build_console_gateway(app)

    elif component == "channel":
        # 任务 4：渠道注册表 / 配置管理 / Web 渠道对话入口
        _build_channel_routes(app)

        @app.on_event("startup")
        async def _start_channels() -> None:
            # 外部渠道回调可能没有 HTTP 租户上下文，因此启动时显式枚举数据库
            # 中已有配置/账号的租户。每个 state 的 runner/db/identity 独立，
            # 不能用 tenant_scope 包裹 await 来实现“动态当前租户”。
            from cangqing_product.runtime.storage.tenant import normalize_tenant_id

            tenants = {"default"}
            probe = Database(tenant_id="default")
            # channel_config.enabled 在 PG 是 BOOLEAN，channel_account.enabled
            # 是 INTEGER；逐表容错，避免一张旧表缺失阻断其他租户渠道恢复。
            for table, enabled in (("channel_config", True), ("channel_account", 1)):
                try:
                    rows = probe.query(
                        f"SELECT DISTINCT tenant_id FROM {table} WHERE enabled = ?",
                        (enabled,),
                    )
                    tenants.update(str(row[0]) for row in rows if row and row[0])
                except Exception:  # noqa: BLE001 - 旧库可能尚未应用该 migration
                    logger.warning("渠道启动枚举 %s 租户失败", table, exc_info=True)
            for tenant in sorted({normalize_tenant_id(value) for value in tenants}):
                try:
                    await _channel_runtime(tenant)["manager"].start_all()
                except Exception:  # noqa: BLE001 - 单租户失败不阻断其他租户
                    logger.exception("租户渠道启动失败: %s", tenant)

            # 主动出站后台投递：只在本进程（渠道宿主）消费 channel_outbox。
            from cangqing_product.runtime.channels.outbox import ChannelOutboxService

            service = ChannelOutboxService(_channel_runtime)
            _OUTBOX_STATE["service"] = service
            _OUTBOX_STATE["task"] = asyncio.create_task(service.run_forever())

        @app.on_event("shutdown")
        async def _stop_channels() -> None:
            task = _OUTBOX_STATE.get("task")
            if task is not None:
                task.cancel()
            _OUTBOX_STATE["task"] = None
            service = _OUTBOX_STATE.get("service")
            if service is not None:
                await service.stop()
            _OUTBOX_STATE["service"] = None
            for state in list(_CHANNEL_RUNTIMES.values()):
                await state["manager"].stop_all()
            try:
                from cangqing_product.runtime.wecom.mcp_tools import (
                    stop_all_wecom_mcp_runtimes,
                )

                await stop_all_wecom_mcp_runtimes()
            except Exception:  # noqa: BLE001 - 关闭阶段不阻断其他清理
                logger.exception("企微 MCP 工具进程关闭失败")

    elif component == "kernel":
        # 任务 4：留痕事件流只读检索（控制台）
        _build_kernel_routes(app)
        # 任务 5：控制台员工/知识/license/模型状态 API
        build_console_kernel_routes(app)

        _KB_INDEX_TASK: dict[str, Any] = {"task": None}
        _FILE_RECOVERY_TASK: dict[str, Any] = {"task": None}

        @app.on_event("startup")
        async def _recover_file_applies() -> None:
            # 启动恢复扫描：先恢复未终结 Apply / 补清理，再开放文件服务
            try:
                from cangqing_product.runtime.kernel.projects.apply import (
                    recover_all_pending,
                )

                await asyncio.to_thread(recover_all_pending)
            except Exception:  # noqa: BLE001 - 恢复扫描失败不阻断服务启动（写入口仍有保护）
                logger.exception("项目文件 Apply 启动恢复扫描失败")

            async def _maintenance() -> None:
                from cangqing_product.runtime.kernel.projects import config as project_config
                from cangqing_product.runtime.kernel.projects.apply import (
                    gc_all_tenants,
                    recover_all_pending as recover_scan,
                )

                last_gc = asyncio.get_event_loop().time()
                while True:
                    await asyncio.sleep(project_config.recovery_scan_interval_seconds())
                    try:
                        await asyncio.to_thread(recover_scan)
                    except Exception:  # noqa: BLE001 - 维护扫描失败下轮重试
                        logger.warning("项目文件 Apply 维护扫描失败", exc_info=True)
                    now_loop = asyncio.get_event_loop().time()
                    if now_loop - last_gc >= project_config.gc_interval_seconds():
                        last_gc = now_loop
                        try:
                            await asyncio.to_thread(gc_all_tenants)
                        except Exception:  # noqa: BLE001 - GC 失败下轮重试
                            logger.warning("项目文件 Blob/Staging GC 失败", exc_info=True)

            _FILE_RECOVERY_TASK["task"] = asyncio.create_task(_maintenance())

        @app.on_event("shutdown")
        async def _stop_file_recovery() -> None:
            task = _FILE_RECOVERY_TASK.get("task")
            if task is not None and not task.done():
                task.cancel()
            _FILE_RECOVERY_TASK["task"] = None

        @app.on_event("startup")
        async def _sync_knowledge_index() -> None:
            # 关键词索引对齐 + 旧数据迁移到 Chroma：放后台，不阻塞 HTTP 启动；
            # 失败只记录日志，检索按现有降级矩阵（向量路异常→关键词路）继续可用。
            async def _run() -> None:
                try:
                    from cangqing_product.runtime.kernel.llm.embeddings import (
                        prewarm_embedding,
                    )

                    await asyncio.to_thread(prewarm_embedding, Database())
                except Exception:  # noqa: BLE001 - 预热失败不影响服务启动/检索降级
                    logger.warning("ONNX 嵌入后台预热失败", exc_info=True)
                try:
                    from cangqing_product.runtime.kernel.knowledge import keyword_index

                    await asyncio.to_thread(keyword_index.ensure_synced, Database())
                except Exception:  # noqa: BLE001 - 索引异常时检索自动退化为纯向量
                    logger.warning("知识库关键词索引初始化失败", exc_info=True)
                try:
                    from cangqing_product.runtime.kernel.knowledge.migrate import (
                        migrate_to_chroma,
                    )

                    await asyncio.to_thread(migrate_to_chroma, Database())
                except Exception:  # noqa: BLE001 - 迁移失败不阻止服务启动
                    logger.warning("知识库向量索引迁移失败", exc_info=True)

            _KB_INDEX_TASK["task"] = asyncio.create_task(_run())

        @app.on_event("shutdown")
        async def _stop_knowledge_index() -> None:
            task = _KB_INDEX_TASK.get("task")
            if task is not None and not task.done():
                task.cancel()
            _KB_INDEX_TASK["task"] = None

    elif component == "scheduler":
        # docs/39：定时任务触发循环（单实例租约；与 kernel 共用同一 DB）
        from cangqing_product.runtime.services.scheduler_runtime import SchedulerService

        _SCHEDULER_STATE: dict[str, Any] = {"service": None, "task": None}

        @app.post("/schedules/tick")
        async def scheduler_tick() -> dict:
            """手动触发一次扫描（调试/运维用；正式触发由后台循环完成）。"""
            service = _SCHEDULER_STATE["service"]
            if service is None:
                return {"executed": [], "detail": "调度器未启动"}
            return {"executed": await service.tick()}

        @app.on_event("startup")
        async def _start_scheduler() -> None:
            service = SchedulerService(Database())
            _SCHEDULER_STATE["service"] = service
            _SCHEDULER_STATE["task"] = asyncio.create_task(service.run_forever())

        @app.on_event("shutdown")
        async def _stop_scheduler() -> None:
            task = _SCHEDULER_STATE.get("task")
            if task is not None:
                task.cancel()
            service = _SCHEDULER_STATE.get("service")
            if service is not None:
                await service.stop()

    if component != "gateway":
        # P0-C1：非 gateway 进程启动连接器巡检，关闭时统一释放本进程连接器
        @app.on_event("startup")
        async def _start_connector_runtime() -> None:
            try:
                from cangqing_product.runtime.connectors.manager import (
                    get_connector_runtime_manager,
                )

                await get_connector_runtime_manager().start_maintenance()
            except Exception:  # noqa: BLE001 - 巡检启动失败不影响业务
                logger.warning("连接器运行时巡检启动失败", exc_info=True)

        @app.on_event("shutdown")
        async def _shutdown_connector_runtime() -> None:
            try:
                from cangqing_product.runtime.connectors.manager import (
                    shutdown_connector_runtime_manager,
                )

                await shutdown_connector_runtime_manager()
            except Exception:  # noqa: BLE001 - 关闭阶段不阻断其他清理
                logger.warning("连接器运行时关闭失败", exc_info=True)
            try:
                from cangqing_product.runtime.kernel.llm.openai_compatible import (
                    close_model_http_clients,
                )

                await close_model_http_clients()
            except Exception:  # noqa: BLE001 - 关闭阶段不阻断其他清理
                logger.warning("模型 HTTP 客户端关闭失败", exc_info=True)
            try:
                from cangqing_product.runtime.observability.observation_writer import (
                    drain_observations,
                )

                await drain_observations()
            except Exception:  # noqa: BLE001
                logger.warning("非关键观测收尾 flush 失败", exc_info=True)

    return app
