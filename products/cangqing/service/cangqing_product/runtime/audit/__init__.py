"""audit —— 留痕事件流写入与查询（§2.3，全线地基）。

M0 冻结：AuditEvent 模型 + event_type 枚举机制（矩阵/中台枚举位预留）。
只追加不修改（append-only），无双写路径。
写入通道（唯一）：kernel/runner/audit.py AuditRecorder（M1 任务 3）。
检索面（只读）：AuditQuery（M1 任务 4，供控制台）。
脱敏：redact.py（payload 按工具 schema 脱敏 + redactions 字段）。
"""
from cangqing_product.runtime.audit.event_types import (
    AuditEventType,
    EventTier,
    event_type_tier,
    is_known_event_type,
    register_event_type,
)
from cangqing_product.runtime.audit.events import AuditEvent
from cangqing_product.runtime.audit.query import AuditPage, AuditQuery
from cangqing_product.runtime.audit.redact import MASK, is_secret_field, redact_args

__all__ = [
    "AuditEvent", "AuditEventType", "EventTier",
    "register_event_type", "is_known_event_type", "event_type_tier",
    "AuditPage", "AuditQuery",
    "MASK", "is_secret_field", "redact_args",
]
