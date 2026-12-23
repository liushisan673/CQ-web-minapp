"""AuditEvent —— 留痕事件模型（§2.3，全线地基，返工代价最大，M0 冻结）。

字段与文档 §2.2/§2.3 代码块逐字对齐。只追加不修改（append-only），
无双写路径；控制台检索走只读副本或索引表（M1）。
``payload`` 按 ``event_type`` 分 schema 版本（``payload_schema_ver``）。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from cangqing_product.runtime.audit.event_types import (
    EventTier,
    is_known_event_type,
    event_type_tier,
)

#: actor 合法形态（§2.3 注释：human:user_id / employee:emp_id / system）
_ACTOR_PREFIXES = ("human", "employee", "system")


def new_event_id() -> uuid.UUID:
    """留痕事件 id 生成（UUID v4，append-only 主键）。"""
    return uuid.uuid4()


class AuditEvent(BaseModel):
    """留痕事件（落库前已脱敏的最终形态）。"""

    model_config = ConfigDict(extra="forbid")

    event_id: uuid.UUID
    ts: datetime
    tenant_id: str
    employee_id: str
    session_id: str | None = None
    channel: str | None = None  # 渠道名 / "console" / "scheduler"
    actor: str  # human:user_id / employee:emp_id / system
    event_type: str  # 见 audit.event_types（枚举机制，值可后补）
    payload_schema_ver: str
    payload: dict[str, Any] = Field(default_factory=dict)  # JSONB
    redactions: list[str] = Field(default_factory=list)  # 落库前已脱敏字段路径

    @field_validator("event_type")
    @classmethod
    def _event_type_registered(cls, v: str) -> str:
        """枚举机制：只允许基线枚举值或经 register_event_type 登记的扩展值。"""
        if not is_known_event_type(v):
            raise ValueError(
                f"未注册的 event_type: {v!r}（扩展值须先 register_event_type 登记，§2.3）"
            )
        return v

    @field_validator("actor")
    @classmethod
    def _actor_shape(cls, v: str) -> str:
        """actor 形态：human:<user_id> / employee:<emp_id> / system。"""
        if v == "system":
            return v
        prefix = v.split(":", 1)[0] if ":" in v else ""
        if prefix not in _ACTOR_PREFIXES or prefix == "system" or len(v) <= len(prefix) + 1:
            raise ValueError(
                f"actor 须为 human:user_id / employee:emp_id / system，收到: {v!r}"
            )
        return v

    def tier(self) -> EventTier | None:
        """本事件类型的档位归属（三档回归分层用）。"""
        return event_type_tier(self.event_type)

    @staticmethod
    def now() -> datetime:
        """留痕时间戳（UTC，落库分区键 ts 用）。"""
        return datetime.now(timezone.utc)
