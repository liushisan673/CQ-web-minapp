"""统一 Tool Router（docs/88 §5.6，P0-C2）。

编排入口职责：工具身份解析、存在性、权限复验、连接器状态、参数 Schema 校验、
透传人工确认（GraphInterrupt）、调用现有实现、结果标准化、异常处理与审计复用。

约束：
- 不重写工具实现，不绕过 ACL / 企微写确认 / MCP JSON-RPC / 现有审计；
- 审计仍由既有 ``AuditedTool`` 承担（Router 不重复写 tool_call）；
- 拒绝权限时写 ``permission_denied``；不吞 ``GraphInterrupt`` / ``GraphBubbleUp``。
"""

from __future__ import annotations

import re
from typing import Any, Awaitable, Callable

from cangqing_product.runtime.connectors.permissions import PermissionDecision, ToolPermissionPolicy
from cangqing_product.runtime.connectors.registry import ToolMetadata

#: 与 openai_compatible._wire_name 保持一致的工具名清洗口径
_WIRE_CLEAN_RE = re.compile(r"[^a-zA-Z0-9_-]")

_JSON_TYPE_CHECKS: dict[str, Callable[[Any], bool]] = {
    "string": lambda value: isinstance(value, str),
    "integer": lambda value: isinstance(value, int) and not isinstance(value, bool),
    "number": lambda value: isinstance(value, (int, float)) and not isinstance(value, bool),
    "boolean": lambda value: isinstance(value, bool),
    "object": lambda value: isinstance(value, dict),
    "array": lambda value: isinstance(value, list),
    "null": lambda value: value is None,
}


def wire_name(name: str) -> str:
    return _WIRE_CLEAN_RE.sub("_", str(name or "")).strip("_") or "tool"


def validate_arguments(schema: dict[str, Any] | None, arguments: Any) -> str | None:
    """按 JSON Schema 子集校验外部工具参数（必填/类型/enum/嵌套对象/数组项）。"""
    if not isinstance(schema, dict) or not schema:
        return None
    if not isinstance(arguments, dict):
        return "参数必须是 JSON 对象"
    error = _validate_object(schema, arguments, path="")
    return error


def _validate_object(schema: dict[str, Any], value: dict[str, Any], *, path: str) -> str | None:
    properties = schema.get("properties")
    properties = properties if isinstance(properties, dict) else {}
    required = schema.get("required") or []
    if isinstance(required, list):
        for field in required:
            name = str(field)
            if name not in value:
                return f"缺少必填参数: {path}{name}"
    additional = schema.get("additionalProperties")
    if additional is False:
        unknown = [str(key) for key in value if key not in properties]
        if unknown:
            return f"包含未定义参数: {path}{unknown[0]}"
    for key, item in value.items():
        prop = properties.get(key)
        if not isinstance(prop, dict):
            continue
        error = _validate_value(prop, item, path=f"{path}{key}.")
        if error:
            return error
    return None


def _validate_value(schema: dict[str, Any], value: Any, *, path: str) -> str | None:
    expected = schema.get("type")
    if isinstance(expected, str):
        checker = _JSON_TYPE_CHECKS.get(expected)
        if checker is not None and not checker(value):
            return f"参数 {path.rstrip('.')} 类型应为 {expected}"
    elif isinstance(expected, list):
        checks = [_JSON_TYPE_CHECKS[t] for t in expected if t in _JSON_TYPE_CHECKS]
        if checks and not any(check(value) for check in checks):
            return f"参数 {path.rstrip('.')} 类型应为 {'/'.join(str(t) for t in expected)}"
    enum = schema.get("enum")
    if isinstance(enum, list) and value not in enum:
        return f"参数 {path.rstrip('.')} 取值不在允许范围内"
    if isinstance(value, dict):
        return _validate_object(schema, value, path=path)
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            error = _validate_value(schema["items"], item, path=f"{path}{index}.")
            if error:
                return error
    return None


def standard_error(code: str, message: str, **extra: Any) -> dict[str, Any]:
    payload = {
        "ok": False,
        "error": code,
        "message": message,
        "detail": message,
    }
    payload.update(extra)
    return payload


class ToolRouter:
    """统一工具调用编排：解析 → 复验 → 校验 → 调用（确认/审计复用现有实现）。"""

    def __init__(
        self,
        *,
        get_fn: Callable[[str], Awaitable[Callable[..., Any] | None]],
        get_metadata: Callable[[str], ToolMetadata | None],
        get_spec: Callable[[str], Any | None],
        policy: ToolPermissionPolicy | None = None,
        connector_check: Callable[[ToolMetadata], Awaitable[tuple[bool, str]]] | None = None,
        resolve_name: Callable[[str], str] | None = None,
    ) -> None:
        self._get_fn = get_fn
        self._get_metadata = get_metadata
        self._get_spec = get_spec
        self._policy = policy
        self._connector_check = connector_check
        self._resolve_name = resolve_name

    async def run(self, tool_call: Any) -> Any:
        name = str(getattr(tool_call, "name", "") or "")
        if self._resolve_name is not None:
            name = self._resolve_name(name)
        fn = await self._get_fn(name)
        if fn is None:
            return {"error": f"工具未装配: {name}"}
        if name != getattr(tool_call, "name", None):
            # 还原后的规范工具名用于审计/权限判定
            try:
                tool_call = type(tool_call)(
                    id=getattr(tool_call, "id", ""),
                    name=name,
                    args=dict(getattr(tool_call, "args", {}) or {}),
                )
            except Exception:  # noqa: BLE001 - 构造失败沿用原对象
                pass

        meta = self._get_metadata(name)
        if meta is not None and meta.provider in ("mcp", "wecom"):
            allowed, detail = await self._external_call_allowed(meta)
            if not allowed:
                if self._policy is not None and detail.startswith("ACL_DENY"):
                    # 由 guarded fn（AclGuard.guard_tool）统一返回 DENIED_RESULT 并留痕
                    pass
                else:
                    if detail.startswith("PERMISSION:"):
                        if self._policy is not None:
                            self._policy.record_acl_denied(meta)
                        return standard_error(
                            "permission_denied", detail.split(":", 1)[1] or "未获授权",
                        )
                    return standard_error(
                        "connector_unavailable", detail or "连接器当前不可用",
                    )
            spec = self._get_spec(name)
            parameters = getattr(spec, "parameters", None) if spec is not None else None
            error = validate_arguments(parameters, dict(getattr(tool_call, "args", {}) or {}))
            if error:
                return standard_error("invalid_arguments", error)

        try:
            return await fn(tool_call)
        except Exception as exc:  # noqa: BLE001 - 与既有 _run_tool 行为一致
            # interrupt / 图控制流必须原样冒泡
            if type(exc).__name__ in ("GraphInterrupt", "GraphBubbleUp"):
                raise
            detail = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            return {
                "error": (
                    f"工具 {name} 执行失败（{detail}）。"
                    "请改用其他工具或已有资料继续，不要重复调用同一失败工具。"
                )
            }

    async def _external_call_allowed(self, meta: ToolMetadata) -> tuple[bool, str]:
        """实际调用阶段实时复验：连接器状态 + 员工策略/allowlist + 用户授权。"""
        if self._connector_check is not None:
            ok, detail = await self._connector_check(meta)
            if not ok:
                return False, detail or "连接器当前不可用"
        if self._policy is None:
            return True, ""
        if self._policy.guard is not None:
            try:
                denied = bool(
                    self._policy.guard.is_denied(
                        self._policy.employee_id,
                        meta.tool_name,
                        rules=self._policy.acl_rules,
                    )
                )
            except TypeError:
                denied = bool(
                    self._policy.guard.is_denied(self._policy.employee_id, meta.tool_name)
                )
            except Exception:  # noqa: BLE001
                denied = True
            if denied:
                # 交给 guarded fn（AclGuard.guard_tool）执行拒绝 + 留痕，避免重复
                return True, "ACL_DENY"
        decision: PermissionDecision = self._policy.check_tool(
            meta, include_acl=False,
        )
        if not decision.allowed:
            if decision.reason == "connector_unavailable":
                return False, decision.detail
            return False, f"PERMISSION:{decision.detail or '未获授权'}"
        return True, ""
