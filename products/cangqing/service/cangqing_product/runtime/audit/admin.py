"""管理操作留痕（P0-4）。

控制台/后台的管理动作（导入场景包、上下岗、渠道配置、登录/登出）也必须进入
append-only 留痕事件流，actor 为 ``human:{username}``，event_type 为
``admin_action``（通过枚举机制动态登记，不修改 M0 基线枚举值）。

payload 约定：
    {"action": "pack_import" | "employee_onboard" | ..., "target": "...", "detail": {...}}
"""

from __future__ import annotations

from typing import Any

from cangqing_product.runtime.audit.event_types import EventTier, ensure_event_type
from cangqing_product.runtime.storage.db import Database

ADMIN_ACTION = "admin_action"


def record_admin_action(
    db: Database,
    *,
    actor: str,
    action: str,
    target: str,
    detail: dict[str, Any] | None = None,
    employee_id: str | None = None,
    session_id: str | None = None,
    channel: str = "console",
) -> None:
    """写一条管理操作留痕；失败上抛由调用方决定是否阻断业务。"""
    ensure_event_type(ADMIN_ACTION, EventTier.PLATFORM)
    from cangqing_product.runtime.kernel.runner.audit import AuditRecorder

    AuditRecorder(db).emit(
        employee_id=employee_id or target or "system",
        event_type=ADMIN_ACTION,
        actor=f"human:{actor or 'system'}",
        session_id=session_id,
        channel=channel,
        payload={
            "action": action,
            "target": target,
            "detail": detail or {},
        },
    )
