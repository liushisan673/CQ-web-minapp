"""auth —— 权限模型 + 数据出口过滤（§2.4，架构红线）。

M0 冻结：PermissionACL + FilterExpr 模型。
M1 任务 4：AclGuard 执行点（员工绑定工具的粗粒度 ACL）——
装配面过滤（无权工具不进 LLM 上下文）+ 调用面拦截（兜底），
拦截即留痕（event_type=permission_denied）。
行级/字段级过滤执行器 M2 连接器试点。
"""
from cangqing_product.runtime.auth.acl import FilterExpr, PermissionACL
from cangqing_product.runtime.auth.guard import AclGuard, DENIED_RESULT, PermissionDenied

__all__ = ["PermissionACL", "FilterExpr", "AclGuard", "DENIED_RESULT", "PermissionDenied"]
