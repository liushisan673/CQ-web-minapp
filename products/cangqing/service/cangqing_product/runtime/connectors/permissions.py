"""统一外部工具权限策略（docs/88 §7，P0-C2）。

四层检查（发现 / Schema 加载 / 实际调用三阶段一致）：
1. 租户连接器是否启用/可用（由调用方传入连接器配置/状态，或调用时校验）；
2. 员工侧策略：``CQ_EXTERNAL_TOOL_POLICY``，默认 ``tenant_open`` 兼容既有
   连接器行为；``allowlist`` 额外要求员工场景包 ``tools.allowed`` 显式允许；
3. 现有 ``AclGuard``（permission_acl deny/allow）；批量发现时一次加载规则复用；
4. 用户侧授权/外部身份钩子（首期保持既有语义，预留未来 OAuth）。

策略不缓存授权结论：每次发现/加载/调用实时判定。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable

from cangqing_product.runtime.connectors.registry import ToolMetadata

POLICY_TENANT_OPEN = "tenant_open"
POLICY_ALLOWLIST = "allowlist"


def external_tool_policy() -> str:
    raw = str(os.environ.get("CQ_EXTERNAL_TOOL_POLICY", POLICY_TENANT_OPEN) or "").strip().lower()
    if raw == POLICY_ALLOWLIST:
        return POLICY_ALLOWLIST
    return POLICY_TENANT_OPEN


@dataclass
class PermissionDecision:
    allowed: bool
    reason: str = ""  # permission / connector_unavailable / ""（allowed）
    detail: str = ""

    @classmethod
    def allow(cls) -> "PermissionDecision":
        return cls(allowed=True)

    @classmethod
    def deny(cls, reason: str, detail: str = "") -> "PermissionDecision":
        return cls(allowed=False, reason=reason, detail=detail)


class ToolPermissionPolicy:
    """外部工具统一权限策略（发现/加载/调用共用同一实例与口径）。"""

    def __init__(
        self,
        *,
        tenant_id: str,
        employee_id: str,
        allowed_tools: list[str] | tuple[str, ...],
        declared_servers: set[str] | list[str] | tuple[str, ...],
        guard: Any | None = None,
        user_id: str | None = None,
        session_id: str | None = None,
        channel: str | None = None,
        mode: str | None = None,
        user_authorizer: Callable[[ToolMetadata], bool] | None = None,
    ) -> None:
        self.tenant_id = str(tenant_id or "default")
        self.employee_id = str(employee_id or "")
        self.allowed_tools = {str(name) for name in (allowed_tools or [])}
        self.declared_servers = {str(server) for server in (declared_servers or [])}
        self.guard = guard
        self.user_id = user_id
        self.session_id = session_id
        self.channel = channel
        self._mode = mode
        self._user_authorizer = user_authorizer
        self._acl_rules: list[Any] | None = None

    @property
    def mode(self) -> str:
        if self._mode in (POLICY_TENANT_OPEN, POLICY_ALLOWLIST):
            return self._mode
        return external_tool_policy()

    @property
    def acl_rules(self) -> list[Any]:
        if self._acl_rules is None:
            if self.guard is not None and hasattr(self.guard, "rules_for"):
                try:
                    self._acl_rules = list(self.guard.rules_for(self.employee_id))
                except Exception:  # noqa: BLE001 - ACL 表不可用按无规则
                    self._acl_rules = []
            else:
                self._acl_rules = []
        return self._acl_rules

    def reload_acl(self) -> None:
        """重新从 AclGuard 载入规则（加载/发现阶段实时权限变更感知）。"""
        self._acl_rules = None

    # ------------------------------------------------------------ 分层判定
    def employee_allows(self, meta: ToolMetadata) -> PermissionDecision:
        provider = str(meta.provider or "")
        full_name = str(meta.tool_name or "")
        if provider == "wecom":
            if self.mode == POLICY_ALLOWLIST:
                if full_name not in self.allowed_tools:
                    return PermissionDecision.deny(
                        "permission",
                        "allowlist 模式要求员工场景包 tools.allowed 显式允许该工具",
                    )
            return PermissionDecision.allow()
        if provider == "mcp":
            if meta.connector_id not in self.declared_servers:
                return PermissionDecision.deny(
                    "permission",
                    "员工场景包未声明该连接器",
                )
            # 两种模式都保留既有通用 MCP 白名单约束（allowlist 不放宽、不降级）
            if full_name not in self.allowed_tools:
                return PermissionDecision.deny(
                    "permission",
                    "员工场景包 tools.allowed 未允许该连接器工具",
                )
            return PermissionDecision.allow()
        # 其他未来外部 provider：首期默认拒绝，接入时再登记规则
        return PermissionDecision.deny("permission", f"未支持的外部工具来源: {provider}")

    def user_allows(self, meta: ToolMetadata) -> PermissionDecision:
        if self._user_authorizer is not None:
            try:
                if not self._user_authorizer(meta):
                    return PermissionDecision.deny(
                        "permission", "当前用户未满足外部身份/授权要求",
                    )
            except Exception:  # noqa: BLE001 - 授权钩子异常按拒绝处理
                return PermissionDecision.deny("permission", "用户授权校验失败")
        return PermissionDecision.allow()

    def check_tool(
        self,
        meta: ToolMetadata,
        *,
        connector_enabled: bool = True,
        connection_status: str = "connected",
        include_acl: bool = True,
    ) -> PermissionDecision:
        if not connector_enabled or connection_status == "unconfigured":
            return PermissionDecision.deny(
                "connector_unavailable", "连接器未配置或未启用",
            )
        decision = self.employee_allows(meta)
        if not decision.allowed:
            return decision
        if include_acl and self.guard is not None:
            try:
                denied = bool(
                    self.guard.is_denied(
                        self.employee_id, meta.tool_name, rules=self.acl_rules,
                    )
                )
            except TypeError:
                # 兼容未支持 rules 参数的替身 guard
                denied = bool(self.guard.is_denied(self.employee_id, meta.tool_name))
            except Exception:  # noqa: BLE001 - ACL 读取失败按拒绝处理
                denied = True
            if denied:
                return PermissionDecision.deny(
                    "permission", "permission_acl 拒绝（数据出口过滤）",
                )
        return self.user_allows(meta)

    def check_name(
        self,
        *,
        provider: str,
        connector_id: str,
        tool_name: str,
        connector_enabled: bool = True,
        connection_status: str = "connected",
        include_acl: bool = True,
    ) -> PermissionDecision:
        meta = ToolMetadata(
            tool_id=f"{provider}:{connector_id}:{tool_name}",
            tool_name=tool_name,
            description="",
            provider=provider,
            connector_id=connector_id,
            tool_category="general",
            capability="",
            input_schema_version="",
        )
        return self.check_tool(
            meta,
            connector_enabled=connector_enabled,
            connection_status=connection_status,
            include_acl=include_acl,
        )

    def record_acl_denied(self, meta: ToolMetadata) -> None:
        if self.guard is None:
            return
        try:
            rule = self.guard.decide(
                self.employee_id, meta.tool_name, rules=self.acl_rules,
            )
        except Exception:  # noqa: BLE001
            rule = None
        record = getattr(self.guard, "record_denied", None)
        if callable(record):
            try:
                record(
                    tool_name=meta.tool_name,
                    employee_id=self.employee_id,
                    session_id=self.session_id,
                    channel=self.channel,
                    rule=rule,
                )
            except Exception:  # noqa: BLE001 - 留痕失败不影响拒绝
                pass
