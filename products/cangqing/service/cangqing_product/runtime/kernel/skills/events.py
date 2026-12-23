"""技能生命周期留痕（docs/43 §4.5）：导入、装依赖、执行。"""

from __future__ import annotations

from typing import Any

from cangqing_product.runtime.audit.event_types import EventTier, ensure_event_type
from cangqing_product.runtime.kernel.runner.audit import AuditRecorder
from cangqing_product.runtime.storage.db import Database

SKILL_EVENT_TYPES = ("skill_import", "skill_deps_install", "skill_run")


def emit_skill_event(
    db: Database, *, employee_id: str, event_type: str, payload: dict[str, Any],
    actor: str = "system", session_id: str | None = None,
) -> None:
    """写技能留痕；事件类型幂等登记，留痕失败不阻断业务动作。"""
    ensure_event_type(event_type, EventTier.AGENT)
    AuditRecorder(db).emit(
        employee_id=employee_id, event_type=event_type, actor=actor,
        session_id=session_id, payload=payload,
    )
