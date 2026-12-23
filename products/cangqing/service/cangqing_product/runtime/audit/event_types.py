"""留痕 event_type 枚举机制（§2.3，M0 冻结的是"机制"，不是值的全集）。

文档约束：
- 一档即全事件流 schema —— 矩阵的交接事件、中台的审批事件一档就把
  ``event_type`` 枚举位留好（**值可后补，枚举机制先定**）；
- 收发消息/工具调用/权限拦截/交接/审批/...（§2.3 字段注释列举）。

机制设计（三档扩展不开分支）：
1. 基线枚举 :class:`AuditEventType`（str 枚举）固定一档值 + 矩阵/中台
   预留位（HANDOFF / APPROVAL，具体细分值 M3/M5 后补）；
2. 动态注册 :func:`register_event_type` —— 新事件类型按档位归属登记，
   不改代码里的枚举即可扩展（新版本实例读旧留痕不炸）；
3. 每个事件类型归属一个 :class:`EventTier`，供检索过滤与档位回归
   （tier2_matrix / tier3_platform 测试集）使用。
"""

from __future__ import annotations

from enum import Enum


class EventTier(str, Enum):
    """事件类型的档位归属（用于三档回归分层，不进事件载荷）。"""

    AGENT = "agent"
    MATRIX = "matrix"
    PLATFORM = "platform"


class AuditEventType(str, Enum):
    """event_type 枚举位（str 枚举，值即落库值）。

    一档基线（§2.3 列举：收发消息/工具调用/权限拦截；§3.1：模型调用）：
    """

    # —— 一档（tier=agent）——
    MESSAGE_IN = "message_in"  # 收消息（渠道 → 内核）
    MESSAGE_OUT = "message_out"  # 发消息（内核 → 渠道）
    MODEL_CALL = "model_call"  # 模型调用（§3.1 checkpointer 封装留痕）
    TOOL_CALL = "tool_call"  # 工具调用（连接器出口留痕，§4）
    PERMISSION_DENIED = "permission_denied"  # 权限拦截（§2.4 拦截即留痕）
    MODEL_THOUGHT = "model_thought"  # 模型思考摘要/思维链（仅展示，docs/42 §2）
    DELEGATION = "delegation"  # 子智能体委派开始/结束（docs/42 §2）
    PLAN_CREATED = "plan_created"  # 按需协作计划生成（docs/42 §13）
    PLAN_DEVIATION = "plan_deviation"  # 计划未被执行/降级（docs/42 §13）
    PROMPT_COMPOSITION = "prompt_composition"  # 系统提示词分段构成（不存正文，docs/42 §7）
    HUMAN_CONFIRM = "human_confirm"  # 人工确认（会话执行链路内节点，含已确认/已取消）

    # —— 矩阵枚举位（M3/M4 值可后补）——
    HANDOFF = "handoff"  # 交接（supervisor 图，M3 固定 schema 校验）

    # —— 中台枚举位（M5/M6 值可后补）——
    APPROVAL = "approval"  # 审批（治理中心审批队列，M5）


_EVENT_TIERS: dict[str, EventTier] = {
    AuditEventType.MESSAGE_IN.value: EventTier.AGENT,
    AuditEventType.MESSAGE_OUT.value: EventTier.AGENT,
    AuditEventType.MODEL_CALL.value: EventTier.AGENT,
    AuditEventType.TOOL_CALL.value: EventTier.AGENT,
    AuditEventType.PERMISSION_DENIED.value: EventTier.AGENT,
    AuditEventType.MODEL_THOUGHT.value: EventTier.AGENT,
    AuditEventType.DELEGATION.value: EventTier.AGENT,
    AuditEventType.PLAN_CREATED.value: EventTier.AGENT,
    AuditEventType.PLAN_DEVIATION.value: EventTier.AGENT,
    AuditEventType.PROMPT_COMPOSITION.value: EventTier.AGENT,
    AuditEventType.HUMAN_CONFIRM.value: EventTier.AGENT,
    AuditEventType.HANDOFF.value: EventTier.MATRIX,
    AuditEventType.APPROVAL.value: EventTier.PLATFORM,
}

#: 动态注册的扩展事件类型（值可后补的枚举机制载体）
_EXTRA_EVENT_TYPES: dict[str, EventTier] = {}


def register_event_type(name: str, tier: EventTier) -> None:
    """登记扩展事件类型（矩阵/中台后续细分值走此入口，不改基线枚举）。

    :raises ValueError: 名称已存在（基线或已注册）。
    """
    if name in _EVENT_TIERS or name in _EXTRA_EVENT_TYPES:
        raise ValueError(f"event_type 已注册: {name}")
    _EXTRA_EVENT_TYPES[name] = tier


def ensure_event_type(name: str, tier: EventTier) -> None:
    """幂等登记（内置扩展事件用；已存在不报错）。"""
    if not is_known_event_type(name):
        register_event_type(name, tier)


def is_known_event_type(name: str) -> bool:
    """是否为已登记的合法事件类型（基线 + 动态注册）。"""
    return name in _EVENT_TIERS or name in _EXTRA_EVENT_TYPES


def event_type_tier(name: str) -> EventTier | None:
    """查询事件类型的档位归属；未知返回 None。"""
    if name in _EVENT_TIERS:
        return _EVENT_TIERS[name]
    return _EXTRA_EVENT_TYPES.get(name)


def all_event_types() -> list[str]:
    """全部合法事件类型值（审计/控制台校验提示用）。"""
    return sorted(_EVENT_TIERS | _EXTRA_EVENT_TYPES)


def _clear_extra_for_tests() -> None:
    """测试隔离用：清空动态注册位（不影响基线枚举）。"""
    _EXTRA_EVENT_TYPES.clear()
