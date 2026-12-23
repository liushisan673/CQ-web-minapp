"""连接器 ACL 可插拔执行点（G5d）。

行级/字段 ACL 的客户口径尚未确定，因此默认只挂空实现：连接器工具参数与结果
保持原样，不改变任何语义。部署可通过环境变量注入 Hook 来启用具体口径：

    CQ_CONNECTOR_ACL_HOOK=cangqing_product.runtime.connectors.adapters.erpnext_acl:ErpNextAclHook

Hook 可做三件事：
- ``before_call`` 改写工具参数（如把 ``permission_acl.rows/fields`` 翻译成
  ERPNext 的 ``filters/fields``），或返回 ``denied``；
- ``after_call`` 裁剪结果（``get_document`` / 报表字段与行过滤）；
- 拒绝时由本模块统一写 ``permission_denied`` 审计（不记录过滤表达式细节）。

Hook 加载失败只告警并回落空实现，不阻断连接器调用。
"""

from __future__ import annotations

import importlib
import inspect
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Protocol

from cangqing_product.runtime.audit.event_types import AuditEventType
from cangqing_product.runtime.auth.acl import PermissionACL
from cangqing_product.runtime.auth.guard import AclGuard
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.tenant import resolve_tenant_id

logger = logging.getLogger("cangqing_product.runtime.connectors.acl")

#: 拒绝时返回给模型的占位（不包含任何真实数据）
CONNECTOR_DENIED_RESULT = {
    "error": "permission_denied",
    "detail": "连接器数据出口 ACL 拦截，本次调用已留痕",
}


class ConnectorAclDenied(Exception):
    """Hook 主动拒绝调用（before/after 均可抛出）。"""


@dataclass
class ConnectorCallContext:
    """单次连接器工具调用的 ACL 上下文。"""

    tenant_id: str
    employee_id: str | None
    user_id: str | None
    session_id: str | None
    channel: str | None
    connector: str
    tool: str
    arguments: dict[str, Any] = field(default_factory=dict)
    rule: PermissionACL | None = None

    @property
    def full_tool_name(self) -> str:
        return f"{self.connector}.{self.tool}"


@dataclass
class ConnectorAclDecision:
    """``before_call`` 的决策；``arguments=None`` 表示保持原参数。"""

    arguments: dict[str, Any] | None = None
    denied: bool = False
    reason: str = ""


class ConnectorAclHook(Protocol):
    async def before_call(self, ctx: ConnectorCallContext) -> ConnectorAclDecision | None:
        ...

    async def after_call(self, ctx: ConnectorCallContext, result: Any) -> Any:
        ...


class PassthroughConnectorAcl:
    """默认空实现：不改变参数与结果。"""

    async def before_call(self, ctx: ConnectorCallContext) -> ConnectorAclDecision | None:
        return None

    async def after_call(self, ctx: ConnectorCallContext, result: Any) -> Any:
        return result


def load_connector_acl_hook() -> ConnectorAclHook:
    """按 ``CQ_CONNECTOR_ACL_HOOK`` 加载 Hook；未配置/失败返回空实现。"""
    spec = os.environ.get("CQ_CONNECTOR_ACL_HOOK", "").strip()
    if not spec:
        return PassthroughConnectorAcl()
    module_name, _, attr = spec.partition(":")
    if not module_name or not attr:
        logger.warning("CQ_CONNECTOR_ACL_HOOK 格式应为 module:attr，已回落空实现: %s", spec)
        return PassthroughConnectorAcl()
    try:
        module = importlib.import_module(module_name)
        target = getattr(module, attr)
        hook = target() if inspect.isclass(target) else target
    except Exception:  # noqa: BLE001 - Hook 故障不阻断连接器
        logger.exception("连接器 ACL Hook 加载失败，已回落空实现: %s", spec)
        return PassthroughConnectorAcl()
    if not hasattr(hook, "before_call") or not hasattr(hook, "after_call"):
        logger.warning("连接器 ACL Hook 缺少 before_call/after_call，已回落空实现: %s", spec)
        return PassthroughConnectorAcl()
    return hook


class ConnectorAclRuntime:
    """把 Hook 与员工 ACL 规则绑定到连接器工具调用。"""

    def __init__(
        self,
        db: Database | None,
        employee_id: str | None,
        user_id: str | None = None,
        session_id: str | None = None,
        channel: str | None = None,
        hook: ConnectorAclHook | None = None,
        emit_event: Any | None = None,
    ) -> None:
        self.db = db
        self.employee_id = employee_id
        self.user_id = user_id
        self.session_id = session_id
        self.channel = channel
        self.guard = AclGuard(db) if db is not None else None
        self.hook = hook or load_connector_acl_hook()
        self._emit = emit_event
        self.tenant_id = resolve_tenant_id(db=db) if db is not None else "default"

    def context(
        self, connector: str, tool: str, arguments: dict[str, Any]
    ) -> ConnectorCallContext:
        full_name = f"{connector}.{tool}"
        rule = None
        if self.guard is not None and self.employee_id:
            rule = self.guard.decide(self.employee_id, full_name)
        return ConnectorCallContext(
            tenant_id=self.tenant_id,
            employee_id=self.employee_id,
            user_id=self.user_id,
            session_id=self.session_id,
            channel=self.channel,
            connector=connector,
            tool=tool,
            arguments=dict(arguments or {}),
            rule=rule,
        )

    async def before_call(self, ctx: ConnectorCallContext) -> ConnectorAclDecision:
        try:
            decision = await self.hook.before_call(ctx)
        except ConnectorAclDenied as e:
            decision = ConnectorAclDecision(denied=True, reason=str(e))
        decision = decision or ConnectorAclDecision()
        if decision.denied:
            self.emit_denied(ctx, decision.reason)
        return decision

    async def after_call(self, ctx: ConnectorCallContext, result: Any) -> Any:
        try:
            return await self.hook.after_call(ctx, result)
        except ConnectorAclDenied as e:
            self.emit_denied(ctx, str(e))
            return dict(CONNECTOR_DENIED_RESULT)

    def emit_denied(self, ctx: ConnectorCallContext, reason: str = "") -> None:
        """拒绝即留痕；不记录 rows/fields 表达式细节。"""
        if self._emit is None:
            return
        rule = ctx.rule
        payload = {
            "tool": ctx.full_tool_name,
            "connector": ctx.connector,
            "subject": ctx.employee_id,
            "resource": rule.resource if rule else ctx.full_tool_name,
            "rule_effect": rule.effect if rule else "deny",
            "reason": reason or "连接器数据出口 ACL 拦截",
            "acl_hook": True,
        }
        try:
            self._emit(
                employee_id=ctx.employee_id or "",
                event_type=AuditEventType.PERMISSION_DENIED.value,
                actor=f"employee:{ctx.employee_id or ''}",
                session_id=ctx.session_id,
                channel=ctx.channel,
                payload=payload,
                redactions=["rule.rows", "rule.fields"],
            )
        except Exception:  # noqa: BLE001 - 留痕失败不影响拒绝结果
            logger.warning("连接器 ACL 拒绝留痕失败: tool=%s", ctx.full_tool_name)
