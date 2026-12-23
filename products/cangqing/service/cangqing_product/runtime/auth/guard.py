"""权限执行点（§2.4 架构红线，任务 4）—— 员工绑定工具的粗粒度 ACL。

执行点唯一：**数据出口**。员工无权的数据不进 LLM 上下文，而不是
"提示词里让它别说"（不可被提示注入绕过）。拦截即留痕
（event_type=permission_denied）。

M1 语义（一档粗粒度）：
- 基础授权 = 场景包 ``tools.allowed`` 白名单（导入即绑定）；
- ACL 表（permission_acl）在其上叠加 **deny / allow** 规则：
  ``subject`` 匹配员工 id 或 ``*``，``resource`` 匹配工具名（精确或
  ``前缀.*``），``effect=deny`` 即拦截；
- 双执行点（纵深防御）：
  1. **装配面过滤**（首要）：无权工具不暴露给模型 → 无权数据
     根本不进 LLM 上下文（tools_offered 里不存在）；
  2. **调用面拦截**（兜底）：模型若仍发起调用（构造调用/重放），
     拦截 + 留痕 permission_denied + 返回错误占位（无数据外泄）；
- 行级过滤（rows FilterExpr）与字段白名单（fields）语义已在 M0 模型
  冻结，**执行器 M2 连接器试点时实现**（本文件不实现，防越权定稿）。

规则匹配优先级：deny > allow；同 effect 多条命中按"最具体 subject"
（精确 > 通配）优先，再按最具体 resource。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from cangqing_product.runtime.audit.event_types import AuditEventType
from cangqing_product.runtime.audit.events import AuditEvent
from cangqing_product.runtime.auth.acl import PermissionACL
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.tenant import resolve_tenant_id
from cangqing_product.runtime.storage.jsonutil import json_load

logger = logging.getLogger("cangqing_product.runtime.auth")

#: 拦截后返回给模型的结果占位（无任何真实数据进入 LLM 上下文）
DENIED_RESULT = {
    "error": "permission_denied",
    "detail": "该工具未获授权（数据出口过滤，§2.4），本次调用被拦截并已留痕",
}

ToolFn = Callable[..., Awaitable[Any]]


class PermissionDenied(Exception):
    """ACL 拒绝（guard_tool 直调路径抛出；经 runner 装配路径返回 DENIED_RESULT）。"""


@dataclass
class _Rule:
    acl: PermissionACL
    subject_specific: bool  # subject 是否精确匹配（非 *）
    resource_specific: bool  # resource 是否精确工具名（非前缀.*）


def _resource_matches(rule_resource: str, tool_name: str) -> bool:
    """资源匹配：精确名 或 ``前缀.*``（如 ``crm.*`` 覆盖 crm.customer_search）。"""
    if rule_resource == tool_name:
        return True
    if rule_resource.endswith(".*"):
        return tool_name.startswith(rule_resource[:-1])
    if rule_resource == "*":
        return True
    return False


def _match_score(rule: _Rule) -> tuple[int, int, int]:
    """排序键：deny 优先 > subject 具体 > resource 具体（大者优先）。"""
    return (
        1 if rule.acl.effect == "deny" else 0,
        1 if rule.subject_specific else 0,
        1 if rule.resource_specific else 0,
    )


class AclGuard:
    """员工绑定工具的粗粒度 ACL 执行点（数据出口过滤）。

    :param db: 统一数据库入口（读 permission_acl 表）。
    :param emit_event: 留痕回调（AuditRecorder.emit 形态）；拦截时调用，
        产生 permission_denied 事件。None = 只拦截不留痕（纯单测用）。
    """

    def __init__(
        self,
        db: Database,
        emit_event: Callable[..., AuditEvent] | None = None,
    ) -> None:
        self.db = db
        self._emit = emit_event

    # -------------------------------------------------------------- 规则装载
    def rules_for(self, subject: str) -> list[PermissionACL]:
        """加载与 subject 相关的 ACL 规则（subject 精确 + ``*`` 通配）。"""
        rows = self.db.query(
            "SELECT subject, resource, rows, fields, effect FROM permission_acl "
            "WHERE tenant_id = ? AND (subject = ? OR subject = ?) ORDER BY id",
            (resolve_tenant_id(db=self.db), subject, "*"),
        )
        out: list[PermissionACL] = []
        for subject_, resource, rows_expr, fields, effect in rows:
            try:
                out.append(
                    PermissionACL(
                        subject=subject_,
                        resource=resource,
                        rows=json_load(rows_expr) if rows_expr else None,
                        fields=json_load(fields) if fields is not None else None,
                        effect=effect,
                    )
                )
            except Exception:  # noqa: BLE001 - 坏行跳过并告警（不拖垮会话）
                logger.warning("permission_acl 坏行跳过: subject=%s resource=%s", subject_, resource)
        return out

    def decide(
        self,
        subject: str,
        tool_name: str,
        *,
        rules: list[PermissionACL] | None = None,
    ) -> PermissionACL | None:
        """决策：返回生效规则（None = 无规则 → 基础授权放行）。

        ``rules`` 可由上层（如 ToolPermissionPolicy）一次加载后复用，避免
        批量发现工具时按工具重复查库。
        """
        rule_list = rules if rules is not None else self.rules_for(subject)
        matched = [
            _Rule(
                acl=acl,
                subject_specific=acl.subject != "*",
                resource_specific=not (acl.resource.endswith(".*") or acl.resource == "*"),
            )
            for acl in rule_list
            if _resource_matches(acl.resource, tool_name)
        ]
        if not matched:
            return None
        matched.sort(key=_match_score, reverse=True)
        return matched[0].acl

    def is_denied(
        self,
        subject: str,
        tool_name: str,
        *,
        rules: list[PermissionACL] | None = None,
    ) -> bool:
        """速查：是否被 deny 规则拦截（allow 规则视为放行，叠加在包白名单上）。"""
        rule = self.decide(subject, tool_name, rules=rules)
        # fields=[] 语义 = 拒绝（M0 冻结），工具粒度同样视为 deny
        if rule is None:
            return False
        if rule.effect == "deny":
            return True
        return rule.field_access == "deny"

    def record_denied(
        self,
        *,
        tool_name: str,
        employee_id: str,
        session_id: str | None = None,
        channel: str | None = None,
        rule: PermissionACL | None = None,
    ) -> None:
        """公开留痕入口：策略层拒绝（如 allowlist/加载阶段）复用同一事件格式。"""
        self._emit_denied(
            tool_name=tool_name,
            employee_id=employee_id,
            session_id=session_id,
            channel=channel,
            rule=rule,
        )

    # ------------------------------------------------------------ 装配面过滤
    def filter_specs(
        self, specs: list, employee_id: str
    ) -> tuple[list, list[str]]:
        """数据出口过滤（首要执行点）：无权工具不进 LLM 上下文。

        :param specs: ToolSpec 列表（runner 装配后的候选）。
        :return: (可见 ToolSpec 列表, 被过滤工具名列表)。
        """
        visible: list = []
        denied: list[str] = []
        for spec in specs:
            if self.is_denied(employee_id, spec.name):
                denied.append(spec.name)
            else:
                visible.append(spec)
        if denied:
            logger.info(
                "ACL 装配面过滤（数据出口）: employee=%s denied_tools=%s",
                employee_id, denied,
            )
        return visible, denied

    # ------------------------------------------------------------ 调用面拦截
    def guard_tool(
        self,
        name: str,
        inner: ToolFn,
        *,
        employee_id: str,
        session_id: str | None = None,
        channel: str | None = None,
    ) -> ToolFn:
        """包一层调用面拦截（兜底执行点）：deny → 留痕 + 返回 DENIED_RESULT。

        装配面已过滤时正常模型不会调用；此层防模型构造调用/重放，
        且防未来直接持有 fn 引用的旁路。
        """

        async def _guarded(tool_call) -> Any:
            if self.is_denied(employee_id, name):
                self._emit_denied(
                    tool_name=name, employee_id=employee_id,
                    session_id=session_id, channel=channel,
                    rule=self.decide(employee_id, name),
                )
                return DENIED_RESULT
            return await inner(tool_call)

        return _guarded

    # -------------------------------------------------------------- 留痕
    def _emit_denied(
        self,
        *,
        tool_name: str,
        employee_id: str,
        session_id: str | None,
        channel: str | None,
        rule: PermissionACL | None,
    ) -> None:
        """拦截即留痕（§2.4 / §2.3 event_type=permission_denied）。"""
        if self._emit is None:
            return
        payload: dict[str, Any] = {
            "tool": tool_name,
            "subject": employee_id,
            "resource": rule.resource if rule else tool_name,
            "rule_effect": rule.effect if rule else "deny",
            "reason": "员工绑定工具 ACL 拦截（数据出口过滤：无权数据不进 LLM 上下文）",
        }
        redactions = ["rule.rows", "rule.fields"]  # 过滤表达式细节不进留痕
        if rule is not None and rule.fields is not None:
            payload["fields_mode"] = rule.field_access
        self._emit(
            employee_id=employee_id,
            event_type=AuditEventType.PERMISSION_DENIED.value,
            actor=f"employee:{employee_id}",
            session_id=session_id,
            channel=channel,
            payload=payload,
            redactions=redactions,
        )
